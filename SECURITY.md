# Security policy

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub: **Security → Report a vulnerability** on this repository. Do not open a public issue.

Include the affected version, the steps to reproduce, and the impact you expect. You will get an acknowledgement within 5 working days. Fixes are released as a patch version, and the advisory is published once a fixed release is available.

## Supported versions

Sentinel AI is pre-1.0. Only the latest release receives security fixes.

## What Sentinel protects, and how

The threat model is in [docs/design/04-security-and-threat-model.md](docs/design/04-security-and-threat-model.md). In summary:

- **Tenant isolation.** PostgreSQL row-level security is forced on every tenant table, and `current_tenant()` fails closed. Services act through least-privilege group roles from the authority matrix.
- **Tamper evidence.** Each tenant has a hash-chained audit log; `sentinelai audit verify` recomputes it.
- **Secrets.**
  - API keys live in the user configuration directory or the environment, never in the repository.
  - Keys are redacted from logs, errors, CLI output and provider-returned text.
  - Secret scanning (gitleaks) runs on the full history in CI.
- **Telemetry.** Secrets and personal data in logs (keys, tokens, JWTs, emails, card numbers, credentialed URLs) are redacted before storage.
- **Ingestion.** Logs need a bearer token. Release events need an HMAC-SHA256 signature with a 5-minute replay window.
- **Supply chain.**
  - The container image installs dependencies from a hash-locked lockfile.
  - It runs as a non-root user.
  - It is published with an SBOM and build provenance.
  - `pip-audit` and `bandit` run in CI.

## Known limits

- Tenant context is not an authentication boundary on its own (threat model, residual risk 8). Do not give untrusted parties database credentials.
- Do not expose the ingest API to the internet without TLS.
- Review each model provider's data-handling terms before sending it real data.
