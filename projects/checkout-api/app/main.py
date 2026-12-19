"""checkout-api: the delivery-pipeline capstone.

Run:   uvicorn app.main:app --host 0.0.0.0 --port 8000
Tests: python -m pytest
"""

from __future__ import annotations

import time
from typing import Any

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field, field_validator

from .metrics import Metrics, log_event
from .store import Store, StoreError


class CreateOrder(BaseModel):
    customer: str = Field(min_length=3, max_length=120)
    amount_cents: int = Field(gt=0, le=1_000_000)
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")

    @field_validator("customer")
    @classmethod
    def customer_must_look_like_email(cls, value: str) -> str:
        if "@" not in value or "." not in value.split("@")[-1]:
            raise ValueError("customer must be an email address")
        return value


class PayRequest(BaseModel):
    card_token: str = Field(min_length=4, max_length=64)


def create_app() -> FastAPI:
    app = FastAPI(title="checkout-api", version="1.0.0")
    store = Store()
    metrics = Metrics()
    app.state.store = store
    app.state.metrics = metrics

    @app.middleware("http")
    async def access_log(request: Request, call_next):  # type: ignore[no-untyped-def]
        started = time.perf_counter()
        metrics.incr("requests")
        response = await call_next(request)
        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        log_event(
            "request",
            method=request.method,
            path=request.url.path,
            status=response.status_code,
            duration_ms=duration_ms,
        )
        return response

    def error(status: int, code: str, message: str) -> JSONResponse:
        metrics.incr("errors")
        return JSONResponse(status_code=status, content={"error": code, "message": message})

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    def readyz() -> dict[str, Any]:
        return {"status": "ready", "orders": len(store._orders)}

    @app.get("/metrics", response_class=PlainTextResponse)
    def metrics_endpoint() -> str:
        return metrics.render()

    @app.post("/orders", status_code=201)
    def create_order(
        payload: CreateOrder,
        idempotency_key: str = Header(default="", alias="Idempotency-Key"),
    ) -> Any:
        try:
            order, created = store.create(
                customer=payload.customer,
                amount_cents=payload.amount_cents,
                idempotency_key=idempotency_key,
                currency=payload.currency,
            )
        except StoreError as exc:
            return error(422, exc.code, exc.message)
        if created:
            metrics.incr("orders_created")
            log_event("order_created", order_id=order.id, amount_cents=order.amount_cents)
            return JSONResponse(status_code=201, content=order.as_dict())
        log_event("order_replayed", order_id=order.id)
        return JSONResponse(status_code=200, content={**order.as_dict(), "replayed": True})

    @app.get("/orders/{order_id}")
    def get_order(order_id: str) -> Any:
        try:
            return store.get(order_id).as_dict()
        except StoreError as exc:
            return error(404, exc.code, exc.message)

    @app.post("/orders/{order_id}/pay")
    def pay_order(order_id: str, payload: PayRequest) -> Any:
        try:
            order, newly_paid = store.pay(order_id, payload.card_token)
        except StoreError as exc:
            return error(409 if exc.code != "order_not_found" else 404, exc.code, exc.message)
        if order.status == "failed":
            metrics.incr("payments_failed")
            log_event("payment_declined", order_id=order.id)
            return error(402, "card_declined", "The card was declined. Try another token.")
        if not newly_paid:
            metrics.incr("payment_retries")
            log_event("payment_replayed", order_id=order.id)
            return {**order.as_dict(), "replayed": True}
        metrics.incr("payments_paid")
        log_event("payment_paid", order_id=order.id, amount_cents=order.amount_cents)
        return order.as_dict()

    @app.post("/orders/{order_id}/ship")
    def ship_order(order_id: str) -> Any:
        try:
            order = store.ship(order_id)
        except StoreError as exc:
            return error(404 if exc.code == "order_not_found" else 409, exc.code, exc.message)
        log_event("order_shipped", order_id=order.id)
        return order.as_dict()

    return app


app = create_app()
