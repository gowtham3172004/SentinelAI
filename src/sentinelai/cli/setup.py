"""Getting started in three commands: ``init``, ``deploy init`` and ``send-deploy``."""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess  # nosec B404 - fixed git argv, no shell
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import httpx
import typer
from rich.console import Console
from rich.markup import escape

from sentinelai import __version__
from sentinelai.adapters.redaction import register_secret
from sentinelai.config.target import load_target_config

console = Console(highlight=False, soft_wrap=True)
err_console = Console(stderr=True, highlight=False)
deploy_app = typer.Typer(help="Run Sentinel with Docker Compose.", no_args_is_help=True)

_SKIP_DIRS = {"tests", "test", "docs", "doc", "node_modules", "venv", "dist", "build",
              "scripts", "examples", "migrations", "vendor", "target", "bin", "obj"}  # fmt: skip
_LANGUAGES = (("pyproject.toml", "python"), ("requirements.txt", "python"),
              ("setup.py", "python"), ("package.json", "javascript"), ("go.mod", "go"),
              ("pom.xml", "java"), ("build.gradle", "java"), ("build.gradle.kts", "java"),
              ("Gemfile", "ruby"), ("composer.json", "php"), ("Cargo.toml", "rust"))  # fmt: skip
_CODE_SUFFIXES = {".py", ".js", ".ts", ".go", ".java", ".kt", ".rb", ".php", ".rs", ".cs"}


def _fail(message: str, code: int = 1) -> typer.Exit:
    err_console.print(f"[red]error:[/red] {escape(message)}")
    return typer.Exit(code)


def _git(cwd: Path, *args: str) -> str | None:
    git = shutil.which("git")
    if git is None:
        return None
    try:
        out = subprocess.run(  # noqa: S603  # nosec B603 - fixed argv, no shell
            [git, *args], cwd=cwd, capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else None


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-") or "my-service"


def detect_language(root: Path) -> str:
    return next((lang for marker, lang in _LANGUAGES if (root / marker).exists()), "unknown")


def guess_source_roots(root: Path, language: str) -> list[str]:
    """The project's own code: frames under these paths are "in-app", others are libraries."""
    if language == "java" and (root / "src/main").is_dir():
        return ["src/main/"]
    if (root / "src").is_dir():
        return ["src/"]
    found = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name.startswith(".") or child.name in _SKIP_DIRS:
            continue
        if any(p.suffix in _CODE_SUFFIXES for p in child.rglob("*") if p.is_file()):
            found.append(f"{child.name}/")
    return found[:5] or ["./"]


def render_target(service: str, language: str, roots: list[str], repo_url: str | None) -> str:
    repo = f"  url: {repo_url}\n" if repo_url else "  # url: https://github.com/you/your-repo.git\n"
    return f"""# Sentinel AI settings for this project (docs/guides/connecting-your-project.md).
version: 1
service: {service}            # the service name your logs use (service.name / "service")
language: {language}

# Your own code. Stack frames under these paths are "yours"; everything else is a library.
source_roots: [{", ".join(roots)}]

# Where the code lives, so Sentinel can point at the exact lines (read-only mirror).
repository:
  name: {service}
{repo}
telemetry:
  # Path prefix of your code inside production stack traces (for example /app or /srv/app).
  # app_root: /app
  environment: production

# Optional: how critical each route is (0 = revenue-critical ... 3 = low). Sets severity.
endpoints: []
#  - {{method: POST, path: /checkout, tier: 0}}
"""


def init_cmd(
    path: Annotated[Path, typer.Argument(help="Your project's directory.")] = Path(),
    service: Annotated[str | None, typer.Option(help="Service name (default: folder).")] = None,
    force: Annotated[bool, typer.Option(help="Overwrite an existing sentinel.yaml.")] = False,
) -> None:
    """Create sentinel.yaml for your project (detects language, code folders and git remote)."""
    root = path.resolve()
    if not root.is_dir():
        raise _fail(f"not a directory: {root}", 2)
    target = root / "sentinel.yaml"
    if target.exists() and not force:
        raise _fail(f"{target} already exists (use --force to overwrite)", 2)
    language = detect_language(root)
    roots = guess_source_roots(root, language)
    remote = _git(root, "remote", "get-url", "origin")
    if remote and "@" in remote.split("://")[-1].split("/")[0] and remote.startswith("http"):
        remote = None  # never copy credentials embedded in a URL into a file
    name = _slug(service or root.name)
    target.write_text(render_target(name, language, roots, remote), encoding="utf-8")
    console.print(f"[green]created[/green] {target}")
    console.print(f"  service: {name}   language: {language}   code: {', '.join(roots)}")
    console.print("\nNext steps (docs/guides/connecting-your-project.md):")
    console.print("  1. Check sentinel.yaml: is 'service' the name your logs use?")
    console.print(
        "  2. Send your JSON logs to Sentinel (OpenTelemetry, Vector, Fluent Bit or a file)."
    )
    console.print(
        "  3. Tell Sentinel about each deploy from CI:  sentinelai send-deploy --version v1.2.3"
    )


def _generate_env(target: Path, version: str) -> str:
    def token() -> str:
        return secrets.token_urlsafe(32)

    return f"""# Generated by `sentinelai deploy init`. Keep this file private; never commit it.
SENTINELAI_VERSION={version}
SENTINELAI_TARGET_CONFIG={target.resolve().as_posix()}

SENTINELAI_ADMIN_DB_PASSWORD={token()}
SENTINELAI_TELEMETRY_DB_PASSWORD={token()}
SENTINELAI_WORKER_DB_PASSWORD={token()}
SENTINELAI_INGEST_TOKEN={token()}
SENTINELAI_RELEASE_WEBHOOK_SECRET={token()}

# Where the ingest API listens on this host. Keep 127.0.0.1 behind a TLS reverse proxy.
SENTINELAI_INGEST_BIND=127.0.0.1
SENTINELAI_INGEST_PORT=8090

# Optional: notifications (Slack, Discord or any HTTPS endpoint).
SENTINELAI_WEBHOOK_URL=
# Optional: AI investigation reports. Leave empty for deterministic reports (no data leaves).
# Providers: anthropic, openai, gemini, groq, ollama ... (see `sentinelai providers list`)
SENTINELAI_LLM_PROVIDER=
SENTINELAI_LLM_MODEL=
ANTHROPIC_API_KEY=
OPENAI_API_KEY=
GEMINI_API_KEY=
GROQ_API_KEY=
# Optional: token to clone a private https repository (read-only is enough).
SENTINELAI_GIT_TOKEN=
"""


@deploy_app.command("init")
def deploy_init(
    target_config: Annotated[
        Path, typer.Option("--target-config", help="Your project's sentinel.yaml.")
    ],
    out: Annotated[Path, typer.Option(help="Where to write the env file.")] = Path("deploy/.env"),
    force: Annotated[bool, typer.Option(help="Overwrite an existing env file.")] = False,
) -> None:
    """Write deploy/.env with freshly generated secrets for the production bundle."""
    if not target_config.is_file():
        raise _fail(f"{target_config} not found (create it with `sentinelai init`)", 2)
    if out.exists() and not force:
        raise _fail(f"{out} already exists (use --force to replace it and rotate secrets)", 2)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(_generate_env(target_config, __version__), encoding="utf-8")
    with contextlib.suppress(OSError):  # not supported on some filesystems
        os.chmod(out, 0o600)
    compose = "docker compose -f deploy/compose.yaml --env-file deploy/.env"
    console.print(f"[green]created[/green] {out} with new secrets (keep it private)")
    console.print("\nStart Sentinel:")
    console.print(f"  {compose} up -d --wait")
    console.print("Then send logs and deploy events: docs/guides/connecting-your-project.md")


def send_deploy_cmd(
    version: Annotated[str, typer.Option(help="The version you deployed, e.g. v1.4.2.")],
    url: Annotated[str, typer.Option(envvar="SENTINELAI_URL",
                                     help="Sentinel's base URL, e.g. https://sentinel.example.com")],
    secret: Annotated[str, typer.Option(envvar="SENTINELAI_RELEASE_WEBHOOK_SECRET",
                                        help="The release webhook secret.", show_default=False)],
    service: Annotated[str | None, typer.Option(help="Default: from sentinel.yaml.")] = None,
    sha: Annotated[str | None, typer.Option(help="Git commit (default: current HEAD).")] = None,
    previous: Annotated[str | None, typer.Option(help="Previous version, if known.")] = None,
    environment: Annotated[str, typer.Option(help="Environment name.")] = "production",
    kind: Annotated[str, typer.Option(help="deploy | rollback | config_change.")] = "deploy",
    changed_key: Annotated[list[str] | None, typer.Option(
        "--changed-key", help="For config_change: a setting that changed (repeatable).")] = None,
    target_config: Annotated[Path, typer.Option(
        "--target-config", envvar="SENTINELAI_TARGET_CONFIG")] = Path("sentinel.yaml"),
) -> None:  # fmt: skip
    """Tell Sentinel about a deploy or config change (signed; run it from CI after deploying)."""
    register_secret(secret)
    if kind not in {"deploy", "rollback", "config_change"}:
        raise _fail("--kind must be deploy, rollback or config_change", 2)
    if service is None:
        service = load_target_config(target_config).service if target_config.is_file() else None
    if not service:
        raise _fail("pass --service (or run from a folder with sentinel.yaml)", 2)
    sha = sha or os.environ.get("GITHUB_SHA") or os.environ.get("CI_COMMIT_SHA") or \
        _git(Path.cwd(), "rev-parse", "HEAD")  # fmt: skip
    run_id = os.environ.get("GITHUB_RUN_ID") or os.environ.get("CI_PIPELINE_ID") or ""
    body = {"kind": kind, "service": service, "environment": environment, "version": version,
            "git_sha": sha, "previous_version": previous,
            "changed_keys": list(changed_key or []),
            "occurred_at": datetime.now(UTC).isoformat(),
            "idempotency_key": hashlib.sha256(
                f"{service}:{environment}:{kind}:{version}:{sha or ''}:{run_id}".encode()
            ).hexdigest()}  # fmt: skip
    data = json.dumps(body, separators=(",", ":")).encode()
    stamp = str(int(time.time()))
    signature = hmac.new(secret.encode(), stamp.encode() + b"." + data, hashlib.sha256)
    endpoint = url.rstrip("/") + "/v1/events/releases"
    try:
        response = httpx.post(endpoint, content=data, timeout=15, headers={
            "Content-Type": "application/json", "X-Sentinel-Timestamp": stamp,
            "X-Sentinel-Signature": f"sha256={signature.hexdigest()}"})  # fmt: skip
    except httpx.HTTPError as exc:
        raise _fail(f"could not reach {endpoint} ({type(exc).__name__})") from None
    if response.status_code >= 400:
        raise _fail(f"Sentinel answered HTTP {response.status_code}: {response.text[:200]}")
    console.print(f"recorded {kind} {version} of {service} ({(sha or 'no sha')[:12]})")
