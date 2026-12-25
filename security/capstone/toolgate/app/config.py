"""Configuration, identity, and settings for toolgate.

Secrets are accepted only from environment variables or explicit test values,
hashed at startup, and never stored in plaintext on the Settings object.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ORDERS_PATH = PROJECT_ROOT / "data" / "orders.json"
DEFAULT_AUDIT_PATH = PROJECT_ROOT / "var" / "audit.jsonl"

VALID_SCOPES = frozenset({"orders:read", "refunds:draft"})

# Local demo keys only. Production deployments must inject TOOLGATE_AGENT_KEYS
# and TOOLGATE_APPROVER_KEY; these values are documented for smoke tests.
DEMO_AGENT_KEYS: dict[str, dict[str, Any]] = {
    "agent-support": {
        "key": "tg_agent_support_demo",
        "scopes": ["orders:read", "refunds:draft"],
    },
    "agent-readonly": {
        "key": "tg_agent_readonly_demo",
        "scopes": ["orders:read"],
    },
}
DEMO_APPROVER_KEY = "tg_approver_demo"


class ConfigError(ValueError):
    """Raised when startup configuration is missing or unsafe."""


def digest_secret(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class AgentIdentity:
    agent_id: str
    scopes: frozenset[str]
    key_digest: str


@dataclass(frozen=True)
class Settings:
    agents: Mapping[str, AgentIdentity]
    approver_key_digest: str
    audit_log_path: Path
    orders_path: Path = DEFAULT_ORDERS_PATH
    rate_limit_per_minute: int = 60
    rate_limit_burst: int = 10
    max_auto_refund_cents: int = 20000
    hard_max_refund_cents: int = 1_000_000
    approval_ttl_seconds: int = 900
    max_idempotency_entries: int = 2048
    max_body_bytes: int = 8192
    version: str = "1.0.0"

    @classmethod
    def from_values(
        cls,
        *,
        audit_log_path: Path | str,
        orders_path: Path | str = DEFAULT_ORDERS_PATH,
        agent_keys: Mapping[str, Mapping[str, Any]] | None = None,
        approver_key: str = DEMO_APPROVER_KEY,
        rate_limit_per_minute: int = 60,
        rate_limit_burst: int = 10,
        max_auto_refund_cents: int = 20000,
        hard_max_refund_cents: int = 1_000_000,
        approval_ttl_seconds: int = 900,
        max_idempotency_entries: int = 2048,
        max_body_bytes: int = 8192,
        version: str = "1.0.0",
    ) -> "Settings":
        raw_agents = agent_keys if agent_keys is not None else DEMO_AGENT_KEYS
        if not isinstance(raw_agents, Mapping) or not raw_agents:
            raise ConfigError("agent keys must be a non-empty JSON object")

        agents: dict[str, AgentIdentity] = {}
        seen_digests: set[str] = set()
        for raw_id, spec in raw_agents.items():
            if not isinstance(raw_id, str) or not raw_id.strip():
                raise ConfigError("agent id must be a non-empty string")
            if not isinstance(spec, Mapping):
                raise ConfigError(f"agent {raw_id!r} entry must be an object")
            key = spec.get("key")
            scopes = spec.get("scopes")
            if not isinstance(key, str) or len(key) < 8:
                raise ConfigError(f"agent {raw_id!r} key must be a string of at least 8 characters")
            if (
                not isinstance(scopes, list)
                or not scopes
                or not all(isinstance(scope, str) for scope in scopes)
            ):
                raise ConfigError(f"agent {raw_id!r} scopes must be a non-empty string list")
            unknown_scopes = sorted(set(scopes) - VALID_SCOPES)
            if unknown_scopes:
                raise ConfigError(
                    f"agent {raw_id!r} has unknown scopes: {', '.join(unknown_scopes)}"
                )
            key_digest = digest_secret(key)
            if key_digest in seen_digests:
                raise ConfigError("agent keys must be unique across identities")
            seen_digests.add(key_digest)
            agents[raw_id] = AgentIdentity(
                agent_id=raw_id,
                scopes=frozenset(scopes),
                key_digest=key_digest,
            )

        if not isinstance(approver_key, str) or len(approver_key) < 8:
            raise ConfigError("approver key must be a string of at least 8 characters")
        approver_digest = digest_secret(approver_key)
        if approver_digest in seen_digests:
            raise ConfigError("approver key must be distinct from every agent key")

        if rate_limit_per_minute < 0:
            raise ConfigError("rate limit per minute must be >= 0")
        if rate_limit_burst < 1:
            raise ConfigError("rate limit burst must be >= 1")
        if max_auto_refund_cents < 1:
            raise ConfigError("max auto refund must be >= 1")
        if hard_max_refund_cents < max_auto_refund_cents:
            raise ConfigError("hard max refund must be >= max auto refund")
        if approval_ttl_seconds < 0:
            raise ConfigError("approval ttl must be >= 0")
        if max_idempotency_entries < 1:
            raise ConfigError("max idempotency entries must be >= 1")
        if max_body_bytes < 256:
            raise ConfigError("max body bytes must be >= 256")

        return cls(
            agents=agents,
            approver_key_digest=approver_digest,
            audit_log_path=Path(audit_log_path),
            orders_path=Path(orders_path),
            rate_limit_per_minute=rate_limit_per_minute,
            rate_limit_burst=rate_limit_burst,
            max_auto_refund_cents=max_auto_refund_cents,
            hard_max_refund_cents=hard_max_refund_cents,
            approval_ttl_seconds=approval_ttl_seconds,
            max_idempotency_entries=max_idempotency_entries,
            max_body_bytes=max_body_bytes,
            version=version,
        )

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        source = os.environ if env is None else env
        raw_agent_keys = source.get("TOOLGATE_AGENT_KEYS")

        def int_env(name: str, default: int) -> int:
            raw = source.get(name)
            if raw is None or raw == "":
                return default
            try:
                return int(raw)
            except ValueError as exc:
                raise ConfigError(f"{name} must be an integer") from exc

        agent_keys: Mapping[str, Any] | None = None
        if raw_agent_keys:
            try:
                parsed = json.loads(raw_agent_keys)
            except json.JSONDecodeError as exc:
                raise ConfigError("TOOLGATE_AGENT_KEYS must be valid JSON") from exc
            if not isinstance(parsed, dict):
                raise ConfigError("TOOLGATE_AGENT_KEYS must be a JSON object")
            agent_keys = parsed

        return cls.from_values(
            audit_log_path=source.get("TOOLGATE_AUDIT_LOG", str(DEFAULT_AUDIT_PATH)),
            orders_path=source.get("TOOLGATE_ORDERS_PATH", str(DEFAULT_ORDERS_PATH)),
            agent_keys=agent_keys,
            approver_key=source.get("TOOLGATE_APPROVER_KEY", DEMO_APPROVER_KEY),
            rate_limit_per_minute=int_env("TOOLGATE_RATE_LIMIT_PER_MINUTE", 60),
            rate_limit_burst=int_env("TOOLGATE_RATE_LIMIT_BURST", 10),
            max_auto_refund_cents=int_env("TOOLGATE_MAX_AUTO_REFUND_CENTS", 20000),
            hard_max_refund_cents=int_env("TOOLGATE_HARD_MAX_REFUND_CENTS", 1_000_000),
            approval_ttl_seconds=int_env("TOOLGATE_APPROVAL_TTL_SECONDS", 900),
            max_idempotency_entries=int_env("TOOLGATE_MAX_IDEMPOTENCY_ENTRIES", 2048),
            max_body_bytes=int_env("TOOLGATE_MAX_BODY_BYTES", 8192),
        )
