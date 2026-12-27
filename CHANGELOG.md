# Changelog

All notable changes to this project. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/) (pre-1.0: minor versions may change behaviour).

## [0.2.0](docs/releases/0.2.0.md) - 2026-12-27

### Added
- **System prediction battery** (03 §6.4; battery v2, ADR-0026): eight deterministic predicates (release correlation, suspect range, config precedence, connection errors in library code, dependency changes, latency shift, ...) are evaluated per incident.
  - A conclusion they refute is rejected.
  - "Supported" requires a confirmed discriminating prediction.
  - Reports show an evidence level per hypothesis and for the conclusion: hypothesis, supported, reproduced or verified.
- **Record, replay, resume:**
  - Every investigation stores a transcript (starting facts, model calls, sandbox calls).
  - `sentinelai replay INC-n` re-runs it exactly, with no model or Docker, and checks the report is identical.
  - Interrupted runs resume without repeating model calls.
- **Benchmark:** `sentinelai benchmark validate|run`.
  - 24 scenarios in Python, JavaScript, TypeScript and Go.
  - Real failures triggered in the sandbox, a real model, and scoring against hidden ground truth, including a hidden test applied to every suggested fix.
  - Results in `benchmarks/results/`.
- **Live tests against real providers:** secrets never reach the provider; a nonexistent model, a timeout and truncated output end safely.
- Go stack traces are understood (`panic:` + goroutine frames).
- Suggested fixes include machine-applicable edits.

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

### Fixed

- Existing deployments can add local Docker access with `sentinelai deploy enable-sandbox` while keeping their Compose configuration and credentials.
- Battery v2 checks deployment history around a recurring fingerprint's first occurrence even when that occurrence predates the incident timeline.

- `ship` follows the local deployment port unless a URL is supplied. Incidents without a route use the service name in their title.
- JSON extraction no longer cuts an object short when a code fence appears inside a JSON string (found by property-based testing).
- LangSmith tracing is forced off on every investigation, not only at import.
- The benchmark's "reports rejected" metric now includes conclusions refuted by the prediction battery, as its documentation says.
- **Prediction battery v2** (ADR-0026). Battery v1 (03 §6.4 as first written) refuted the true cause in 6 of 24 benchmark scenarios, and on a new user's first report. The fixes:
  - `code_defect` and `regression_from_release` are now separate. Only a regression predicts a preceding deploy.
  - "The crashing code changed in the release" supports a code cause, but its absence no longer contradicts one: a release that renames a field crashes an unchanged caller.
  - Missing evidence is now `insufficient_data` instead of `false`:
    - no deploy or config change ever recorded, checked over the whole history rather than the 2-hour window;
    - fewer than 50 request durations in the baseline hour or the incident window.
  - Reports list each hypothesis's confirmed, contradicted and untested predictions.
  - Results, same 24 scenarios: true cause refuted 6/24 → 0/24. Wrong causes ruled out fall from 80% to 58%; every lost refutation came from absent data.
  - With Groq gpt-oss-120b, on the same 22 scenarios: fixes passing the hidden test rose from 14 to 17 and verified fixes from 11 to 16, with no deterministic fallbacks.
  - Battery v1 is kept unchanged: investigations recorded with it replay exactly, and `sentinelai replay` prints the battery version used.
- The benchmark records v1 and v2 battery metrics for every scenario on the same facts: true cause refuted or supported, wrong causes refuted, and untested predictions.

### Known issues
- Without a suspected deploy (a latent bug, or a service that never reports deploys), reports have no code location, reproduction or fix. Code localisation starts from the suspected release's revision. This predates battery v2.
- The plain-text log parser does not recognise a bare Node.js `Error: ...` line (for example `Error: connect ECONNREFUSED`) as an exception. Typed errors (`TypeError`, `SequelizeConnectionRefusedError`, ...) are recognised.
- gVisor (`SENTINELAI_SANDBOX_RUNTIME=runsc`) has not been tested.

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
