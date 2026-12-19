"""Configuration for the support-agent capstone.

Everything is environment-driven so the same code runs in a terminal, in Docker,
behind a load balancer, and in CI. The defaults are chosen so the project runs
offline with no API key.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    return int(raw)


def _float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    return float(raw)


def _list(name: str) -> tuple[str, ...]:
    raw = os.getenv(name, "")
    return tuple(part.strip() for part in raw.split(",") if part.strip())


@dataclass(frozen=True)
class Config:
    """Resolved runtime configuration."""

    provider: str
    model: str
    api_base: str
    api_key: str
    max_refund_cents: int
    request_budget_usd: float
    top_k: int
    data_dir: Path
    trace_dir: Path
    # Production controls
    api_keys: tuple[str, ...] = ()
    rate_limit_rpm: int = 60
    llm_timeout_s: float = 20.0
    llm_max_retries: int = 2
    llm_backoff_base_s: float = 0.25
    llm_failure_threshold: int = 5
    llm_cooldown_s: float = 30.0

    @property
    def uses_network(self) -> bool:
        return self.provider != "fake"

    @property
    def auth_required(self) -> bool:
        return bool(self.api_keys)


def load_config() -> Config:
    return Config(
        provider=os.getenv("LLM_PROVIDER", "fake").strip().lower(),
        model=os.getenv("LLM_MODEL", "fake-policy-v1"),
        api_base=os.getenv("LLM_API_BASE", ""),
        api_key=os.getenv("LLM_API_KEY", ""),
        max_refund_cents=_int("MAX_REFUND_CENTS", 20_000),
        request_budget_usd=_float("REQUEST_BUDGET_USD", 0.02),
        top_k=_int("TOP_K", 3),
        data_dir=Path(os.getenv("DATA_DIR", ROOT / "data")),
        trace_dir=Path(os.getenv("TRACE_DIR", ROOT / "traces")),
        api_keys=_list("AGENT_API_KEYS"),
        rate_limit_rpm=_int("RATE_LIMIT_RPM", 60),
        llm_timeout_s=_float("LLM_TIMEOUT_S", 20.0),
        llm_max_retries=_int("LLM_MAX_RETRIES", 2),
        llm_backoff_base_s=_float("LLM_BACKOFF_BASE_S", 0.25),
        llm_failure_threshold=_int("LLM_FAILURE_THRESHOLD", 5),
        llm_cooldown_s=_float("LLM_COOLDOWN_S", 30.0),
    )
