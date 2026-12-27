# Changelog

All notable changes to this project. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/) (pre-1.0: minor versions may change behaviour).

## [0.2.0] - unreleased

### Added
- **LangGraph investigation graph** (ADR-025): gather → hypothesize ⇄ check → conclude → reproduce ⇄ → suggest fix ⇄ → verify ⇄ → report.
  - Bounded loops; deterministic checks gate every model output.
  - LangSmith tracing is forced off, so evidence and code never leave through it.
- **Sandbox reproduction and fix verification** (`sandbox:` in `sentinel.yaml`, opt-in):
  - The AI writes a failing test, which runs in a hardened container (no network, no capabilities, resource limits, timeout) at the deployed revision. It must fail with the same exception in the same function.
  - The AI then proposes exact edits within the scope policy. A fix counts as verified only when the test passes, together with the regression suite if configured.
  - Python and Node.js defaults. Runs on this host's Docker (`deploy init --sandbox`) or a separate Docker host, with gVisor supported.
- **Suggested fixes in every code-defect report:** a diff with a clear verified, unverified or failed label. Sentinel never applies changes itself.
- **Email reports over SMTP:** STARTTLS, SSL or plain, with login. An incident notice, then the full report (root cause, evidence, code, reproduction, fix) as HTML and plain text.
- **`sentinelai ship FILE --follow`:** sends plain-text or JSON log files. Multi-line Python, Java, Node.js and Go stack traces are grouped into one record. Handles rotation, retries and idempotent batches.
- **No clone needed:**
  - `sentinelai deploy init` writes `sentinel-deploy/` (compose.yaml, .env with secrets, .gitignore).
  - `sentinelai up`, `status`, `down` and `backup` manage the stack.
  - Operator commands (`report`, `incidents ...`) run inside the deployment automatically when no database URL is set.
- **Getting started in four steps:**
  - `sentinelai init` writes a commented `sentinel.yaml` for any project (detects language, code folders and git remote; never copies credentials).
  - `sentinelai deploy init` writes `deploy/.env` with fresh secrets.
  - `sentinelai send-deploy` reports a deploy or config change from CI in one signed request.
- **Investigations** (lean MVP increment 5):
  - Every new incident is investigated by the new `worker` service. It freezes a hashed evidence bundle: summary, signals, stack traces, timeline, release, ranked code, excerpts and commits.
  - Without a model the report is deterministic, and no data leaves. With a configured model (`SENTINELAI_LLM_PROVIDER`, `SENTINELAI_LLM_MODEL`), the report must give rival hypotheses, including a non-code alternative, each citing bundle evidence.
  - Invalid citations get one repair, then fall back to the deterministic report. Rate limits retry later.
  - The incident moves to `awaiting_human`.
  - `sentinelai investigate`, `sentinelai report`, `sentinelai worker`.
  - Migration 0003: `investigations`, with the bundle frozen by grants.
- **Notifications:** one webhook (`SENTINELAI_WEBHOOK_URL`) for incidents and reports. Slack and Discord messages, or HMAC-signed JSON. Delivered at least once from the outbox. `sentinelai notify-test` checks it.
- Private repositories: `SENTINELAI_GIT_TOKEN`, passed to git through its environment, never in argv or URLs.
- **Model providers:**
  - Anthropic Claude through the official Anthropic SDK (schema-enforced JSON output, rate-limit headers, the same error and redaction guarantees as other providers). See ADR-024.
  - An OpenAI preset. Gemini, Groq, OpenRouter, Cerebras, Mistral, Ollama and LM Studio remain supported.
  - `send_temperature: false` per provider, for reasoning models that reject a temperature.
- **Production deployment bundle** (`deploy/compose.yaml`):
  - Runs the published image.
  - PostgreSQL on an internal network.
  - Services log in as an unprivileged login.
  - On-demand backups; a backup/restore round trip is tested.
  - See `docs/guides/deploying.md`.
- `sentinelai db create-login`: creates or rotates a service login that is a member of exactly one group role. The password comes from an environment variable and is never printed.
- **Release pipeline:**
  - Tags publish a multi-arch (amd64, arm64) image to `ghcr.io` with an SBOM and build provenance.
  - Each tag also gets a GitHub Release with the wheel and sdist.
- **CI** builds the image, checks that it runs as non-root, and validates the deployment bundle on every pull request.
- `SECURITY.md`, `CONTRIBUTING.md` and Dependabot configuration.
- **Code intelligence** (D2 §7):
  - Read-only git mirrors (`sentinelai code mirror`), read through git objects only; mirrors carrying hooks, filters or textconv settings are refused.
  - Queries pinned to a revision: search, symbols and functions (Python), file ranges, blame, log, diff, and archives with a SHA-256.
  - `sentinelai incidents localize`: maps an incident's real stack frames onto the deployed revision, computes the suspect range between releases, and ranks candidate locations with an explained score.
  - `repository:` section in `sentinel.yaml`; the image now includes git and a `/data` volume for mirrors.

### Changed
- **Repository layout:** the D1/D2 baseline documents move to `docs/baseline/`; the dev stack drops the unused OpenTelemetry Collector container.
- **README:** rewritten around the four-step start.
- **Production bundle:** adds the `worker` service and a `sentinel_worker` login (`r_orch`).
- **Incident commands:** work under any service login that can read incidents.
- The demo traffic runner accepts any HTTP client with a `request` method (httpx or httpx2).

## [0.1.0] - 2026-11-04 (development milestone, not tagged)

### Added
- **Telemetry ingestion:**
  - Sources: JSON log files (with rotation), NDJSON over HTTP, OTLP/HTTP JSON and signed release events.
  - Processing: multi-dialect normalisation and redaction of secrets and personal data.
- **Deterministic incident detection:**
  - Error rate, exception spike and latency rules, with hysteresis.
  - Correlation with deploys and config changes.
  - Classification as code, configuration, infrastructure, external dependency or performance, with reasons.
- **Schema spine:**
  - Tenancy with forced row-level security.
  - A per-tenant hash-chained audit log.
  - A job queue and outbox with at-least-once delivery.
- A demo shop service with three deterministic fault scenarios (code, configuration, infrastructure) and ground truth.
- The LLM gateway (OpenAI-compatible adapter, structured output with fallbacks) and `providers probe`/`try`.
