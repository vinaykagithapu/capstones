"""Configuration, routing table, and identity settings for modelmux.

Secrets are accepted only from environment variables, a JSON env var, or
explicit test values; they are hashed at startup and never stored in plaintext
on the Settings object.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "models.json"
DEFAULT_TRACE_PATH = PROJECT_ROOT / "var" / "traces.jsonl"

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_ALIAS_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")

# Local demo keys only. Production deployments must inject MODELMUX_API_KEYS
# and MODELMUX_ADMIN_KEY; these values are documented for smoke tests.
DEMO_API_KEYS: dict[str, dict[str, Any]] = {
    "builder": {
        "key": "mm_agent_build_demo",
        "aliases": ["coding", "fast", "reasoning"],
        "budget_cents": 500,
    },
    "edge": {
        "key": "mm_agent_local_demo",
        "aliases": ["local"],
        "budget_cents": 100,
    },
    "probe": {
        "key": "mm_agent_probe_demo",
        "aliases": ["fast"],
        "budget_cents": 1,
    },
}
DEMO_ADMIN_KEY = "mm_admin_demo"


class ConfigError(ValueError):
    """Raised when startup configuration is missing or unsafe."""


def digest_secret(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True)
class ModelSpec:
    provider: str
    model: str
    input_cents_per_mtok: int
    output_cents_per_mtok: int
    default_max_tokens: int


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    type: str
    models: Mapping[str, ModelSpec]
    fail_marker: str | None = None
    latency_ms: int = 0
    base_url: str | None = None
    api_key_env: str | None = None


@dataclass(frozen=True)
class RouteCandidate:
    provider: ProviderSpec
    model: ModelSpec


@dataclass(frozen=True)
class ModelConfig:
    providers: Mapping[str, ProviderSpec]
    aliases: Mapping[str, tuple[RouteCandidate, ...]]

    def candidates(self, alias: str) -> tuple[RouteCandidate, ...]:
        return self.aliases[alias]

    @classmethod
    def from_path(cls, path: str | Path) -> "ModelConfig":
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise ConfigError(f"model config not found: {path}") from exc
        except OSError as exc:
            raise ConfigError(f"model config could not be read: {path}") from exc
        except json.JSONDecodeError as exc:
            raise ConfigError(f"model config is not valid JSON: {exc}") from exc
        return cls.from_dict(raw)

    @classmethod
    def from_dict(cls, raw: Any) -> "ModelConfig":
        if not isinstance(raw, dict):
            raise ConfigError("model config must be a JSON object")
        unknown_root = sorted(set(raw) - {"providers", "aliases"})
        if unknown_root:
            raise ConfigError(f"unknown model config keys: {', '.join(unknown_root)}")
        if "providers" not in raw or "aliases" not in raw:
            raise ConfigError("model config must contain 'providers' and 'aliases'")

        raw_providers = raw["providers"]
        if not isinstance(raw_providers, dict) or not raw_providers:
            raise ConfigError("'providers' must be a non-empty object")

        providers: dict[str, ProviderSpec] = {}
        model_index: dict[tuple[str, str], ModelSpec] = {}
        for provider_name, raw_provider in raw_providers.items():
            if not isinstance(provider_name, str) or not _NAME_RE.fullmatch(provider_name):
                raise ConfigError(
                    f"provider name {provider_name!r} must match {_NAME_RE.pattern}"
                )
            if not isinstance(raw_provider, dict):
                raise ConfigError(f"provider {provider_name!r} must be an object")
            provider_type = raw_provider.get("type")
            if provider_type not in {"fake", "openai"}:
                raise ConfigError(
                    f"provider {provider_name!r} type must be 'fake' or 'openai'"
                )
            allowed_keys = {"type", "models"}
            if provider_type == "fake":
                allowed_keys |= {"fail_marker", "latency_ms"}
            else:
                allowed_keys |= {"base_url", "api_key_env"}
            unknown_provider = sorted(set(raw_provider) - allowed_keys)
            if unknown_provider:
                raise ConfigError(
                    f"provider {provider_name!r} has unknown keys: "
                    + ", ".join(unknown_provider)
                )

            fail_marker: str | None = None
            latency_ms = 0
            base_url: str | None = None
            api_key_env: str | None = None
            if provider_type == "fake":
                marker = raw_provider.get("fail_marker")
                if marker is not None and (
                    not isinstance(marker, str) or not marker.strip()
                ):
                    raise ConfigError(
                        f"provider {provider_name!r} fail_marker must be a non-empty string"
                    )
                fail_marker = marker
                raw_latency = raw_provider.get("latency_ms", 0)
                if not _is_int(raw_latency) or not 0 <= raw_latency <= 60000:
                    raise ConfigError(
                        f"provider {provider_name!r} latency_ms must be 0..60000"
                    )
                latency_ms = raw_latency
            else:
                raw_base_url = raw_provider.get("base_url")
                if not isinstance(raw_base_url, str) or not raw_base_url.startswith(
                    ("http://", "https://")
                ):
                    raise ConfigError(
                        f"provider {provider_name!r} base_url must be an http(s) URL"
                    )
                base_url = raw_base_url.rstrip("/")
                raw_env = raw_provider.get("api_key_env")
                if raw_env is not None and (
                    not isinstance(raw_env, str) or not raw_env.strip()
                ):
                    raise ConfigError(
                        f"provider {provider_name!r} api_key_env must be a non-empty string"
                    )
                api_key_env = raw_env

            raw_models = raw_provider.get("models")
            if not isinstance(raw_models, dict) or not raw_models:
                raise ConfigError(
                    f"provider {provider_name!r} models must be a non-empty object"
                )
            models: dict[str, ModelSpec] = {}
            for model_name, raw_model in raw_models.items():
                if not isinstance(model_name, str) or not _MODEL_RE.fullmatch(model_name):
                    raise ConfigError(
                        f"model name {model_name!r} in provider {provider_name!r} is invalid"
                    )
                if not isinstance(raw_model, dict):
                    raise ConfigError(
                        f"model {model_name!r} in provider {provider_name!r} must be an object"
                    )
                expected_model_keys = {
                    "input_cents_per_mtok",
                    "output_cents_per_mtok",
                    "default_max_tokens",
                }
                if set(raw_model) != expected_model_keys:
                    raise ConfigError(
                        f"model {model_name!r} in provider {provider_name!r} must have "
                        "exactly input_cents_per_mtok, output_cents_per_mtok, default_max_tokens"
                    )
                input_price = raw_model["input_cents_per_mtok"]
                output_price = raw_model["output_cents_per_mtok"]
                default_max = raw_model["default_max_tokens"]
                if not _is_int(input_price) or input_price < 0:
                    raise ConfigError(
                        f"model {model_name!r} input_cents_per_mtok must be an integer >= 0"
                    )
                if not _is_int(output_price) or output_price < 0:
                    raise ConfigError(
                        f"model {model_name!r} output_cents_per_mtok must be an integer >= 0"
                    )
                if not _is_int(default_max) or not 1 <= default_max <= 4096:
                    raise ConfigError(
                        f"model {model_name!r} default_max_tokens must be 1..4096"
                    )
                spec = ModelSpec(
                    provider=provider_name,
                    model=model_name,
                    input_cents_per_mtok=input_price,
                    output_cents_per_mtok=output_price,
                    default_max_tokens=default_max,
                )
                models[model_name] = spec
                model_index[(provider_name, model_name)] = spec

            providers[provider_name] = ProviderSpec(
                name=provider_name,
                type=provider_type,
                models=models,
                fail_marker=fail_marker,
                latency_ms=latency_ms,
                base_url=base_url,
                api_key_env=api_key_env,
            )

        raw_aliases = raw["aliases"]
        if not isinstance(raw_aliases, dict) or not raw_aliases:
            raise ConfigError("'aliases' must be a non-empty object")
        if len(raw_aliases) > 64:
            raise ConfigError("at most 64 aliases may be configured")
        aliases: dict[str, tuple[RouteCandidate, ...]] = {}
        for alias, raw_routes in raw_aliases.items():
            if not isinstance(alias, str) or not _ALIAS_RE.fullmatch(alias):
                raise ConfigError(
                    f"alias {alias!r} must match {_ALIAS_RE.pattern}"
                )
            if not isinstance(raw_routes, list) or not 1 <= len(raw_routes) <= 8:
                raise ConfigError(
                    f"alias {alias!r} must have between 1 and 8 route candidates"
                )
            routes: list[RouteCandidate] = []
            seen: set[tuple[str, str]] = set()
            for raw_route in raw_routes:
                if not isinstance(raw_route, dict) or set(raw_route) != {"provider", "model"}:
                    raise ConfigError(
                        f"alias {alias!r} route must have exactly 'provider' and 'model'"
                    )
                provider_name = raw_route["provider"]
                model_name = raw_route["model"]
                if not isinstance(provider_name, str) or not isinstance(model_name, str):
                    raise ConfigError(
                        f"alias {alias!r} route provider/model must be strings"
                    )
                key = (provider_name, model_name)
                if key in seen:
                    raise ConfigError(f"alias {alias!r} has a duplicate route {provider_name}/{model_name}")
                seen.add(key)
                model = model_index.get(key)
                if model is None:
                    raise ConfigError(
                        f"alias {alias!r} route {provider_name}/{model_name} does not exist"
                    )
                routes.append(RouteCandidate(provider=providers[provider_name], model=model))
            aliases[alias] = tuple(routes)

        return cls(providers=providers, aliases=aliases)


@dataclass(frozen=True)
class ApiIdentity:
    identity_id: str
    key_digest: str
    aliases: frozenset[str]
    budget_cents: int


@dataclass(frozen=True)
class Settings:
    model_config: ModelConfig
    identities: Mapping[str, ApiIdentity]
    admin_key_digest: str
    trace_log_path: Path
    rate_limit_per_minute: int = 60
    rate_limit_burst: int = 10
    provider_timeout_ms: int = 10000
    circuit_failure_threshold: int = 3
    circuit_cooldown_seconds: int = 30
    cache_ttl_seconds: int = 300
    cache_max_entries: int = 256
    max_body_bytes: int = 65536
    version: str = "1.0.0"

    @classmethod
    def from_values(
        cls,
        *,
        model_config: ModelConfig | Mapping[str, Any] | str | Path,
        trace_log_path: str | Path,
        api_keys: Mapping[str, Mapping[str, Any]] | None = None,
        admin_key: str = DEMO_ADMIN_KEY,
        rate_limit_per_minute: int = 60,
        rate_limit_burst: int = 10,
        provider_timeout_ms: int = 10000,
        circuit_failure_threshold: int = 3,
        circuit_cooldown_seconds: int = 30,
        cache_ttl_seconds: int = 300,
        cache_max_entries: int = 256,
        max_body_bytes: int = 65536,
        version: str = "1.0.0",
    ) -> "Settings":
        if isinstance(model_config, ModelConfig):
            config = model_config
        elif isinstance(model_config, (str, Path)):
            config = ModelConfig.from_path(model_config)
        elif isinstance(model_config, Mapping):
            config = ModelConfig.from_dict(model_config)
        else:
            raise ConfigError("model_config must be a ModelConfig, mapping, or path")

        raw_identities = api_keys if api_keys is not None else DEMO_API_KEYS
        if not isinstance(raw_identities, Mapping) or not raw_identities:
            raise ConfigError("api keys must be a non-empty JSON object")

        identities: dict[str, ApiIdentity] = {}
        seen_digests: set[str] = set()
        for raw_id, spec in raw_identities.items():
            if not isinstance(raw_id, str) or not _NAME_RE.fullmatch(raw_id):
                raise ConfigError(
                    f"identity id {raw_id!r} must match {_NAME_RE.pattern}"
                )
            if not isinstance(spec, Mapping):
                raise ConfigError(f"identity {raw_id!r} entry must be an object")
            if set(spec) != {"key", "aliases", "budget_cents"}:
                raise ConfigError(
                    f"identity {raw_id!r} must have exactly key, aliases, budget_cents"
                )
            key = spec["key"]
            aliases = spec["aliases"]
            budget_cents = spec["budget_cents"]
            if not isinstance(key, str) or not 8 <= len(key) <= 256:
                raise ConfigError(
                    f"identity {raw_id!r} key must be a string of 8 to 256 characters"
                )
            if (
                not isinstance(aliases, list)
                or not aliases
                or not all(isinstance(alias, str) for alias in aliases)
            ):
                raise ConfigError(f"identity {raw_id!r} aliases must be a non-empty string list")
            if len(set(aliases)) != len(aliases):
                raise ConfigError(f"identity {raw_id!r} aliases must not contain duplicates")
            unknown_aliases = sorted(set(aliases) - set(config.aliases))
            if unknown_aliases:
                raise ConfigError(
                    f"identity {raw_id!r} has unknown aliases: {', '.join(unknown_aliases)}"
                )
            if not _is_int(budget_cents) or budget_cents < 0:
                raise ConfigError(f"identity {raw_id!r} budget_cents must be an integer >= 0")
            key_digest = digest_secret(key)
            if key_digest in seen_digests:
                raise ConfigError("api keys must be unique across identities")
            seen_digests.add(key_digest)
            identities[raw_id] = ApiIdentity(
                identity_id=raw_id,
                key_digest=key_digest,
                aliases=frozenset(aliases),
                budget_cents=budget_cents,
            )

        if not isinstance(admin_key, str) or not 8 <= len(admin_key) <= 256:
            raise ConfigError("admin key must be a string of 8 to 256 characters")
        admin_digest = digest_secret(admin_key)
        if admin_digest in seen_digests:
            raise ConfigError("admin key must be distinct from every agent key")

        if not _is_int(rate_limit_per_minute) or rate_limit_per_minute < 0:
            raise ConfigError("rate limit per minute must be >= 0")
        if not _is_int(rate_limit_burst) or rate_limit_burst < 1:
            raise ConfigError("rate limit burst must be >= 1")
        if not _is_int(provider_timeout_ms) or provider_timeout_ms < 50:
            raise ConfigError("provider timeout must be >= 50 ms")
        if not _is_int(circuit_failure_threshold) or circuit_failure_threshold < 1:
            raise ConfigError("circuit failure threshold must be >= 1")
        if not _is_int(circuit_cooldown_seconds) or circuit_cooldown_seconds < 0:
            raise ConfigError("circuit cooldown must be >= 0")
        if not _is_int(cache_ttl_seconds) or cache_ttl_seconds < 0:
            raise ConfigError("cache ttl must be >= 0")
        if not _is_int(cache_max_entries) or cache_max_entries < 1:
            raise ConfigError("cache max entries must be >= 1")
        if not _is_int(max_body_bytes) or max_body_bytes < 256:
            raise ConfigError("max body bytes must be >= 256")

        return cls(
            model_config=config,
            identities=identities,
            admin_key_digest=admin_digest,
            trace_log_path=Path(trace_log_path),
            rate_limit_per_minute=rate_limit_per_minute,
            rate_limit_burst=rate_limit_burst,
            provider_timeout_ms=provider_timeout_ms,
            circuit_failure_threshold=circuit_failure_threshold,
            circuit_cooldown_seconds=circuit_cooldown_seconds,
            cache_ttl_seconds=cache_ttl_seconds,
            cache_max_entries=cache_max_entries,
            max_body_bytes=max_body_bytes,
            version=version,
        )

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        source = os.environ if env is None else env

        def int_env(name: str, default: int) -> int:
            raw = source.get(name)
            if raw is None or raw == "":
                return default
            try:
                return int(raw)
            except ValueError as exc:
                raise ConfigError(f"{name} must be an integer") from exc

        raw_keys = source.get("MODELMUX_API_KEYS")
        api_keys: Mapping[str, Any] | None = None
        if raw_keys:
            try:
                parsed = json.loads(raw_keys)
            except json.JSONDecodeError as exc:
                raise ConfigError("MODELMUX_API_KEYS must be valid JSON") from exc
            if not isinstance(parsed, dict):
                raise ConfigError("MODELMUX_API_KEYS must be a JSON object")
            api_keys = parsed

        config_path = source.get("MODELMUX_CONFIG", str(DEFAULT_CONFIG_PATH))
        config = ModelConfig.from_path(config_path)

        return cls.from_values(
            model_config=config,
            trace_log_path=source.get("MODELMUX_TRACE_LOG", str(DEFAULT_TRACE_PATH)),
            api_keys=api_keys,
            admin_key=source.get("MODELMUX_ADMIN_KEY", DEMO_ADMIN_KEY),
            rate_limit_per_minute=int_env("MODELMUX_RATE_LIMIT_PER_MINUTE", 60),
            rate_limit_burst=int_env("MODELMUX_RATE_LIMIT_BURST", 10),
            provider_timeout_ms=int_env("MODELMUX_PROVIDER_TIMEOUT_MS", 10000),
            circuit_failure_threshold=int_env("MODELMUX_CIRCUIT_FAILURE_THRESHOLD", 3),
            circuit_cooldown_seconds=int_env("MODELMUX_CIRCUIT_COOLDOWN_SECONDS", 30),
            cache_ttl_seconds=int_env("MODELMUX_CACHE_TTL_SECONDS", 300),
            cache_max_entries=int_env("MODELMUX_CACHE_MAX_ENTRIES", 256),
            max_body_bytes=int_env("MODELMUX_MAX_BODY_BYTES", 65536),
        )
