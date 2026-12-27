# Sentinel AI

[![ci](https://github.com/gowtham3172004/SentinelAI/actions/workflows/ci.yml/badge.svg)](https://github.com/gowtham3172004/SentinelAI/actions/workflows/ci.yml)
[![licence](https://img.shields.io/badge/licence-Apache--2.0-blue)](LICENSE)

**Sentinel AI watches your project's logs and code. When something breaks, it investigates, finds the relevant code, reports likely causes with evidence and can suggest a fix. Optionally, it verifies the fix in a sandbox first.**

Reports arrive by **email**, Slack, Discord or webhook, and in the CLI.

> **[0.2.0 release notes](docs/releases/0.2.0.md).** The [24-scenario benchmark](benchmarks/README.md) covers small test projects. Read the [limitations](#limitations) before using Sentinel with production logs.

| | Supported |
|---|---|
| Logs | JSON or plain text from any stack; files, NDJSON/HTTP, OTLP/HTTP |
| Stack traces understood | Python, Java/Kotlin, Node.js/TypeScript, Go |
| Code mapping | File, line, blame and release diffs for any git repository; function-level (symbol) matching for Python |
| Sandbox defaults | Python, Node.js; other stacks set their own image and test command |

```
logs ─┐                         ┌─► root cause + evidence ─┐
      ├─► detect ─► incident ─► investigate (LangGraph) ──┼─► reproduce in sandbox ─► fix ─► verified?
deploys┘                         └─► relevant code ─────────┘                                   │
                                                                      email / Slack / CLI ◄───┘
```

## Get started

You need Git, Python 3.12, [uv](https://docs.astral.sh/uv/) and Docker with Compose. Run these commands from a directory outside the project you want to monitor. The CLI and service image use the same checkout.

```sh
git clone --depth 1 --branch main https://github.com/gowtham3172004/SentinelAI.git
uv tool install --python 3.12 ./SentinelAI
docker build -t ghcr.io/gowtham3172004/sentinelai:0.2.0 ./SentinelAI
sentinelai version
```

To pin the published version, substitute `--branch v0.2.0` for `--branch main`. If the CLI is outside your PATH, run `uv tool update-shell` and reopen the terminal. [Existing deployment upgrade](docs/guides/deploying.md#upgrade-to-020).

For a new deployment, change to your application's directory and replace the example log path with your own.

```sh
sentinelai init                 # writes sentinel.yaml
sentinelai deploy init          # first setup only. Add --sandbox for local Docker access.
sentinelai up                   # starts PostgreSQL, API, detector and worker

sentinelai ship logs/app.log --follow    # send new lines (plain text or JSON)
```

For a different local port, set `SENTINELAI_INGEST_PORT=9123` in `sentinel-deploy/.env` before `up`. Both `up` and `ship` use that port. For a remote server, pass `ship --url https://sentinel.example.org` or set `SENTINELAI_URL`.

Add `--from-start` to include existing lines with `--follow`. When errors spike, open another terminal in the same project and use the incident ID from the list to read the report.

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

| AI provider | `SENTINELAI_LLM_PROVIDER` | Key | Example model | Tested with a live model |
|---|---|---|---|---|
| Google Gemini | `gemini` | `GEMINI_API_KEY` | `gemini-3.6-flash` | yes: live tests and benchmark |
| Groq (free tier) | `groq` | `GROQ_API_KEY` | `openai/gpt-oss-120b` | yes: live tests and benchmark |
| Anthropic Claude | `anthropic` | `ANTHROPIC_API_KEY` | `claude-sonnet-5-5` | adapter tested against a fake server only |
| OpenAI | `openai` | `OPENAI_API_KEY` | `gpt-5-mini` | adapter tested against a fake server only |
| Ollama (local, private) | `ollama` | none | `qwen2.5:3b` | adapter tested against a fake server only |

Without an AI model, reports use deterministic classification, a timeline and any available code evidence. Configured notifications can still send report data outside your machine.

## Production projects

The [deployment guide](docs/guides/deploying.md) covers TLS, backups and upgrades. For a production service:
- **Logs:** use your existing log pipeline (OpenTelemetry Collector, Vector, Fluent Bit) instead of `ship`. Copy-paste configs are in [connecting-your-project.md](docs/guides/connecting-your-project.md).
- **Deploys:** add one line to CI after each deploy, so Sentinel knows which release and commit is live:

  ```sh
  sentinelai send-deploy --version "$VERSION"   # SENTINELAI_URL and SENTINELAI_RELEASE_WEBHOOK_SECRET from CI secrets
  ```

## What an investigation does

It runs as a LangGraph graph ([ADR-025](docs/adr/0025-langgraph-orchestration.md)):
1. **Gather.** Collects signals, stack traces, the timeline, the deployed release and the commits since the previous one, and ranks the code locations behind the stack traces. A deterministic **prediction battery** tests what each kind of cause would predict (did the error start right after a deploy? did the failing code change?). This evidence bundle is frozen and hashed.
2. **Explain.** The AI proposes competing hypotheses, at least one of them not a code problem, each citing evidence (`E-3`). Sentinel rejects a report that:
   - cites evidence that doesn't exist;
   - names a cause that starts after the first error;
   - reaches a conclusion the prediction battery refutes.
3. **Reproduce** (sandbox). The AI writes a failing test; it must fail with the same exception in the same function, in a container with no network.
4. **Fix.** The AI proposes the smallest change as exact edits, within your scope limits, then **verifies** it in the sandbox: the failing test now passes, and so does your regression suite if configured.
5. **Report.** You get the root cause, evidence, relevant code, reproduction and fix (diff plus verification status) by email, chat and CLI.

Configuration and infrastructure failures (a bad config change, a database outage) get the operational fix, never a code patch. **Sentinel never changes your code or your systems**: every fix is a suggestion for you to review and apply.

New investigations record a transcript. Older reports created before transcript support remain readable. `sentinelai replay INC-1000` re-runs it exactly, with no model or Docker, and confirms the report is identical. An interrupted run (a rate limit, an outage) resumes without repeating its model calls.

## Benchmark

24 controlled failures in Python, JavaScript, TypeScript and Go:
- **Real failures:** each is triggered for real in the sandbox.
- **Real models:** each is investigated by a real model.
- **Hidden scoring:** each is scored against hidden ground truth, including a **hidden test applied to every suggested fix**.

Results, methodology and limits are in [benchmarks/README.md](benchmarks/README.md). The numbers are published as measured, partial runs included and labelled.

The [December 24, 2026 run](benchmarks/results/20261224T170546Z-groq-openai_gpt-oss-120b.md) used Groq `openai/gpt-oss-120b` and prediction battery v2 on all 24 scenarios.

| Measure | Result |
|---|---|
| Root cause | 21/24 correct |
| Code located in the top 3 | 20/22 |
| Failures reproduced | 19/19 attempted |
| Fixes verified by Sentinel | 17/22 |
| Fixes passing the hidden test | 19/22 |
| Citations resolving to evidence IDs | 366/366 |
| True cause refuted by the prediction battery | 0/24 (v1: 6/24) |

These are small, controlled projects, so treat the numbers as a sanity check, not a production accuracy claim.

## Limitations

- **Not yet production-proven.** Validation so far is tests, a demo service and the benchmark. There has been no long-running deployment.
- **Sandbox isolation has limits.**
  - Test runs have no network, no Linux capabilities, resource limits and a timeout.
  - **Dependency setup runs with network access** and executes your project's install scripts, as your CI does.
  - Giving the worker the host's Docker socket grants root-equivalent access on that host.
  - For code you don't trust, use a separate Docker host. The gVisor option exists but has **not** been tested yet. See [sandbox.md](docs/guides/sandbox.md).
- **Language coverage:** function-level matching is Python only. Other languages map at file and line level.
- **One service per incident:** cross-service correlation is not implemented.
- **Not built yet:** signed human approval with automatic pull requests; mid-run resume from a checkpoint (interrupted runs restart and replay their recorded calls instead).
- **No code location without a suspected deploy.** Latent bugs, and services that never report deploys (`sentinelai send-deploy`), get a classified, explained report but no code location, reproduction or fix. See the [benchmark known issue](benchmarks/README.md#known-issue-no-code-location-without-a-suspected-deploy).
- **The prediction battery tests only what it has data for.** Without request durations or config-change events, it can't rule out performance or configuration causes, and it reports those predictions as untested. Lean ingest has no traces or resource metrics yet, so few checks can contradict a code cause.
- **Model quality varies:** results depend on the model and the day. Free tiers hit rate limits and capacity errors often (see the partial benchmark runs).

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
