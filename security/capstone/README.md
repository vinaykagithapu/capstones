# Security capstones

This folder holds Security track capstone projects, one folder per project.

## Published project

| Project | Path | Guide | What it demonstrates |
| --- | --- | --- | --- |
| **toolgate** | [`toolgate`](toolgate/) | [Policy enforcement gateway for agent tool calls](https://vinaykagithapu.github.io/docs/security/capstone/toolgate/) | Default-deny tool policy, hashed agent keys and scopes, injection scanning, PII redaction, code-enforced $200 refund cap with human approval for larger refunds, idempotency, per-agent rate limiting, tamper-evident hash-chained audit log, metrics, hardened Compose, 63 tests and live smoke |

## Hardening work on the published capstones

The [Securing AI Agents](https://vinaykagithapu.github.io/docs/security/securing-ai-agents/track-map/)
track also hardens the MLOps capstone, [`support-agent`](../../mlops/capstone/support-agent/),
and uses it as its running example.

Future Security projects go here as `security/capstone/<project>/` — app,
tests, pinned Dockerfile, smoke script, and README.

Landing page: https://vinaykagithapu.github.io/docs/security/capstone/
