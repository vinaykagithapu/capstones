"""OpenAI-compatible error envelopes."""

from __future__ import annotations

from typing import Any

from fastapi.responses import JSONResponse


def error_type_for(status_code: int) -> str:
    if status_code == 401:
        return "authentication_error"
    if status_code == 402:
        return "billing_error"
    if status_code == 403:
        return "permission_error"
    if status_code == 404:
        return "not_found_error"
    if status_code == 429:
        return "rate_limit_error"
    if status_code in (400, 413, 422):
        return "invalid_request_error"
    if status_code >= 500:
        return "api_error"
    return "invalid_request_error"


def error_body(
    status_code: int,
    code: str,
    message: str,
    request_id: str,
    **extra: Any,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "error": {
            "message": message,
            "type": error_type_for(status_code),
            "param": None,
            "code": code,
        },
        "request_id": request_id,
    }
    body.update(extra)
    return body


def json_error(
    status_code: int,
    code: str,
    message: str,
    request_id: str,
    *,
    headers: dict[str, str] | None = None,
    **extra: Any,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=error_body(status_code, code, message, request_id, **extra),
        headers=headers or {},
    )
