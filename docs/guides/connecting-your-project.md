# Connecting your project to Sentinel AI

This guide connects any service, from a small app to a large production system in any language, to Sentinel. You need three things:
- One `sentinel.yaml` describing your project (`sentinelai init` writes it).
- Plain-text or structured logs.
- Optional deploy and config events from CI for change correlation.

For a local deployment, `ship` uses `--url`, then `SENTINELAI_URL`, then the loopback address with `SENTINELAI_INGEST_PORT` from the shell or deployment file (default 8090). Use `--dir` to select a different deployment folder.

No changes to your code or to Sentinel are needed.

What you get:
- Incidents detected from your logs.
- Each one correlated with deploys and config changes and classified (release regression, code defect, configuration, infrastructure, external dependency, performance), with reasons.
- Ranked code locations when Sentinel can identify a suspect deployment and read its Git revision.
- A report and, if configured, a notification.

Sentinel leaves your application checkout unchanged. Optional sandbox execution runs project code on the configured Docker host.

## 1. Run Sentinel

Same steps for a laptop and a server (details: [deploying.md](deploying.md)):

```sh
sentinelai init              # in your project: writes sentinel.yaml
sentinelai deploy init       # writes sentinel-deploy/ (compose.yaml, .env with fresh secrets)
sentinelai up                # starts PostgreSQL, the ingest API, the detector and the worker
```

The bundle creates two unprivileged database logins. Ingest and detection use `sentinel_telemetry`. Investigations use `sentinel_worker`. Each service switches to its group role in every transaction.

The repository's root `docker-compose.yml` is for development only. Its services connect as the database administrator and switch roles per transaction. Use the generated deployment bundle with dedicated logins on a server.

## 2. Describe your project: `sentinel.yaml`

Run `sentinelai init` in your project's folder. It detects the language, your code folders and the git remote, and writes a commented `sentinel.yaml` to check and commit. A fuller example (Appendix C.1 of the design has the full schema):

```yaml
version: 1
service: checkout-api                # name used in your logs (service.name)
source_roots: [src/checkout/]        # your code; frames elsewhere are libraries
endpoints:                           # criticality tier per route: 0 = revenue-critical
  - {method: POST, path: /checkout, tier: 0}
  - {method: GET,  path: "/orders/{id}", tier: 1}
telemetry:
  app_root: /srv/app                 # path prefix in production stack traces
  environment: production
  info_sample_rate: 0.01             # share of healthy info logs stored raw (aggregates count all)
  fields:                            # only if your logs use unusual field names
    message: [log_line]
    exception_type: [err_class]
```

**Which frames are "yours".** Stack frames under `source_roots` are your code; frames in `site-packages`, `node_modules`, JDK, Spring and similar are libraries. That distinction is what separates a code bug from an infrastructure failure, so set `source_roots` accurately. If `app_root` is wrong, a source root still matches as a path segment (`/srv/app/src/checkout/x.py`).

## 3. Send logs (choose one)

Sentinel needs **JSON logs**, one object per line. It understands OpenTelemetry semantic conventions, ECS (`@timestamp`, `error.*`), pino/bunyan (`msg`, numeric `level`) and common variants. Request logs should include method, route template, status and duration. Error logs should include exception type, message and stack trace.

| Stack | Turn on JSON logs |
|---|---|
| Python | `python-json-logger`, `structlog`, or a JSON `logging.Formatter` |
| Java/Kotlin | `logstash-logback-encoder` (Logback) or the Log4j2 `JsonTemplateLayout` |
| Node.js | `pino` or `bunyan` (JSON by default) |
| Go | `log/slog` with `slog.NewJSONHandler`, or `zap` |
| .NET | Serilog with `CompactJsonFormatter` |

Stack traces are parsed for Python, Java/Kotlin, Node.js/TypeScript and Go. Logs from other stacks (for example .NET) are still ingested and detected, but their stack frames are not mapped to code.

### a) OpenTelemetry Collector (recommended for production)

```yaml
exporters:
  otlphttp/sentinel:
    logs_endpoint: http://sentinel-host:8090/v1/otlp/logs
    encoding: json
    headers:
      Authorization: "Bearer ${env:SENTINELAI_INGEST_TOKEN}"
service:
  pipelines:
    logs: {receivers: [otlp, filelog], processors: [batch], exporters: [otlphttp/sentinel]}
```

### b) Vector / Fluent Bit / Logstash (NDJSON over HTTP)

```toml
# Vector
[sinks.sentinel]
type = "http"
inputs = ["app_logs"]
uri = "http://sentinel-host:8090/v1/ingest/logs?source=vector"
encoding.codec = "json"
framing.method = "newline_delimited"
request.headers.Authorization = "Bearer ${SENTINELAI_INGEST_TOKEN}"
```

```ini
# Fluent Bit
[OUTPUT]
    Name   http
    Match  app.*
    Host   sentinel-host
    Port   8090
    URI    /v1/ingest/logs?source=fluentbit
    Format json_lines
    Header Authorization Bearer ${SENTINELAI_INGEST_TOKEN}
```

For HTTP log ingestion, use a unique `Idempotency-Key` for each logical batch and reuse it on retries. Deduplication is scoped to tenant and source. Without a key, Sentinel hashes the request body, so two intentional byte-identical batches count only once. The OTLP endpoint always uses a body hash.

The `retention_purge` function leaves `ingest_batches` records in place even after raw logs expire. Keys remain in use and the table grows with distinct batches. Account for this when planning database capacity.

### c) Ship a log file (simplest; any project, any format)

```sh
sentinelai ship logs/app.log --follow
```

This works with **plain-text logs** as well as JSON:
- Lines like `2026-12-14 10:00:05 ERROR request failed` become records with their level and time.
- Multi-line stack traces become one record carrying the exception type, message and the full trace. Supported: Python `Traceback`, Java/Kotlin (`at ...`, `Caused by:`), Node.js (`Error: ...` with `at ...`) and Go `panic:`.
- `--follow` keeps sending new lines and survives log rotation; `--from-start` also sends what is already in the file.
- The ingest token is read from `sentinel-deploy/.env`. To ship to a remote Sentinel, set `SENTINELAI_URL` and `SENTINELAI_INGEST_TOKEN`.
- The shipper reuses each batch's idempotency key on retries so the receiver can recognize repeat deliveries.

On a server with direct database access you can also tail with `sentinelai ingest file app.jsonl --follow --target-config sentinel.yaml`. Each batch saves its file position. Run **one active file reader per source** to prevent overlapping reads. The default source uses only the filename. For paths such as `billing/app.jsonl` and `orders/app.jsonl`, give each reader a distinct, stable name with `--source billing-log` and `--source orders-log`.

## 4. Send release and config events from CI/CD

These events let Sentinel tell "broke after a deploy" from "broke after a config change" from "nothing changed". Send one for every deploy, rollback and config change. The `git_sha` lets Sentinel point at the exact code that shipped.

**The simple way:** run one command in CI after each deploy. It reads the service from `sentinel.yaml`, the commit from `GITHUB_SHA`, `CI_COMMIT_SHA` or `git`, and signs the request:

```sh
export SENTINELAI_URL=https://sentinel.example.com          # CI secret or variable
export SENTINELAI_RELEASE_WEBHOOK_SECRET=...                 # CI secret
sentinelai send-deploy --version "$VERSION"
sentinelai send-deploy --version "$VERSION" --kind config_change --changed-key PAYMENT_TIMEOUT_S
```

In GitHub Actions, install the same CLI revision on the runner and check out your application with its `sentinel.yaml` before this step.

```yaml
- name: Tell Sentinel about the deploy
  run: sentinelai send-deploy --version "$GITHUB_REF_NAME"
  env:
    SENTINELAI_URL: ${{ vars.SENTINELAI_URL }}
    SENTINELAI_RELEASE_WEBHOOK_SECRET: ${{ secrets.SENTINELAI_RELEASE_WEBHOOK_SECRET }}
```

**Without the CLI** (any CI system with `curl` and `openssl`):

```sh
BODY='{"kind":"deploy","service":"checkout-api","environment":"production","version":"v2.4.1",
       "git_sha":"'"$GIT_SHA"'","previous_version":"v2.4.0",
       "occurred_at":"'"$(date -u +%FT%TZ)"'","idempotency_key":"'"$CI_PIPELINE_ID"'"}'
TS=$(date +%s)
SIG=$(printf '%s.%s' "$TS" "$BODY" | openssl dgst -sha256 -hmac "$SENTINELAI_RELEASE_WEBHOOK_SECRET" -hex | sed 's/^.* //')
curl -fsS https://sentinel.example.com/v1/events/releases   -H "X-Sentinel-Timestamp: $TS" -H "X-Sentinel-Signature: sha256=$SIG"   -H 'Content-Type: application/json' --data "$BODY"
```

- Send config **key names** only, never values.
- Signatures older than 5 minutes are rejected.
- Repeating an `idempotency_key` is a no-op.
- Alternatively, append the same JSON lines to a file and run `sentinelai ingest events FILE --follow`.

## 5. See incidents

```sh
sentinelai incidents list                 # open incidents with class prior and patch candidacy
sentinelai incidents show INC-1000        # reasons, suspected release, signals, fingerprints
sentinelai detect run --at 2026-11-04T18:00:00Z --once   # replay detection at an instant
```

| Classification | Meaning | Code fix appropriate? |
|---|---|---|
| `regression_from_release` | An app-code exception first seen after the latest deploy | Candidate |
| `code_defect` | An app-code exception with no recent change | Candidate |
| `configuration` | The latest change before onset was a config change, or a connection setting changed before connection failures | No: revert or fix the config |
| `infrastructure` | Connection-type failures raised inside drivers/libraries across routes | No: restore the dependency |
| `external_dependency` | Downstream timeouts or 502/504 without a local change | No |
| `performance` | Latency rose without errors | Depends |
| `unknown` | No rule matched | No: needs a human |

### Find the code behind an incident

Sentinel ranks the code locations most likely responsible, with no model involved. It needs:
- **Release events with `git_sha`** (section 4). Each deploy then pins an exact revision.
- **A read-only mirror of your repository.**

```sh
sentinelai code mirror https://github.com/acme/checkout.git --name checkout-api   # or a local path
sentinelai incidents localize INC-1000 --repo checkout-api
```

`localize` takes the real stack frames of the incident's errors and maps each one onto the deployed revision. For each frame it:
- Checks that the line still sits in the function the frame names; if not, it records a `revision_mismatch`.
- Blames the line.
- Checks whether the line's commit lies in the **suspect range**: the commits after the previous release, up to and including the deployed one.

Candidates are scored as follows; every score is shown, so you can see why a location ranks where it does:

| Signal | Score |
|---|---|
| Innermost frame in your code | +3 |
| File changed in the suspect range | +3 |
| Function changed in the suspect range | +2 |
| Share of the incident's errors passing through the frame | 0 to +2 |
| Error first seen within 30 minutes after the release | +2 |
| Frame only in library code | −3 |
| Frame does not match the deployed revision | −2 |

The mirror is read through git objects only. Sentinel never checks out a working tree or runs repository code, and it refuses a mirror whose git config sets filters, hooks or textconv commands.

To refresh the mirror, run the same `code mirror` command again; running it from CI after each deploy is a good habit. For private repositories, the clone uses your usual git credentials (SSH agent or credential helper). Reads afterwards never use credentials.

The `code` commands answer exact questions at a pinned revision:

| Command | Answers |
|---|---|
| `search PATTERN --rev R` | Where does this text occur? (Perl-style regex: `\w`, `\d`, `\b` work on every OS) |
| `symbol NAME --rev R` | Where is this defined? (Python) |
| `function QUALNAME --rev R` | Show this function. (Python) |
| `show PATH --rev R` | Show these lines. |
| `blame PATH --rev R --start N --end M` | Which commit wrote these lines? |
| `log --from A --to B` | What changed between two releases? |
| `diff A B` | Show the changes. |
| `archive --rev R --out FILE` | Give me the exact source tree, with its SHA-256. |

Every command accepts `--json`, and outputs are capped at 200 lines or 16 KB with a `truncated` flag. Search, blame, logs and diffs work for any language. Symbol lookup and function matching are Python-first; for other languages, frames are matched by file and line.

### Reports and notifications

Every new incident is investigated automatically by the `worker` service. The investigation:
1. Freezes an **evidence bundle**: incident summary, signals, stack traces, timeline, the suspected release, ranked code locations, code excerpts and the release's commits. The bundle is hashed, and stored so it cannot be changed.
2. Writes a **report**:
   - **Without a model:** deterministic. Classification with reasons, ranked code and a recommended next step; nothing leaves your deployment.
   - **With a model** (`SENTINELAI_LLM_PROVIDER`, `SENTINELAI_LLM_MODEL`): the model must give two or more competing hypotheses, at least one of them a non-code alternative, each citing bundle evidence (`E-3`).
     - Reports that cite evidence that doesn't exist, or that recommend a code patch for a non-code cause, get one correction. If they still fail, they are replaced by the deterministic report.
     - Rate limits and provider outages retry the job later instead of producing a weaker report.
3. Moves the incident to `awaiting_human` and sends a notification to `SENTINELAI_WEBHOOK_URL`: Slack (`hooks.slack.com`), Discord, or HMAC-signed JSON for anything else. `sentinelai notify-test` checks the setup.

```sh
sentinelai report INC-1000              # the latest report (Markdown in the terminal)
sentinelai report INC-1000 --json       # for tools
sentinelai investigate INC-1000         # investigate again now
```

## 6. Operating at scale

- **Storage.** Every record updates the 10 s aggregates, but raw rows are kept only for warnings, errors, 5xx responses and a deterministic sample. Run `SELECT retention_purge(now() - interval '7 days')` as `r_maint` daily. Monitor batch deduplication storage separately.
- **HTTP ingestion.** Multiple HTTP replicas can share a database behind a load balancer. File ingestion still requires a single reader per source.
- **Detection runs as one process per deployment.** It is replay-safe: a restarted detector reaches the same decisions, and re-running a tick changes nothing.
- **Defaults:**
  - 5xx ratio above max(5%, baseline + 4σ) with at least 20 requests in 30 s.
  - A new fingerprint with at least 10 occurrences in 2 min.
  - p95 latency above max(2 × baseline, baseline + 500 ms).
  - Every rule must hold on consecutive 10 s evaluations.
  - Baselines exclude windows owned by open incidents.
- **Tenancy:** each deployment starts with one `default` tenant. Row-level security fails closed. It guards against application bugs, not against a compromised Sentinel process (see `docs/design/04` §9).

## 7. Try it on the demo

```sh
uv run python demo/democtl.py init
docker compose --profile core --profile sentinel --profile sentinel-demo --profile demo up -d --build
uv run python demo/democtl.py traffic --count 300
uv run python demo/democtl.py inject S01        # or S22 (config), S33 (database outage)
uv run python demo/democtl.py traffic --count 600
uv run sentinelai incidents list                # with SENTINELAI_DATABASE_URL pointing at the stack
```

The `sentinel-demo` profile tails the demo's log and event files exactly as it would tail yours.
