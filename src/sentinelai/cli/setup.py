"""Getting started in three commands: ``init``, ``deploy init`` and ``send-deploy``."""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import subprocess  # nosec B404 - fixed git argv, no shell
import sys
import threading
import time
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Annotated

import httpx
import typer
from rich.console import Console
from rich.markup import escape

from sentinelai import __version__
from sentinelai.adapters.redaction import register_secret
from sentinelai.apps.shipper import ShipError, Shipper, token_from_env_file
from sentinelai.config.target import load_target_config

console = Console(highlight=False, soft_wrap=True)
err_console = Console(stderr=True, highlight=False, soft_wrap=True)
deploy_app = typer.Typer(help="Run Sentinel with Docker Compose.", no_args_is_help=True)
DEPLOY_DIR = "sentinel-deploy"

_SKIP_DIRS = {
    "tests",
    "test",
    "docs",
    "doc",
    "node_modules",
    "venv",
    "dist",
    "build",
    "scripts",
    "examples",
    "migrations",
    "vendor",
    "target",
    "bin",
    "obj",
}
_LANGUAGES = (
    ("pyproject.toml", "python"),
    ("requirements.txt", "python"),
    ("setup.py", "python"),
    ("package.json", "javascript"),
    ("go.mod", "go"),
    ("pom.xml", "java"),
    ("build.gradle", "java"),
    ("build.gradle.kts", "java"),
    ("Gemfile", "ruby"),
    ("composer.json", "php"),
    ("Cargo.toml", "rust"),
)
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


def _generate_env(target: Path, version: str, *, docker_gid: int | None = None) -> str:
    def token() -> str:
        return secrets.token_urlsafe(32)

    sandbox = f"DOCKER_GID={docker_gid}\n" if docker_gid is not None else ""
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

# --- Optional: AI investigation (root cause, reproduction test, suggested fix) ---
# Leave empty for deterministic reports (no data leaves this machine).
# Providers: anthropic, openai, gemini, groq, ollama ... (`sentinelai providers list`)
SENTINELAI_LLM_PROVIDER=
SENTINELAI_LLM_MODEL=
ANTHROPIC_API_KEY=
OPENAI_API_KEY=
GEMINI_API_KEY=
GROQ_API_KEY=

# --- Optional: email reports (SMTP) ---
# Gmail: smtp.gmail.com, port 587, an app password. Microsoft 365: smtp.office365.com, 587.
SENTINELAI_SMTP_HOST=
SENTINELAI_SMTP_PORT=587
SENTINELAI_SMTP_SECURITY=starttls
SENTINELAI_SMTP_USERNAME=
SENTINELAI_SMTP_PASSWORD=
SENTINELAI_SMTP_FROM=
SENTINELAI_SMTP_TO=

# --- Optional: chat notifications (Slack, Discord or any HTTPS endpoint) ---
SENTINELAI_WEBHOOK_URL=

# --- Optional: private repository (read-only token) ---
SENTINELAI_GIT_TOKEN=

# --- Optional: sandbox on a separate Docker host (recommended for production) ---
# SENTINELAI_SANDBOX_DOCKER_HOST=ssh://user@sandbox-vm
{sandbox}"""


def _docker_gid() -> int:
    """Group of the Docker socket (Linux); 0 where it cannot be read (Docker Desktop)."""
    try:
        return Path("/var/run/docker.sock").stat().st_gid
    except OSError:
        return 0


@deploy_app.command("init")
def deploy_init(
    target_config: Annotated[
        Path, typer.Option("--target-config", help="Your project's sentinel.yaml.")
    ] = Path("sentinel.yaml"),
    directory: Annotated[
        Path, typer.Option("--dir", help="Where to write the deployment files.")
    ] = Path(DEPLOY_DIR),
    sandbox: Annotated[
        bool, typer.Option(help="Let the worker run sandboxes on this host's Docker.")
    ] = False,
    force: Annotated[bool, typer.Option(help="Replace existing files (rotates secrets).")] = False,
) -> None:
    """Initialize a new deployment. Use deploy enable-sandbox for an existing one."""
    if not target_config.is_file():
        raise _fail(f"{target_config} not found (create it with `sentinelai init`)", 2)
    env_file = directory / ".env"
    if env_file.exists() and not force:
        raise _fail(
            f"{env_file} already exists. To add local Docker access, use "
            "`sentinelai deploy enable-sandbox`. Reinitializing with --force rotates secrets.",
            2,
        )
    directory.mkdir(parents=True, exist_ok=True)
    assets = resources.files("sentinelai.assets")
    compose = assets.joinpath("compose.yaml").read_text(encoding="utf-8")
    (directory / "compose.yaml").write_text(compose, encoding="utf-8")
    override = directory / "compose.sandbox.yaml"
    if sandbox:
        text = assets.joinpath("compose.sandbox.yaml").read_text(encoding="utf-8")
        override.write_text(text, encoding="utf-8")
    elif override.exists():
        override.unlink()
    gid = _docker_gid() if sandbox else None
    env_file.write_text(_generate_env(target_config, __version__, docker_gid=gid), encoding="utf-8")
    with contextlib.suppress(OSError):  # not supported on some filesystems
        os.chmod(env_file, 0o600)
    (directory / ".gitignore").write_text(".env\nbackups/\n", encoding="utf-8")
    console.print(f"[green]created[/green] {directory}/ (compose.yaml, .env with new secrets)")
    if sandbox:
        console.print(
            "[yellow]sandbox:[/yellow] the worker can use this host's Docker "
            "(root-equivalent). Prefer a dedicated machine; docs/guides/sandbox.md"
        )
    where = "" if directory == Path(DEPLOY_DIR) else f" --dir {directory}"
    console.print("\nNext:")
    console.print(f"  sentinelai up{where}        # start Sentinel")
    console.print(
        f"  edit {env_file} to add an AI model, email (SMTP) or a webhook, then "
        f"run `sentinelai up{where}` again"
    )


def _compose(directory: Path) -> list[str]:
    env_file = directory / ".env"
    if not env_file.is_file():
        raise _fail(f"{env_file} not found (run `sentinelai deploy init` first)", 2)
    docker = shlex.split(os.environ.get("SENTINELAI_DOCKER", "docker"))
    files = ["-f", str(directory / "compose.yaml")]
    if (directory / "compose.sandbox.yaml").is_file():
        files += ["-f", str(directory / "compose.sandbox.yaml")]
    return [*docker, "compose", *files, "--env-file", str(env_file)]


def _run_compose(directory: Path, *args: str) -> int:
    command = [*_compose(directory), *args]
    try:
        return subprocess.run(command, check=False).returncode  # noqa: S603  # nosec B603
    except FileNotFoundError:
        raise _fail("docker is not installed (https://docs.docker.com/get-docker/)") from None


DirOption = Annotated[Path, typer.Option("--dir", help="The deployment folder.")]


@deploy_app.command("enable-sandbox")
def enable_sandbox(directory: DirOption = Path(DEPLOY_DIR)) -> None:
    """Grant an existing worker root-equivalent local Docker access without replacing .env."""
    if not all((directory / name).is_file() for name in (".env", "compose.yaml")):
        raise _fail(f"Expected .env and compose.yaml in {directory}. Check --dir.", 2)
    override = directory / "compose.sandbox.yaml"
    template = resources.files("sentinelai.assets").joinpath(override.name).read_text("utf-8")
    # Keep explicit Compose overrides, even when .env has no DOCKER_GID entry.
    text = template.replace("${DOCKER_GID:-0}", f"${{DOCKER_GID:-{_docker_gid()}}}")
    try:
        with override.open("x", encoding="utf-8") as stream:
            stream.write(text)
    except FileExistsError:
        console.print(f"{override} already exists. Kept it unchanged. Review it before startup.")
        return
    where = "" if directory == Path(DEPLOY_DIR) else f" --dir {directory}"
    console.print(
        f"Created {override}. Local Docker access is root-equivalent. "
        f"Set sandbox.enabled in sentinel.yaml and run `sentinelai up{where}`."
    )


def run_in_deployment() -> None:
    """No database here, but a deployment folder: run this same command inside the worker.

    Lets `sentinelai report INC-1000` work from the project folder although the production
    database is not published to the host. Returns normally when there is nothing to delegate to.
    """
    directory = Path(os.environ.get("SENTINELAI_DEPLOY_DIR", DEPLOY_DIR))
    if os.environ.get("SENTINELAI_DATABASE_URL") or not (directory / ".env").is_file():
        return
    raise typer.Exit(_run_compose(directory, "exec", "-T", "worker", "sentinelai", *sys.argv[1:]))


def _local_url(directory: Path) -> str:
    port = os.environ.get("SENTINELAI_INGEST_PORT")
    env = directory / ".env"
    if port is None and env.is_file():
        for line in env.read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            if key.strip() == "SENTINELAI_INGEST_PORT":
                port = value.split("#", 1)[0].strip().strip("\"'")
    port = port or "8090"
    if not (port.isascii() and port.isdigit() and len(port) <= 5 and 1 <= int(port) <= 65535):
        raise _fail("SENTINELAI_INGEST_PORT must be a port from 1 to 65535", 2)
    return f"http://127.0.0.1:{int(port)}"


def up_cmd(directory: DirOption = Path(DEPLOY_DIR)) -> None:
    """Start (or update) Sentinel from the deployment folder."""
    code = _run_compose(directory, "up", "-d", "--wait")
    if code != 0:
        raise _fail("docker compose up failed (see above)", code)
    console.print(f"\n[green]Sentinel is running[/green] on {_local_url(directory)}")
    console.print("Send your logs:   sentinelai ship path/to/app.log --follow")
    console.print("Reports:          sentinelai incidents   then   sentinelai report INC-1000")


def down_cmd(directory: DirOption = Path(DEPLOY_DIR)) -> None:
    """Stop Sentinel (data is kept; `sentinelai up` starts it again)."""
    raise typer.Exit(_run_compose(directory, "down"))


def status_cmd(directory: DirOption = Path(DEPLOY_DIR)) -> None:
    """Show Sentinel's services and their health."""
    raise typer.Exit(_run_compose(directory, "ps"))


def backup_cmd(directory: DirOption = Path(DEPLOY_DIR)) -> None:
    """Write a database backup to <deployment folder>/backups."""
    raise typer.Exit(_run_compose(directory, "--profile", "backup", "run", "--rm", "backup"))


def ship_cmd(
    files: Annotated[list[Path], typer.Argument(help="Log files (plain text or JSON).")],
    follow: Annotated[bool, typer.Option("--follow", "-f", help="Keep sending new lines.")] = False,
    from_start: Annotated[
        bool, typer.Option(help="With --follow, also send the lines already in the file.")
    ] = False,
    service: Annotated[str | None, typer.Option(help="Default: from sentinel.yaml.")] = None,
    url: Annotated[
        str | None, typer.Option(envvar="SENTINELAI_URL", help="Default: local deployment URL.")
    ] = None,
    token: Annotated[
        str | None,
        typer.Option(envvar="SENTINELAI_INGEST_TOKEN", help="Ingest token.", show_default=False),
    ] = None,
    directory: DirOption = Path(DEPLOY_DIR),
    target_config: Annotated[
        Path, typer.Option("--target-config", envvar="SENTINELAI_TARGET_CONFIG")
    ] = Path("sentinel.yaml"),
) -> None:
    """Send log files to Sentinel; plain-text lines and stack traces are understood."""
    token = token or token_from_env_file(directory / ".env")
    if not token:
        raise _fail("set SENTINELAI_INGEST_TOKEN (it is in sentinel-deploy/.env)", 2)
    register_secret(token)
    if service is None and target_config.is_file():
        service = load_target_config(target_config).service
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())

    def sent(source: str, count: int) -> None:
        console.print(f"sent {count} record(s) from {source}")

    url = url or _local_url(directory)
    shipper = Shipper(url, token, service=service, on_sent=sent)
    if follow:
        console.print(f"following {', '.join(map(str, files))} -> {url} (Ctrl+C to stop)")
    try:
        total = shipper.ship(list(files), stop, follow=follow, from_start=from_start)
    except ShipError as exc:
        raise _fail(str(exc)) from None
    console.print(f"done: {total} record(s) sent")


def send_deploy_cmd(
    version: Annotated[str, typer.Option(help="The version you deployed, e.g. v1.4.2.")],
    url: Annotated[
        str,
        typer.Option(
            envvar="SENTINELAI_URL", help="Sentinel's base URL, e.g. https://sentinel.example.com"
        ),
    ],
    secret: Annotated[
        str,
        typer.Option(
            envvar="SENTINELAI_RELEASE_WEBHOOK_SECRET",
            help="The release webhook secret.",
            show_default=False,
        ),
    ],
    service: Annotated[str | None, typer.Option(help="Default: from sentinel.yaml.")] = None,
    sha: Annotated[str | None, typer.Option(help="Git commit (default: current HEAD).")] = None,
    previous: Annotated[str | None, typer.Option(help="Previous version, if known.")] = None,
    environment: Annotated[str, typer.Option(help="Environment name.")] = "production",
    kind: Annotated[str, typer.Option(help="deploy | rollback | config_change.")] = "deploy",
    changed_key: Annotated[
        list[str] | None,
        typer.Option(
            "--changed-key", help="For config_change: a setting that changed (repeatable)."
        ),
    ] = None,
    target_config: Annotated[
        Path, typer.Option("--target-config", envvar="SENTINELAI_TARGET_CONFIG")
    ] = Path("sentinel.yaml"),
) -> None:
    """Tell Sentinel about a deploy or config change (signed; run it from CI after deploying)."""
    register_secret(secret)
    if kind not in {"deploy", "rollback", "config_change"}:
        raise _fail("--kind must be deploy, rollback or config_change", 2)
    if service is None:
        service = load_target_config(target_config).service if target_config.is_file() else None
    if not service:
        raise _fail("pass --service (or run from a folder with sentinel.yaml)", 2)
    sha = (
        sha
        or os.environ.get("GITHUB_SHA")
        or os.environ.get("CI_COMMIT_SHA")
        or _git(Path.cwd(), "rev-parse", "HEAD")
    )
    run_id = os.environ.get("GITHUB_RUN_ID") or os.environ.get("CI_PIPELINE_ID") or ""
    body = {
        "kind": kind,
        "service": service,
        "environment": environment,
        "version": version,
        "git_sha": sha,
        "previous_version": previous,
        "changed_keys": list(changed_key or []),
        "occurred_at": datetime.now(UTC).isoformat(),
        "idempotency_key": hashlib.sha256(
            f"{service}:{environment}:{kind}:{version}:{sha or ''}:{run_id}".encode()
        ).hexdigest(),
    }
    data = json.dumps(body, separators=(",", ":")).encode()
    stamp = str(int(time.time()))
    signature = hmac.new(secret.encode(), stamp.encode() + b"." + data, hashlib.sha256)
    endpoint = url.rstrip("/") + "/v1/events/releases"
    try:
        response = httpx.post(
            endpoint,
            content=data,
            timeout=15,
            headers={
                "Content-Type": "application/json",
                "X-Sentinel-Timestamp": stamp,
                "X-Sentinel-Signature": f"sha256={signature.hexdigest()}",
            },
        )
    except httpx.HTTPError as exc:
        raise _fail(f"could not reach {endpoint} ({type(exc).__name__})") from None
    if response.status_code >= 400:
        raise _fail(f"Sentinel answered HTTP {response.status_code}: {response.text[:200]}")
    console.print(f"recorded {kind} {version} of {service} ({(sha or 'no sha')[:12]})")
