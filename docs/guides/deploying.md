# Deploying Sentinel AI

This guide runs Sentinel on one Linux host with Docker Compose, using the image published on GitHub Container Registry. That covers small teams and large production estates alike. Sentinel's load is your log volume, and one host with PostgreSQL handles millions of log lines a day. To connect your services afterwards, see [connecting-your-project.md](connecting-your-project.md).

## What you get

| Container | Role |
|---|---|
| `postgres` | PostgreSQL 16 with pgvector. Internal network only; no port is published. |
| `setup` | One-shot. Applies migrations, then creates or rotates the services' database login. Runs on every `up`, so upgrades migrate first. |
| `ingest` | HTTP API for logs (NDJSON, OTLP/HTTP JSON) and signed release events. |
| `detect` | Evaluates detection rules every 10 s and opens or resolves incidents. |
| `worker` | Investigates each new incident, stores the report and sends notifications. Holds the repository mirrors. |
| `backup` | On demand. Writes a `pg_dump` to `deploy/backups/`. |

**Security defaults:**
- Services log in as dedicated, unprivileged logins: `sentinel_telemetry` (ingest, detect) and `sentinel_worker` (worker). Neither is a superuser or can bypass row-level security; each can act only as its own group role.
- Containers run as a non-root user.
- The ingest port binds to `127.0.0.1` unless you change it.

## Requirements

- A Linux host (x86-64 or ARM64) with Docker Engine 24+ and the Compose plugin. A small VM (2 vCPU, 4 GB RAM, 40 GB disk) is enough to start.
- Your project's `sentinel.yaml` ([connecting-your-project.md §2](connecting-your-project.md#2-describe-your-project-sentinelyaml)).
- Windows and macOS hosts work for evaluation through Docker Desktop or WSL2.

## 1. Configure

On the server (or your laptop), with the CLI installed (`uv tool install git+https://github.com/gowtham3172004/SentinelAI`), run this in a folder that has your project's `sentinel.yaml`:

```sh
sentinelai deploy init        # writes sentinel-deploy/: compose.yaml, .env, .gitignore
```

`.env` is private (mode 600, git-ignored) and gets a fresh random value for every secret:

| Variable | What it is |
|---|---|
| `SENTINELAI_VERSION` | Image version. Pinned to the release; do not use `latest`. |
| `SENTINELAI_TARGET_CONFIG` | Absolute path to your `sentinel.yaml` |
| `SENTINELAI_ADMIN_DB_PASSWORD` | Database administrator, used only by `setup` and `backup` |
| `SENTINELAI_TELEMETRY_DB_PASSWORD`, `SENTINELAI_WORKER_DB_PASSWORD` | The services' logins |
| `SENTINELAI_INGEST_TOKEN` | Bearer token for log shippers (`sentinelai ship` reads it from here) |
| `SENTINELAI_RELEASE_WEBHOOK_SECRET` | HMAC key CI signs deploy events with (`sentinelai send-deploy`) |
| `SENTINELAI_LLM_*` + key (optional) | AI root cause, reproduction and suggested fix (section 5) |
| `SENTINELAI_SMTP_*` (optional) | Email reports (section 5) |
| `SENTINELAI_WEBHOOK_URL` (optional) | Slack, Discord or HTTPS notifications |
| `SENTINELAI_GIT_TOKEN` (optional) | Read-only token for a private repository |

To fill it in by hand instead, copy `deploy/.env.example` from this repository.

## 2. Start it

```sh
sentinelai up                 # docker compose up -d --wait, with the files above
sentinelai status             # services and health
curl -fsS http://127.0.0.1:8090/healthz      # {"status":"ok","version":"0.2.0"}
```

Prefer plain Docker Compose? `docker compose -f sentinel-deploy/compose.yaml --env-file sentinel-deploy/.env up -d --wait` does the same.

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
sentinelai incidents list
sentinelai report INC-1000
```

**Back up.** Run this daily from cron, then copy `deploy/backups/` off the host:

```sh
sentinelai backup
```

Dumps contain your telemetry. Store them encrypted and with the same access controls as production logs.

**Restore** into a fresh deployment of the same release. Dumps keep object owners, and the database roles are cluster-wide (not in the dump), so `setup` must create them before the restore:

```sh
DC="docker compose -f sentinel-deploy/compose.yaml --env-file sentinel-deploy/.env"
$DC up -d --wait postgres
$DC run --rm setup                       # creates roles, schema and the service login
$DC exec -T postgres pg_restore -U postgres -d sentinel --clean --if-exists --single-transaction \
    < deploy/backups/sentinel-YYYYMMDDTHHMMSSZ.dump
$DC up -d --wait
```

This procedure is tested end to end: back up, destroy the volume, restore, then ingest again.

**Verify integrity.** The audit log is hash-chained per tenant:

```sh
docker compose -f sentinel-deploy/compose.yaml --env-file sentinel-deploy/.env run --rm --entrypoint sh setup -c 'sentinelai audit verify'
```

**Upgrade.** Back up first, then:

```sh
git fetch --tags && git checkout vX.Y.Z      # bundle changes travel with the release
# set SENTINELAI_VERSION=X.Y.Z in sentinel-deploy/.env
docker compose -f sentinel-deploy/compose.yaml --env-file sentinel-deploy/.env pull
sentinelai up
```

`setup` runs first and applies any new migrations; `ingest` and `detect` start only after it succeeds. Each release's notes say whether a migration is irreversible.

**Rotate the services' database password.** Change `SENTINELAI_TELEMETRY_DB_PASSWORD` and run `up -d --wait` again. `setup` updates the login and the services restart with the new value.

## 5. Reports, AI and notifications

The worker investigates every new incident:
- **Without a model,** the report is deterministic and no data leaves the host.
- **With a model,** Sentinel sends it the frozen evidence bundle: redacted log excerpts, stack traces, timeline, release information and code excerpts from your repository. Citations are checked before a report is accepted.

Choose a provider in `sentinel-deploy/.env`, then run `sentinelai up` again:

| Provider | `SENTINELAI_LLM_PROVIDER` | Key variable | Adapter |
|---|---|---|---|
| Anthropic Claude | `anthropic` | `ANTHROPIC_API_KEY` | Official Anthropic SDK (schema-enforced JSON) |
| OpenAI | `openai` | `OPENAI_API_KEY` | OpenAI-compatible |
| Google Gemini | `gemini` | `GEMINI_API_KEY` | OpenAI-compatible endpoint |
| Groq | `groq` | `GROQ_API_KEY` | OpenAI-compatible |
| Ollama, LM Studio, vLLM | `ollama`, `lmstudio` | none (local) | OpenAI-compatible |

Before sending real data to a provider, review its data-handling terms. `SENTINELAI_LLM_MAX_PROMPT_CHARS` (default 24000) caps how much evidence is sent; lower it for free tiers with small token limits.

**Code.** If `sentinel.yaml` has `repository.url`, the worker keeps a read-only mirror of the repository, refreshed before each investigation. For a private https repository, set `SENTINELAI_GIT_TOKEN` to a read-only token. For SSH URLs, mount a deploy key into the worker yourself.

**Email.** Set the SMTP settings in `sentinel-deploy/.env`:

```sh
SENTINELAI_SMTP_HOST=smtp.gmail.com          # Microsoft 365: smtp.office365.com
SENTINELAI_SMTP_PORT=587                     # 465 with SENTINELAI_SMTP_SECURITY=ssl
SENTINELAI_SMTP_USERNAME=alerts@example.com
SENTINELAI_SMTP_PASSWORD=...                 # an app password, not your login password
SENTINELAI_SMTP_FROM=Sentinel AI <alerts@example.com>
SENTINELAI_SMTP_TO=oncall@example.com, lead@example.com
```

Each new incident sends a short notice. When the investigation finishes, a full report follows: summary, root cause, relevant code, hypotheses with evidence, reproduction and the suggested fix with its verification status. Every mail has HTML and plain-text parts.

**Sandbox.** For local Docker on a trusted host, use `sentinelai deploy init --sandbox` only on first setup. On an existing installation use `sentinelai deploy enable-sandbox` to preserve configuration and credentials. Read [sandbox.md](sandbox.md) for the required project setting, host privileges and remote Docker option.

**Notifications.** Set `SENTINELAI_WEBHOOK_URL`. Slack and Discord URLs get chat messages; any other HTTPS URL gets JSON signed with `SENTINELAI_WEBHOOK_SECRET`, if set. To check:

```sh
sentinelai notify-test
```

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `setup` exits with `password must be at least 16 characters` | Lengthen `SENTINELAI_TELEMETRY_DB_PASSWORD` |
| `ingest` unhealthy, `unknown tenant` in its logs | `SENTINELAI_TENANT` names a tenant that does not exist; the default tenant is `default` |
| Shippers get `401` | Wrong bearer token, or the reverse proxy strips the `Authorization` header |
| Release events get `401 stale or future timestamp` | CI clock skew above 5 minutes; sync time (NTP) |
| `set SENTINELAI_... in .env` when starting | A required value is empty in `sentinel-deploy/.env` (`sentinelai deploy init` fills them all) |
| `manifest unknown` / pull denied for the image | The release image is not published yet: build it once, `docker build -t ghcr.io/gowtham3172004/sentinelai:0.2.0 https://github.com/gowtham3172004/SentinelAI.git#main` |
| Reports say "no repository configured" | Add `repository.url` to `sentinel.yaml` |
| Reports say "model unavailable" | Wrong key or model name: check with `sentinelai providers probe <provider> -m <model>` |
