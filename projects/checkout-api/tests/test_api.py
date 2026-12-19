from fastapi.testclient import TestClient

from app.main import create_app


def client() -> TestClient:
    return TestClient(create_app())


def make_order(c: TestClient, key: str = "key-1", amount: int = 4999) -> dict:
    response = c.post(
        "/orders",
        json={"customer": "maya@example.com", "amount_cents": amount},
        headers={"Idempotency-Key": key},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_health_and_readiness():
    c = client()
    assert c.get("/healthz").json() == {"status": "ok"}
    assert c.get("/readyz").json()["status"] == "ready"


def test_create_order_returns_201_and_pending_state():
    order = make_order(client())
    assert order["status"] == "pending"
    assert order["amount_cents"] == 4999
    assert order["id"].startswith("ord_")


def test_idempotency_key_returns_same_order_without_duplicating():
    c = client()
    first = make_order(c, key="same-key")
    again = c.post(
        "/orders",
        json={"customer": "maya@example.com", "amount_cents": 4999},
        headers={"Idempotency-Key": "same-key"},
    )
    assert again.status_code == 200
    assert again.json()["id"] == first["id"]
    assert again.json()["replayed"] is True


def test_invalid_amount_and_customer_are_rejected():
    c = client()
    bad_amount = c.post("/orders", json={"customer": "maya@example.com", "amount_cents": 0})
    assert bad_amount.status_code == 422
    bad_customer = c.post("/orders", json={"customer": "nope", "amount_cents": 100})
    assert bad_customer.status_code == 422


def test_unknown_order_is_404():
    response = client().get("/orders/ord_missing")
    assert response.status_code == 404
    assert response.json()["error"] == "order_not_found"


def test_pay_success_then_replay_does_not_double_charge():
    c = client()
    order = make_order(c)
    paid = c.post(f"/orders/{order['id']}/pay", json={"card_token": "tok_ok_visa"})
    assert paid.status_code == 200
    assert paid.json()["status"] == "paid"
    replay = c.post(f"/orders/{order['id']}/pay", json={"card_token": "tok_ok_visa"})
    assert replay.status_code == 200
    assert replay.json()["replayed"] is True
    assert "checkout_api_payments_paid_total 1" in c.get("/metrics").text


def test_declined_card_returns_402_and_can_be_retried():
    c = client()
    order = make_order(c)
    declined = c.post(f"/orders/{order['id']}/pay", json={"card_token": "tok_fail_visa"})
    assert declined.status_code == 402
    assert declined.json()["error"] == "card_declined"
    assert c.get(f"/orders/{order['id']}").json()["status"] == "failed"
    retried = c.post(f"/orders/{order['id']}/pay", json={"card_token": "tok_ok_visa"})
    assert retried.status_code == 200
    assert retried.json()["status"] == "paid"


def test_ship_requires_paid_and_then_blocks_repayment():
    c = client()
    order = make_order(c)
    unpaid = c.post(f"/orders/{order['id']}/ship")
    assert unpaid.status_code == 409
    assert unpaid.json()["error"] == "not_paid"
    c.post(f"/orders/{order['id']}/pay", json={"card_token": "tok_ok_visa"})
    shipped = c.post(f"/orders/{order['id']}/ship")
    assert shipped.status_code == 200
    assert shipped.json()["status"] == "shipped"
    repay = c.post(f"/orders/{order['id']}/pay", json={"card_token": "tok_ok_visa"})
    assert repay.status_code == 409
    assert repay.json()["error"] == "already_shipped"


def test_metrics_counts_requests_and_errors():
    c = client()
    c.get("/healthz")
    c.get("/orders/missing")
    body = c.get("/metrics").text
    assert "checkout_api_requests_total 3" in body
    assert "checkout_api_errors_total 1" in body
    assert "checkout_api_uptime_seconds" in body
