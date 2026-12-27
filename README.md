# Sentinel AI

[![ci](https://github.com/gowtham3172004/SentinelAI/actions/workflows/ci.yml/badge.svg)](https://github.com/gowtham3172004/SentinelAI/actions/workflows/ci.yml)
[![release](https://img.shields.io/github/v/release/gowtham3172004/SentinelAI?include_prereleases)](https://github.com/gowtham3172004/SentinelAI/releases)
[![licence](https://img.shields.io/badge/licence-Apache--2.0-blue)](LICENSE)

**Sentinel AI watches your project's logs and code. When something breaks, it investigates, finds the relevant code, explains the root cause with evidence, and suggests a fix. Optionally, it verifies the fix in a sandbox first.**

It works for any project, from a side project on your laptop to a large production system, in Python, Node.js, Java, Go, .NET and more. Reports arrive by **email**, Slack, Discord or webhook.

```
logs ─┐                         ┌─► root cause + evidence ─┐
      ├─► detect ─► incident ─► investigate (LangGraph) ──┼─► reproduce in sandbox ─► fix ─► verified?
deploys┘                         └─► relevant code ─────────┘                                   │
                                                                      email / Slack / CLI ◄───┘
```

## Get started in 5 minutes

You need Docker, and Python 3.12 with [uv](https://docs.astral.sh/uv/).

```sh
uv tool install git+https://github.com/gowtham3172004/SentinelAI   # 1. install the CLI

cd your-project
sentinelai init                 # 2. writes sentinel.yaml (detects language, code folders, git remote)
sentinelai deploy init          # 3. writes sentinel-deploy/ with fresh secrets
sentinelai up                   # 4. starts Sentinel (PostgreSQL, API, detector, worker)

sentinelai ship logs/app.log --follow    # 5. send your logs (plain text or JSON)
```

> Before the first release is published, build the image once:
> `docker build -t ghcr.io/gowtham3172004/sentinelai:0.2.0 https://github.com/gowtham3172004/SentinelAI.git#main`

That's it. When errors spike, Sentinel opens an incident, investigates it, and sends you the report:

```sh
sentinelai incidents list
sentinelai report INC-1000
```

### Turn on the useful extras

Open `sentinel-deploy/.env`, fill in what you want, then run `sentinelai up` again:

| What you get | Set |
|---|---|
| **AI root cause and suggested fix** | `SENTINELAI_LLM_PROVIDER`, `SENTINELAI_LLM_MODEL` and the provider's key |
| **Email reports** with evidence and the fix | `SENTINELAI_SMTP_HOST`, `_PORT`, `_USERNAME`, `_PASSWORD`, `_FROM`, `_TO` |
| **Slack / Discord / webhook** messages | `SENTINELAI_WEBHOOK_URL` |
| **Fix verified in a sandbox** | Set `enabled: true` under `sandbox` in `sentinel.yaml`. For an existing deployment on a trusted local Docker host, run `sentinelai deploy enable-sandbox`, then `sentinelai up`. [Sandbox guide](docs/guides/sandbox.md) |

`sentinelai notify-test` checks your email and webhook settings.

| AI provider | `SENTINELAI_LLM_PROVIDER` | Key | Example model |
|---|---|---|---|
| Anthropic Claude | `anthropic` | `ANTHROPIC_API_KEY` | `claude-sonnet-5-5` |
| OpenAI | `openai` | `OPENAI_API_KEY` | `gpt-5-mini` |
| Google Gemini | `gemini` | `GEMINI_API_KEY` | `gemini-3.6-flash` |
| Groq (free tier) | `groq` | `GROQ_API_KEY` | `openai/gpt-oss-120b` |
| Ollama (local, private) | `ollama` | none | `qwen2.5:3b` |

Without an AI model, reports are deterministic: classification with reasons, timeline and the most likely code. No data leaves your machine.

## Production projects

The same five steps run Sentinel on a server; [deploying.md](docs/guides/deploying.md) covers TLS, backups and upgrades. For a production service:
- **Logs:** use your existing log pipeline (OpenTelemetry Collector, Vector, Fluent Bit) instead of `ship`. Copy-paste configs are in [connecting-your-project.md](docs/guides/connecting-your-project.md).
- **Deploys:** add one line to CI after each deploy, so Sentinel knows which release and commit is live:

  ```sh
  sentinelai send-deploy --version "$VERSION"   # SENTINELAI_URL and SENTINELAI_RELEASE_WEBHOOK_SECRET from CI secrets
  ```

## What an investigation does

It runs as a LangGraph graph ([ADR-025](docs/adr/0025-langgraph-orchestration.md)):
1. **Gather.** Collects signals, stack traces, the timeline, the deployed release and the commits since the previous one, and ranks the code locations behind the stack traces. This evidence bundle is frozen and hashed.
2. **Explain.** The AI proposes competing hypotheses, at least one of them not a code problem, each citing evidence (`E-3`). Sentinel rejects reports that cite evidence that doesn't exist, or whose cause starts after the first error.
3. **Reproduce** (sandbox). The AI writes a failing test; it must fail with the same exception in the same function, in a container with no network.
4. **Fix.** The AI proposes the smallest change as exact edits, within your scope limits, then **verifies** it in the sandbox: the failing test now passes, and so does your regression suite if configured.
5. **Report.** You get the root cause, evidence, relevant code, reproduction and fix (diff plus verification status) by email, chat and CLI.

Configuration and infrastructure failures (a bad config change, a database outage) get the operational fix, never a code patch. **Sentinel never changes your code or your systems**: every fix is a suggestion for you to review and apply.

## Try it on the demo

The repository includes a small shop service with three realistic failures: a code regression, a configuration mistake and a database outage. See [demo/README.md](demo/README.md).

## Documentation

- [Connecting your project](docs/guides/connecting-your-project.md): logs for every stack, deploy events, code, reports.
- [Deploying](docs/guides/deploying.md): production setup, TLS, email, backups, upgrades.
- [Sandbox](docs/guides/sandbox.md): reproduction and fix verification.
- [Design and decisions](docs/README.md): architecture, threat model, ADRs, roadmap.
- [CHANGELOG](CHANGELOG.md), [CONTRIBUTING](CONTRIBUTING.md), [SECURITY](SECURITY.md).

## Development

```sh
uv sync
uv run pytest                                   # tests (database and sandbox tests need Docker)
uv run ruff check . && uv run mypy && uv run lint-imports
```

## Licence

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
