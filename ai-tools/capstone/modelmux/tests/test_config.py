from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.config import (
    DEFAULT_CONFIG_PATH,
    DEMO_ADMIN_KEY,
    DEMO_API_KEYS,
    ConfigError,
    ModelConfig,
    Settings,
    digest_secret,
)


def raw_config() -> dict:
    return json.loads(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))


def test_default_config_routes_and_prices() -> None:
    config = ModelConfig.from_path(DEFAULT_CONFIG_PATH)
    assert list(config.aliases) == ["coding", "fast", "reasoning", "local"]
    coding = config.candidates("coding")
    assert [(c.provider.name, c.model.model) for c in coding] == [
        ("orbit", "orbit-pro"),
        ("tessera", "tessera-reason"),
        ("local", "local-small"),
    ]
    assert coding[0].model.input_cents_per_mtok == 300
    assert coding[0].model.output_cents_per_mtok == 1500
    assert config.candidates("local")[0].model.input_cents_per_mtok == 0
    assert set(config.providers) == {"orbit", "tessera", "local"}


def test_digest_secret_is_stable_sha256() -> None:
    digest = digest_secret("mm_agent_build_demo")
    assert len(digest) == 64
    assert digest == digest_secret("mm_agent_build_demo")
    assert digest != digest_secret("mm_agent_build_demo2")


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda r: r.pop("providers"), "must contain"),
        (lambda r: r.update(extra={}), "unknown model config keys"),
        (lambda r: r.update(providers=[]), "non-empty object"),
        (lambda r: r["providers"].update({"bad name": r["providers"].pop("orbit")}), "provider name"),
        (lambda r: r["providers"]["orbit"].update(type="other"), "type must be"),
        (lambda r: r["providers"]["orbit"].update(unknown=1), "unknown keys"),
        (lambda r: r["providers"]["orbit"].update(fail_marker=""), "fail_marker"),
        (lambda r: r["providers"]["orbit"].update(latency_ms=True), "latency_ms"),
        (lambda r: r["providers"]["orbit"].update(latency_ms=999999), "latency_ms"),
        (lambda r: r["providers"]["orbit"].update(models={}), "models must be"),
        (lambda r: r["providers"]["orbit"]["models"]["orbit-pro"].update(input_cents_per_mtok=True), "integer >= 0"),
        (lambda r: r["providers"]["orbit"]["models"]["orbit-pro"].update(input_cents_per_mtok=-1), "integer >= 0"),
        (lambda r: r["providers"]["orbit"]["models"]["orbit-pro"].update(output_cents_per_mtok=1.5), "integer >= 0"),
        (lambda r: r["providers"]["orbit"]["models"]["orbit-pro"].update(default_max_tokens=0), "default_max_tokens"),
        (lambda r: r["providers"]["orbit"]["models"]["orbit-pro"].pop("default_max_tokens"), "exactly"),
        (lambda r: r["providers"]["orbit"]["models"].update({"bad model!": r["providers"]["orbit"]["models"].pop("orbit-pro")}), "model name"),
        (lambda r: r["aliases"].update(BadAlias=r["aliases"]["fast"]), "alias"),
        (lambda r: r["aliases"].update(empty=[]), "between 1 and 8"),
        (lambda r: r["aliases"]["fast"].extend([{"provider": "orbit", "model": "orbit-lite"}] * 8), "between 1 and 8"),
        (lambda r: r["aliases"]["fast"].append({"provider": "orbit", "model": "orbit-lite"}), "duplicate route"),
        (lambda r: r["aliases"]["fast"].append({"provider": "nope", "model": "x"}), "does not exist"),
        (lambda r: r["aliases"]["fast"].append({"provider": "orbit", "model": "orbit-lite", "x": 1}), "exactly"),
    ],
)
def test_invalid_model_configs_are_rejected(mutate, message: str) -> None:
    raw = raw_config()
    mutate(raw)
    with pytest.raises(ConfigError, match=message):
        ModelConfig.from_dict(raw)


def test_missing_or_invalid_config_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        ModelConfig.from_path(tmp_path / "missing.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(ConfigError, match="not valid JSON"):
        ModelConfig.from_path(bad)
    array = tmp_path / "array.json"
    array.write_text("[]", encoding="utf-8")
    with pytest.raises(ConfigError, match="JSON object"):
        ModelConfig.from_path(array)


def test_openai_provider_config_accepts_http_url() -> None:
    raw = raw_config()
    raw["providers"]["remote"] = {
        "type": "openai",
        "base_url": "https://api.example.test/v1/",
        "api_key_env": "REMOTE_API_KEY",
        "models": {
            "remote-model": {
                "input_cents_per_mtok": 10,
                "output_cents_per_mtok": 20,
                "default_max_tokens": 64,
            }
        },
    }
    raw["aliases"]["remote"] = [{"provider": "remote", "model": "remote-model"}]
    config = ModelConfig.from_dict(raw)
    remote = config.providers["remote"]
    assert remote.base_url == "https://api.example.test/v1"
    assert remote.api_key_env == "REMOTE_API_KEY"


def test_openai_provider_config_rejects_bad_url() -> None:
    raw = raw_config()
    raw["providers"]["remote"] = {
        "type": "openai",
        "base_url": "ftp://nope",
        "models": {
            "m": {
                "input_cents_per_mtok": 1,
                "output_cents_per_mtok": 2,
                "default_max_tokens": 8,
            }
        },
    }
    with pytest.raises(ConfigError, match="base_url"):
        ModelConfig.from_dict(raw)


def test_settings_from_values_hashes_keys(make_settings, tmp_path: Path) -> None:
    settings = make_settings()
    assert set(settings.identities) == set(DEMO_API_KEYS)
    for identity in settings.identities.values():
        assert len(identity.key_digest) == 64
        assert "mm_agent" not in identity.key_digest
    assert settings.admin_key_digest == digest_secret(DEMO_ADMIN_KEY)
    assert settings.admin_key_digest not in {
        i.key_digest for i in settings.identities.values()
    }
    assert not hasattr(settings, "admin_key")


def test_settings_rejects_bad_identity_config(make_settings) -> None:
    with pytest.raises(ConfigError, match="non-empty JSON object"):
        make_settings(api_keys={})
    with pytest.raises(ConfigError, match="exactly key"):
        make_settings(api_keys={"a": {"key": "12345678", "aliases": ["fast"]}})
    with pytest.raises(ConfigError, match="8 to 256"):
        make_settings(api_keys={"a": {"key": "short", "aliases": ["fast"], "budget_cents": 1}})
    with pytest.raises(ConfigError, match="non-empty string list"):
        make_settings(api_keys={"a": {"key": "12345678", "aliases": [], "budget_cents": 1}})
    with pytest.raises(ConfigError, match="must not contain duplicates"):
        make_settings(api_keys={"a": {"key": "12345678", "aliases": ["fast", "fast"], "budget_cents": 1}})
    with pytest.raises(ConfigError, match="unknown aliases"):
        make_settings(api_keys={"a": {"key": "12345678", "aliases": ["nope"], "budget_cents": 1}})
    with pytest.raises(ConfigError, match="integer >= 0"):
        make_settings(api_keys={"a": {"key": "12345678", "aliases": ["fast"], "budget_cents": -1}})
    with pytest.raises(ConfigError, match="unique"):
        make_settings(
            api_keys={
                "a": {"key": "12345678", "aliases": ["fast"], "budget_cents": 1},
                "b": {"key": "12345678", "aliases": ["fast"], "budget_cents": 1},
            }
        )
    with pytest.raises(ConfigError, match="distinct from every agent key"):
        make_settings(admin_key="12345678", api_keys={"a": {"key": "12345678", "aliases": ["fast"], "budget_cents": 1}})
    with pytest.raises(ConfigError, match="rate limit per minute"):
        make_settings(rate_limit_per_minute=-1)
    with pytest.raises(ConfigError, match="rate limit burst"):
        make_settings(rate_limit_burst=0)
    with pytest.raises(ConfigError, match="provider timeout"):
        make_settings(provider_timeout_ms=10)
    with pytest.raises(ConfigError, match="circuit failure"):
        make_settings(circuit_failure_threshold=0)
    with pytest.raises(ConfigError, match="circuit cooldown"):
        make_settings(circuit_cooldown_seconds=-1)
    with pytest.raises(ConfigError, match="cache ttl"):
        make_settings(cache_ttl_seconds=-1)
    with pytest.raises(ConfigError, match="cache max"):
        make_settings(cache_max_entries=0)
    with pytest.raises(ConfigError, match="max body"):
        make_settings(max_body_bytes=10)


def test_settings_from_values_accepts_path_and_mapping(tmp_path: Path) -> None:
    from_path = Settings.from_values(
        model_config=DEFAULT_CONFIG_PATH,
        trace_log_path=tmp_path / "a.jsonl",
        rate_limit_per_minute=0,
    )
    from_mapping = Settings.from_values(
        model_config=raw_config(),
        trace_log_path=tmp_path / "b.jsonl",
        rate_limit_per_minute=0,
    )
    assert from_path.model_config.aliases == from_mapping.model_config.aliases
    with pytest.raises(ConfigError, match="ModelConfig, mapping, or path"):
        Settings.from_values(model_config=42, trace_log_path=tmp_path / "c.jsonl")


def test_settings_from_env_parses_json_and_defaults(monkeypatch, tmp_path: Path) -> None:
    env = {
        "MODELMUX_CONFIG": str(DEFAULT_CONFIG_PATH),
        "MODELMUX_TRACE_LOG": str(tmp_path / "env.jsonl"),
        "MODELMUX_ADMIN_KEY": "mm_admin_env_secret",
        "MODELMUX_API_KEYS": json.dumps(
            {"solo": {"key": "mm_agent_solo_secret", "aliases": ["fast"], "budget_cents": 7}}
        ),
        "MODELMUX_RATE_LIMIT_PER_MINUTE": "0",
        "MODELMUX_RATE_LIMIT_BURST": "4",
        "MODELMUX_PROVIDER_TIMEOUT_MS": "2500",
        "MODELMUX_CIRCUIT_FAILURE_THRESHOLD": "5",
        "MODELMUX_CIRCUIT_COOLDOWN_SECONDS": "7",
        "MODELMUX_CACHE_TTL_SECONDS": "90",
        "MODELMUX_CACHE_MAX_ENTRIES": "12",
        "MODELMUX_MAX_BODY_BYTES": "2048",
    }
    settings = Settings.from_env(env)
    assert set(settings.identities) == {"solo"}
    identity = settings.identities["solo"]
    assert identity.budget_cents == 7
    assert identity.aliases == frozenset({"fast"})
    assert identity.key_digest == digest_secret("mm_agent_solo_secret")
    assert settings.rate_limit_burst == 4
    assert settings.provider_timeout_ms == 2500
    assert settings.circuit_failure_threshold == 5
    assert settings.circuit_cooldown_seconds == 7
    assert settings.cache_ttl_seconds == 90
    assert settings.cache_max_entries == 12
    assert settings.max_body_bytes == 2048
    assert settings.trace_log_path == tmp_path / "env.jsonl"


def test_settings_from_env_rejects_bad_values(monkeypatch, tmp_path: Path) -> None:
    base = {
        "MODELMUX_CONFIG": str(DEFAULT_CONFIG_PATH),
        "MODELMUX_TRACE_LOG": str(tmp_path / "env.jsonl"),
    }
    with pytest.raises(ConfigError, match="valid JSON"):
        Settings.from_env({**base, "MODELMUX_API_KEYS": "{nope"})
    with pytest.raises(ConfigError, match="JSON object"):
        Settings.from_env({**base, "MODELMUX_API_KEYS": "[]"})
    with pytest.raises(ConfigError, match="must be an integer"):
        Settings.from_env({**base, "MODELMUX_CACHE_MAX_ENTRIES": "many"})
