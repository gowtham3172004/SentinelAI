# Contributing

Thank you for helping. Sentinel AI is a reliability tool, so correctness, evidence and security come before features.

## Set up

Requirements: Python 3.12, [uv](https://docs.astral.sh/uv/) and, for database tests, Docker.

```sh
uv sync --locked
cp .env.example .env                                   # set SENTINELAI_DEV_DB_PASSWORD
docker compose --profile core up -d --wait             # PostgreSQL 16 + pgvector
uv run pytest                                          # unit, integration, database, demo
```

## Before you open a pull request

```sh
uv run ruff format . && uv run ruff check .
uv run mypy                       # strict
uv run lint-imports               # layering: cli > apps > config > adapters > services > domain
uv run pytest -m "not live and not gvisor" --cov --cov-fail-under=85  # CI coverage selection
```

- **One reviewable change per PR.** Fill in the template, including the acceptance-test IDs (`docs/design/11-definition-of-done.md`) your change covers.
- **Tests come with the change.** Bug fixes include a regression test that fails without the fix.
- **Never commit secrets, real keys or real tenant data,** not even in fixtures. Build secret-shaped fixtures at runtime (see `tests/unit/domain/test_redaction.py`).
- **Requirements are never weakened silently.** If a change alters behaviour that the design specifies, update the design docs, and add an ADR when it changes a decision.
- **Real model providers are opt-in.** Tests marked `live` run only with `SENTINELAI_LIVE_TESTS=1 uv run pytest -m live` and your own keys. CI never calls a provider. A passing live test shows reachability, not model quality.

## Adding a model provider

- **OpenAI-compatible endpoints** need only configuration: a preset in `src/sentinelai/config/providers.py`, or a user `providers.yaml`.
- **Other protocols** need an adapter in `src/sentinelai/adapters/llm/` that implements the `LLMProvider` port (`services/ports.py`). It must:
  - Map errors to `sentinelai.domain.llm` types.
  - Leave retries to the gateway.
  - Register the key with `adapters/redaction.register_secret`.
- Add it to the credential-exposure test (`tests/integration/test_credential_exposure.py`).

## Releases

Maintainers bump `version` in `pyproject.toml` and `src/sentinelai/__init__.py`, update `CHANGELOG.md` and `docs/releases/X.Y.Z.md`, verify the [release checklist](docs/release-checklist.md), merge to `main`, then push a tag `vX.Y.Z`. The release workflow verifies the tag, runs the tests, publishes the multi-arch image to GHCR and creates the GitHub Release.

GitHub creates a new container package as private. After the first release, open the package settings (Packages → sentinelai → Package settings) and set its visibility to public, so `docker pull` works without logging in.

## Licence

By contributing you agree that your contributions are licensed under Apache-2.0.
