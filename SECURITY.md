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
  - Known registered keys are redacted from logs, errors, CLI output and provider-returned text.
  - Secret scanning (gitleaks) runs on the full history in CI.
- **Telemetry.** Recognized patterns for secrets and personal data in logs (keys, tokens, JWTs, emails, card numbers, credentialed URLs) are redacted before storage.
- **Ingestion.** Logs need a bearer token. Release events need an HMAC-SHA256 signature with a 5-minute replay window.
- **Supply chain.**
  - The container image installs dependencies from a hash-locked lockfile.
  - It runs as a non-root user.
  - It is published with an SBOM and build provenance.
  - `pip-audit` and `bandit` run in CI.

## Operator responsibilities

- Run one trusted administrative domain per deployment. Restrict access to the deployment directory, database backups, report transcripts and Docker daemon. Use a private network with TLS for remote shippers. The health endpoint is unauthenticated.
- Treat repository URLs, webhook destinations and SMTP settings as privileged configuration. Use read-only repository access, HTTPS and SMTP with certificate verification. Check generic webhook signatures and timestamp freshness and deduplicate event IDs. Limit outbound traffic to approved destinations.
- Redaction is best effort. Source excerpts, novel secret formats and incident details may reach providers and notification recipients. Review logs before ingest and use synthetic data for evaluation.
- The optional Docker socket grants host-level control even from a non-root worker. Dependency setup executes repository code with network access. Use a dedicated disposable host for untrusted code and review the [sandbox limits](docs/guides/sandbox.md).
- Treat development Compose services as local fixtures. Use the generated deployment bundle with private PostgreSQL for operational use.

## Known limits

- Tenant context is not an authentication boundary on its own (threat model, residual risk 8). Do not give untrusted parties database credentials.
- Do not expose the ingest API to the internet without TLS.
- Review each model provider's data-handling terms before sending it real data.
