from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.server import create_app

APPROVER_KEY = "tg_approver_test_key"
SUPPORT_KEY = "tg_agent_support_test_key"
READONLY_KEY = "tg_agent_readonly_test_key"


@pytest.fixture()
def make_settings(tmp_path: Path):
    def _make(**overrides) -> Settings:
        values = {
            "audit_log_path": tmp_path / "audit.jsonl",
            "approval_ttl_seconds": 300,
            "rate_limit_per_minute": 600,
            "rate_limit_burst": 30,
        }
        values.update(overrides)
        return Settings.from_values(
            agent_keys={
                "agent-support": {
                    "key": SUPPORT_KEY,
                    "scopes": ["orders:read", "refunds:draft"],
                },
                "agent-readonly": {
                    "key": READONLY_KEY,
                    "scopes": ["orders:read"],
                },
            },
            approver_key=APPROVER_KEY,
            **values,
        )

    return _make


@pytest.fixture()
def settings(make_settings) -> Settings:
    return make_settings()


@pytest.fixture()
def client(settings: Settings) -> TestClient:
    return TestClient(create_app(settings))


def tool_call(
    client: TestClient,
    *,
    key: str = SUPPORT_KEY,
    tool: str,
    arguments: dict,
    idempotency_key: str = "idem-1",
    request_id: str | None = None,
    extra_headers: dict[str, str] | None = None,
):
    headers = {
        "X-API-Key": key,
        "Idempotency-Key": idempotency_key,
    }
    if request_id:
        headers["X-Request-ID"] = request_id
    if extra_headers:
        headers.update(extra_headers)
    return client.post(
        "/v1/tool-calls",
        headers=headers,
        json={"tool": tool, "arguments": arguments},
    )


def approve(
    client: TestClient,
    approval_id: str,
    *,
    decision: str = "approve",
    reason: str = "checked with customer",
):
    return client.post(
        f"/v1/approvals/{approval_id}",
        headers={"X-Approver-Key": APPROVER_KEY},
        json={"decision": decision, "reason": reason},
    )
