# Changelog

All notable changes to this project. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/) (pre-1.0: minor versions may change behaviour).

## [0.2.0] - unreleased

### Added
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
