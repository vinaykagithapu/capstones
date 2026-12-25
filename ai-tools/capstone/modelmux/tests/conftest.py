from __future__ import annotations

import io
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any, Mapping

import pytest
from fastapi.testclient import TestClient

from app.config import (
    DEFAULT_CONFIG_PATH,
    DEMO_ADMIN_KEY,
    DEMO_API_KEYS,
    ApiIdentity,
    ModelConfig,
    Settings,
)
from app.gateway import Gateway
from app.server import create_app


@pytest.fixture
def model_config() -> ModelConfig:
    return ModelConfig.from_path(DEFAULT_CONFIG_PATH)


@pytest.fixture
def make_settings(tmp_path: Path, model_config: ModelConfig):
    def _make(**overrides: Any) -> Settings:
        values: dict[str, Any] = {
            "model_config": model_config,
            "trace_log_path": tmp_path / "traces.jsonl",
            "rate_limit_per_minute": 0,
            "provider_timeout_ms": 500,
        }
        values.update(overrides)
        return Settings.from_values(**values)

    return _make


@pytest.fixture
def make_client(make_settings):
    clients: list[TestClient] = []

    def _make(settings: Settings | None = None, gateway: Gateway | None = None) -> TestClient:
        if settings is None:
            settings = make_settings()
        application = create_app(settings, gateway=gateway)
        client = TestClient(application)
        client.__enter__()
        clients.append(client)
        return client

    yield _make
    for client in clients:
        client.__exit__(None, None, None)


def auth(key: str = "mm_agent_build_demo", **headers: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}", **headers}


def chat_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": "fast",
        "messages": [{"role": "user", "content": "hello"}],
    }
    body.update(overrides)
    return body
