# Deploying Sentinel AI

This guide runs Sentinel on one Linux host with Docker Compose, using the image published on GitHub Container Registry. That covers small teams and large production estates alike. Sentinel's load is your log volume, and one host with PostgreSQL handles millions of log lines a day. To connect your services afterwards, see [connecting-your-project.md](connecting-your-project.md).

## What you get

| Container | Role |
|---|---|
| `postgres` | PostgreSQL 16 with pgvector. Internal network only; no port is published. |
| `setup` | One-shot. Applies migrations, then creates or rotates the services' database login. Runs on every `up`, so upgrades migrate first. |
| `ingest` | HTTP API for logs (NDJSON, OTLP/HTTP JSON) and signed release events. |
| `detect` | Evaluates detection rules every 10 s and opens or resolves incidents. |
| `backup` | On demand. Writes a `pg_dump` to `deploy/backups/`. |

**Security defaults:**
- Services log in as `sentinel_telemetry`. It is not a superuser, cannot bypass row-level security and can act only as `r_telemetry`.
- Containers run as a non-root user.
- The ingest port binds to `127.0.0.1` unless you change it.

## Requirements

- A Linux host (x86-64 or ARM64) with Docker Engine 24+ and the Compose plugin. A small VM (2 vCPU, 4 GB RAM, 40 GB disk) is enough to start.
- Your project's `sentinel.yaml` ([connecting-your-project.md §2](connecting-your-project.md#2-describe-your-project-sentinelyaml)).
- Windows and macOS hosts work for evaluation through Docker Desktop or WSL2.

## 1. Get the bundle and configure it

```sh
git clone https://github.com/gowtham3172004/SentinelAI.git
cd SentinelAI
git checkout v0.2.0                     # the release you deploy
cp deploy/.env.example deploy/.env      # git-ignored; never commit it
chmod 600 deploy/.env
```

Fill in every value in `deploy/.env`:

| Variable | What it is |
|---|---|
| `SENTINELAI_VERSION` | Image version, for example `0.2.0`. Pin it; do not use `latest`. |
| `SENTINELAI_TARGET_CONFIG` | Absolute path to your `sentinel.yaml` |
| `SENTINELAI_ADMIN_DB_PASSWORD` | Database administrator, used only by `setup` and `backup` |
| `SENTINELAI_TELEMETRY_DB_PASSWORD` | The services' login (at least 16 characters) |
| `SENTINELAI_INGEST_TOKEN` | Bearer token your log shippers send |
| `SENTINELAI_RELEASE_WEBHOOK_SECRET` | HMAC key your CI signs release events with |

Generate each secret with `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.

## 2. Start it

```sh
docker compose -f deploy/compose.yaml --env-file deploy/.env up -d --wait
docker compose -f deploy/compose.yaml --env-file deploy/.env ps
curl -fsS http://127.0.0.1:8090/healthz      # {"status":"ok","version":"0.2.0"}
```

## 3. Expose ingestion safely

Log shippers and CI need to reach the ingest API. Choose one:
- **Recommended:** keep `SENTINELAI_INGEST_BIND=127.0.0.1` and put a TLS reverse proxy (Caddy, nginx, Traefik or a cloud load balancer) in front of `127.0.0.1:8090`. Every request already needs the bearer token or an HMAC signature; TLS keeps those secrets off the wire.
- **Private network only:** set `SENTINELAI_INGEST_BIND` to the host's private address (for example `10.0.0.5`) when every shipper sits inside the same VPC or VPN.

Do not expose port 8090 to the internet without TLS.

Minimal Caddy example:

```
sentinel.example.com {
    reverse_proxy 127.0.0.1:8090
}
```

Then follow [connecting-your-project.md](connecting-your-project.md) §3–§4 with `https://sentinel.example.com` as the host.

## 4. Operate it

**See incidents.** The CLI is in the image:

```sh
docker compose -f deploy/compose.yaml --env-file deploy/.env exec detect sentinelai incidents list
docker compose -f deploy/compose.yaml --env-file deploy/.env exec detect sentinelai incidents show INC-1000
```

**Back up.** Run this daily from cron, then copy `deploy/backups/` off the host:

```sh
docker compose -f deploy/compose.yaml --env-file deploy/.env run --rm backup
```

Dumps contain your telemetry. Store them encrypted and with the same access controls as production logs.

**Restore** into a fresh deployment of the same release. Dumps keep object owners, and the database roles are cluster-wide (not in the dump), so `setup` must create them before the restore:

```sh
DC="docker compose -f deploy/compose.yaml --env-file deploy/.env"
$DC up -d --wait postgres
$DC run --rm setup                       # creates roles, schema and the service login
$DC exec -T postgres pg_restore -U postgres -d sentinel --clean --if-exists --single-transaction \
    < deploy/backups/sentinel-YYYYMMDDTHHMMSSZ.dump
$DC up -d --wait
```

This procedure is tested end to end: back up, destroy the volume, restore, then ingest again.

**Verify integrity.** The audit log is hash-chained per tenant:

```sh
docker compose -f deploy/compose.yaml --env-file deploy/.env run --rm --entrypoint sh setup -c 'sentinelai audit verify'
```

**Upgrade.** Back up first, then:

```sh
git fetch --tags && git checkout vX.Y.Z      # bundle changes travel with the release
# set SENTINELAI_VERSION=X.Y.Z in deploy/.env
docker compose -f deploy/compose.yaml --env-file deploy/.env pull
docker compose -f deploy/compose.yaml --env-file deploy/.env up -d --wait
```

`setup` runs first and applies any new migrations; `ingest` and `detect` start only after it succeeds. Each release's notes say whether a migration is irreversible.

**Rotate the services' database password.** Change `SENTINELAI_TELEMETRY_DB_PASSWORD` and run `up -d --wait` again. `setup` updates the login and the services restart with the new value.

## 5. Model providers (investigation phase)

Detection never calls a model and sends no data to any provider. Later milestones (investigation and patching) use the LLM gateway. Supported providers:

| Provider | Key variable | Adapter |
|---|---|---|
| Anthropic Claude | `ANTHROPIC_API_KEY` | Official Anthropic SDK (Messages API, schema-enforced JSON) |
| OpenAI | `OPENAI_API_KEY` | OpenAI-compatible |
| Google Gemini | `GEMINI_API_KEY` | OpenAI-compatible endpoint |
| Groq, OpenRouter, Cerebras, Mistral | `<NAME>_API_KEY` | OpenAI-compatible |
| Ollama, LM Studio, vLLM | none (local) | OpenAI-compatible |

Provide keys to containers through your secret store or an env file outside the repository. Before sending real data to any provider, review its data-handling terms (`terms` in `providers.yaml`).

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `setup` exits with `password must be at least 16 characters` | Lengthen `SENTINELAI_TELEMETRY_DB_PASSWORD` |
| `ingest` unhealthy, `unknown tenant` in its logs | `SENTINELAI_TENANT` names a tenant that does not exist; the default tenant is `default` |
| Shippers get `401` | Wrong bearer token, or the reverse proxy strips the `Authorization` header |
| Release events get `401 stale or future timestamp` | CI clock skew above 5 minutes; sync time (NTP) |
| `set SENTINELAI_... in deploy/.env` when starting | A required value is empty in `deploy/.env` |
