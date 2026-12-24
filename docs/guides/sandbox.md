# Sandbox: reproduce the failure, verify the fix

With a sandbox, Sentinel goes one step further than explaining a code defect:
1. The AI writes a **small test that fails the way production failed**: the same exception, in the same function.
2. Sentinel runs it against the **deployed revision** of your code in an isolated container. If it fails as expected, the failure is **reproduced**.
3. The AI proposes the **smallest fix**, as exact edits limited by your scope policy (at most 3 files and 60 changed lines by default; `sensitive_modules` are never touched).
4. Sentinel runs the test again with the fix applied, plus your regression suite if you configure one. If it now passes, the fix is **verified**.

The report and the email then show the test, the sandbox output, the diff and the verification result. **Sentinel never changes your repository**; you review and apply the fix yourself.

Without a sandbox, Sentinel still suggests a fix when the evidence shows a code defect, but labels it **unverified**.

## Requirements

- An AI model (`SENTINELAI_LLM_PROVIDER` and `SENTINELAI_LLM_MODEL`).
- `repository.url` in `sentinel.yaml`.
- A Docker daemon the worker may use.

## Turn it on

In `sentinel.yaml`:

```yaml
sandbox:
  enabled: true
tests_root: tests/
```

Python and Node.js work with the defaults. For anything else, say how to install and how to run one test (`{test}` is replaced by the test file):

```yaml
sandbox:
  enabled: true
  image: maven:3.9-eclipse-temurin-21
  setup: mvn -q -DskipTests dependency:go-offline
  test_command: mvn -q -Dtest={test} test
  regression_command: mvn -q test          # optional: your whole suite, run after a fix
  timeout_s: 600
```

| Language | Default image | Default setup | Default test command |
|---|---|---|---|
| Python | `python:3.12-slim` | `pip install` from `requirements.txt` and/or the project, plus `pytest` | `python -m pytest -x -q {test}` |
| Node.js | `node:22-slim` | `npm ci` | `npx --no-install jest {test}` |

Then give the worker a Docker daemon. Pick one option.

**Option A, this machine.** The Docker socket grants the worker root-equivalent control of this host. Use this option only on a trusted, dedicated machine.

For a **new deployment**, run `sentinelai deploy init --sandbox` once, configure the provider in `sentinel-deploy/.env`, then run `sentinelai up`.

For an **existing deployment**, keep your current credentials and Compose settings. After enabling the sandbox in `sentinel.yaml`, run these commands from the project folder.

```sh
sentinelai deploy enable-sandbox
sentinelai up
```

Use the same `--dir PATH` on both commands for a custom deployment folder. The first command creates only `compose.sandbox.yaml`. It leaves the base Compose file, `.env` and any existing override unchanged. Review a pre-existing override before starting. An explicit `DOCKER_GID` takes precedence over the detected socket group.

Do not reinitialize an existing deployment to enable Docker. The `--force` option replaces configuration and rotates credentials, which can disconnect an existing database.

**Option B, a separate Docker host** (recommended for production). Run a small VM that only runs sandboxes, and point the worker at it in `sentinel-deploy/.env`:

```sh
SENTINELAI_SANDBOX_DOCKER_HOST=ssh://sandbox@sandbox-vm.internal   # or tcp://...:2376 with TLS
```

With SSH, also mount the worker's SSH key and `known_hosts`. Optionally, add gVisor for a stronger kernel boundary: install `runsc` on the sandbox host and set `SENTINELAI_SANDBOX_RUNTIME=runsc`.

## How it is isolated

| Phase | Network | Capabilities | Limits |
|---|---|---|---|
| **Setup** (once per revision, cached as an image) | yes, to download dependencies | none (`--cap-drop ALL`), no privilege escalation | 2 GB RAM, 2 CPUs, 512 processes, 15 min |
| **Test run** (every test) | **none** | none, no privilege escalation | same, plus your `timeout_s` (the container is killed when it runs out) |

Other guarantees:
- **Fresh container.** Every run starts from the prepared image, so nothing from one run leaks into the next.
- **No host paths.** Code goes in as a tar stream from Sentinel's read-only git mirror; no host directory is mounted.
- **No secrets.** None of your secrets enter the sandbox.

**Know the trade-off.** Giving a container access to the Docker daemon (option A) is equivalent to root on that host. Use option A on your own machine or a dedicated server, and option B where Sentinel shares a host with other systems.

## What has been tested

Tests in `tests/sandbox` run against a real Docker daemon. Each run starts clean, and setup is cached per revision. They check:

| Check | How it is tested | Result |
|---|---|---|
| A failing reproduction fails, and the fixed code passes | A real `python:3.12-slim` container | pass |
| **No network** during test runs | Opening a TCP connection to 1.1.1.1 fails | pass |
| **No Linux capabilities** | `CapEff` in `/proc/self/status` is all zeros | pass |
| A runaway test is **killed at the timeout** | `sleep 60` with a 5 s limit | pass |
| **Separate Docker host** (option B) | The same suite against a different daemon over TCP; the images exist only there | pass |
| **gVisor** (`runsc`) | The same suite with `--runtime runsc`; the kernel inside reports gVisor | **not tested yet** (no `runsc` on the test host). The test exists and is skipped unless `SENTINELAI_SANDBOX_RUNTIME=runsc` |

Setup installs dependencies with network access and executes project install scripts. Only enable the sandbox for repositories you trust as much as your CI. A dedicated disposable VM limits exposure. Neither Docker nor gVisor guarantees safety for arbitrary untrusted code.

Standard CI exercises Docker and excludes the gVisor kernel assertion. To validate gVisor on a configured host, run `SENTINELAI_SANDBOX_RUNTIME=runsc uv run pytest tests/sandbox -rs` and check that all five tests pass without skips.

## Troubleshooting

| Report says | Meaning and fix |
|---|---|
| `sandbox setup failed` | The setup command failed. Check `sandbox.setup`, for example a private package index that needs credentials. |
| `reproduction: not_reproduced` | The test did not fail the same way. Usually the failure depends on data or another service; the fix is still suggested, unverified. |
| `docker is not installed` | Check worker Docker access. On an existing deployment use `sentinelai deploy enable-sandbox` for trusted local Docker or configure a separate host as above. |
| `no defaults for language` | Set `sandbox.image`, `sandbox.setup` and `sandbox.test_command`. |
