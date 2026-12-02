# Sentinel AI

[![ci](https://github.com/gowtham3172004/SentinelAI/actions/workflows/ci.yml/badge.svg)](https://github.com/gowtham3172004/SentinelAI/actions/workflows/ci.yml)
[![release](https://img.shields.io/github/v/release/gowtham3172004/SentinelAI?include_prereleases)](https://github.com/gowtham3172004/SentinelAI/releases)
[![licence](https://img.shields.io/badge/licence-Apache--2.0-blue)](LICENSE)

**Sentinel AI watches your production service, notices when something breaks, and tells you why, with evidence.**

It reads your logs and deploy events. When errors spike, it opens an incident, works out whether the cause is a bad release, a config change or an infrastructure failure, points at the exact lines of code, and sends you a short report in Slack, Discord or any webhook. When the evidence doesn't justify a code change, it says so.

Works with any language and any stack: Python, Node.js, Java, Go, .NET and others, from a small app to a large production system.

```
your app ──logs──►  Sentinel  ──►  incident  ──►  investigation  ──►  report + notification
your CI ──deploys─►  (detects)     (classifies)    (evidence, code,     (Slack / Discord /
                                                    optional AI)          webhook, CLI)
```

## Get started in 4 steps

**1. Install the CLI** (needs Python 3.12 and [uv](https://docs.astral.sh/uv/)):

```sh
uv tool install git+https://github.com/gowtham3172004/SentinelAI
```

**2. Describe your project.** Run this inside your project's folder. It writes `sentinel.yaml`, detecting your language, code folders and git remote:

```sh
sentinelai init
```

**3. Start Sentinel** on any machine with Docker:

```sh
git clone https://github.com/gowtham3172004/SentinelAI.git && cd SentinelAI
sentinelai deploy init --target-config /path/to/your-project/sentinel.yaml   # writes deploy/.env with secrets
docker compose -f deploy/compose.yaml --env-file deploy/.env up -d --wait
```

**4. Connect your service.**
- **Logs:** point your log shipper at `http://<sentinel-host>:8090` (OpenTelemetry, Vector or Fluent Bit), or tail a file. Copy-paste configs are in the [connecting guide](docs/guides/connecting-your-project.md).
- **Deploys:** add one line to your CI after each deploy:

  ```sh
  sentinelai send-deploy --version "$VERSION"     # with SENTINELAI_URL and SENTINELAI_RELEASE_WEBHOOK_SECRET set
  ```

That's it. When errors spike, you get a notification, and the report is one command away:

```sh
docker compose -f deploy/compose.yaml --env-file deploy/.env exec worker sentinelai incidents list
docker compose -f deploy/compose.yaml --env-file deploy/.env exec worker sentinelai report INC-1000
```

## Notifications and AI reports (optional)

Set these in `deploy/.env`, then run `up -d` again:

| Setting | Effect |
|---|---|
| `SENTINELAI_WEBHOOK_URL` | Incident and report messages to Slack, Discord or any HTTPS endpoint (format detected from the URL) |
| `SENTINELAI_LLM_PROVIDER`, `SENTINELAI_LLM_MODEL` + the provider's key | Reports written by a model, checked against the evidence |

Without a model, reports are **deterministic**: classification with reasons, timeline and ranked code locations, and **no data leaves your deployment**. With a model, Sentinel sends it a frozen, hashed bundle of evidence. The model must propose competing explanations and cite evidence for each one. Reports that cite evidence that doesn't exist are rejected and replaced by the deterministic report.

| Provider | `SENTINELAI_LLM_PROVIDER` | Key variable | Example model |
|---|---|---|---|
| Anthropic Claude | `anthropic` | `ANTHROPIC_API_KEY` | `claude-sonnet-5-5` |
| OpenAI | `openai` | `OPENAI_API_KEY` | `gpt-5-mini` |
| Google Gemini | `gemini` | `GEMINI_API_KEY` | `gemini-3.6-flash` |
| Groq (free tier) | `groq` | `GROQ_API_KEY` | `openai/gpt-oss-120b` |
| Ollama (local) | `ollama` | none | `qwen2.5:3b` |

OpenRouter, Cerebras, Mistral, LM Studio and any OpenAI-compatible endpoint also work (`sentinelai providers list`).

## Try it on the demo

The repository includes a small shop service with three realistic failures: a code regression, a configuration mistake and a database outage. [demo/README.md](demo/README.md) walks through watching Sentinel detect each one, find the faulty function and explain the cause.

## What Sentinel does, and doesn't do yet

| Works today | Planned |
|---|---|
| Log ingestion from any stack (files, NDJSON/HTTP, OTLP), with secrets and personal data redacted | Reproducing the failure in a sandbox |
| Incident detection (error rate, exception spikes, latency) with deploy and config correlation | Verified fix proposals with tests |
| Code vs configuration vs infrastructure classification, with reasons | Signed human approval, then a pull request |
| Ranked code locations from real stack traces, blame and the commits in the release | Prediction battery for rival hypotheses |
| Investigation reports (deterministic, or AI with citation checks), frozen evidence bundles | |
| Notifications (Slack, Discord, webhook), worker, backups, one-command deployment | |

Sentinel never changes your code or your systems. Fixes stay with you.

## Documentation

- [Connecting your project](docs/guides/connecting-your-project.md): logs for every stack, deploy events, code, reports.
- [Deploying](docs/guides/deploying.md): production setup, TLS, backups, upgrades.
- [Design and decisions](docs/README.md): architecture, threat model, ADRs, roadmap.
- [CHANGELOG](CHANGELOG.md), [CONTRIBUTING](CONTRIBUTING.md), [SECURITY](SECURITY.md).

## Development

```sh
uv sync
uv run pytest                                   # tests (database tests need Docker, see CONTRIBUTING)
uv run ruff check . && uv run mypy && uv run lint-imports
uv run sentinelai doctor                        # what's ready on this machine
```

## Licence

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
