"""Getting-started commands: init, deploy init, send-deploy."""

from __future__ import annotations

import hashlib
import hmac
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from sentinelai.cli.main import app
from sentinelai.config.target import load_target_config
from tests.codeintel_repo import git

runner = CliRunner()


def test_init_python_project(tmp_path: Path) -> None:
    project = tmp_path / "Billing API"
    (project / "billing").mkdir(parents=True)
    (project / "billing" / "app.py").write_text("x = 1\n")
    (project / "tests").mkdir()
    (project / "tests" / "test_app.py").write_text("x = 1\n")
    (project / "pyproject.toml").write_text("[project]\nname='billing'\n")
    git(project, "init", "-q")
    git(project, "remote", "add", "origin", "https://github.com/acme/billing.git")

    result = runner.invoke(app, ["init", str(project)])
    assert result.exit_code == 0, result.output
    config = load_target_config(project / "sentinel.yaml")
    assert config.service == "billing-api"
    assert config.source_roots == ["billing/"]
    assert config.repository.url == "https://github.com/acme/billing.git"
    assert config.repository.name == "billing-api"
    assert "Next steps" in result.output

    again = runner.invoke(app, ["init", str(project)])
    assert again.exit_code == 2
    assert "already exists" in again.output
    assert runner.invoke(app, ["init", str(project), "--force", "--service", "b"]).exit_code == 0


@pytest.mark.parametrize(
    ("marker", "layout", "roots"),
    [
        ("pom.xml", "src/main/java/App.java", ["src/main/"]),
        ("package.json", "src/index.js", ["src/"]),
        ("go.mod", "cmd/main.go", ["cmd/"]),
    ],
)
def test_init_other_languages(tmp_path: Path, marker: str, layout: str, roots: list[str]) -> None:
    (tmp_path / marker).write_text("{}")
    (tmp_path / layout).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / layout).write_text("code")
    assert runner.invoke(app, ["init", str(tmp_path)]).exit_code == 0
    assert load_target_config(tmp_path / "sentinel.yaml").source_roots == roots


def test_init_never_copies_credentials_from_the_remote(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    git(tmp_path, "remote", "add", "origin", "https://user:pw@github.com/acme/x.git")
    assert runner.invoke(app, ["init", str(tmp_path)]).exit_code == 0
    text = (tmp_path / "sentinel.yaml").read_text()
    assert "pw@" not in text
    assert load_target_config(tmp_path / "sentinel.yaml").repository.url is None


def test_deploy_init_writes_a_self_contained_deployment(tmp_path: Path) -> None:
    target = tmp_path / "sentinel.yaml"
    target.write_text("service: s\n")
    out = tmp_path / "sentinel-deploy"
    result = runner.invoke(
        app, ["deploy", "init", "--target-config", str(target), "--dir", str(out)]
    )
    assert result.exit_code == 0, result.output
    env = out / ".env"
    values = dict(
        line.split("=", 1)
        for line in env.read_text().splitlines()
        if "=" in line and not line.startswith("#")
    )
    secrets = [
        values[k]
        for k in (
            "SENTINELAI_ADMIN_DB_PASSWORD",
            "SENTINELAI_TELEMETRY_DB_PASSWORD",
            "SENTINELAI_WORKER_DB_PASSWORD",
            "SENTINELAI_INGEST_TOKEN",
            "SENTINELAI_RELEASE_WEBHOOK_SECRET",
        )
    ]
    assert len(set(secrets)) == 5
    assert all(len(s) >= 40 for s in secrets)
    assert values["SENTINELAI_TARGET_CONFIG"].endswith("sentinel.yaml")
    assert "SENTINELAI_SMTP_HOST" in values
    assert (out / "compose.yaml").read_text() == Path("deploy/compose.yaml").read_text()
    assert (out / ".gitignore").read_text().splitlines() == [".env", "backups/"]
    assert not (out / "compose.sandbox.yaml").exists()
    assert "DOCKER_GID" not in values

    again = runner.invoke(
        app, ["deploy", "init", "--target-config", str(target), "--dir", str(out)]
    )
    assert again.exit_code == 2
    sandboxed = runner.invoke(
        app,
        [
            "deploy",
            "init",
            "--target-config",
            str(target),
            "--dir",
            str(out),
            "--sandbox",
            "--force",
        ],
    )
    assert sandboxed.exit_code == 0
    assert "root-equivalent" in sandboxed.output
    assert "docker.sock" in (out / "compose.sandbox.yaml").read_text()
    assert "DOCKER_GID=" in env.read_text()
    missing = runner.invoke(
        app,
        [
            "deploy",
            "init",
            "--target-config",
            str(tmp_path / "no.yaml"),
            "--dir",
            str(tmp_path / "x"),
        ],
    )
    assert missing.exit_code == 2


def test_packaged_compose_matches_the_repository_copy() -> None:
    from importlib import resources  # noqa: PLC0415

    packaged = resources.files("sentinelai.assets").joinpath("compose.yaml").read_text("utf-8")
    assert packaged == Path("deploy/compose.yaml").read_text(encoding="utf-8")


FAKE_DOCKER = """import json, sys
with open(sys.argv[1], "a", encoding="utf-8") as log:
    log.write(json.dumps(sys.argv[2:]) + chr(10))
"""


@pytest.fixture
def fake_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    script = tmp_path / "fake_docker.py"
    script.write_text(FAKE_DOCKER)
    calls = tmp_path / "calls.log"
    monkeypatch.setenv(
        "SENTINELAI_DOCKER",
        f"{Path(sys.executable).as_posix()} {script.as_posix()} {calls.as_posix()}",
    )
    return calls


def test_up_status_down_and_backup_run_compose(tmp_path: Path, fake_docker: Path) -> None:
    target = tmp_path / "sentinel.yaml"
    target.write_text("service: s\n")
    out = tmp_path / "dep"
    assert (
        runner.invoke(
            app, ["deploy", "init", "--target-config", str(target), "--dir", str(out), "--sandbox"]
        ).exit_code
        == 0
    )
    for command in (["up"], ["status"], ["down"], ["backup"]):
        result = runner.invoke(app, [*command, "--dir", str(out)])
        assert result.exit_code == 0, result.output
    calls = [json.loads(line) for line in fake_docker.read_text().splitlines()]
    assert all(c[0] == "compose" for c in calls)
    assert calls[0][-3:] == ["up", "-d", "--wait"]
    assert str(out / "compose.sandbox.yaml") in calls[0]
    assert calls[1][-1] == "ps"
    assert calls[2][-1] == "down"
    assert calls[3][-5:] == ["--profile", "backup", "run", "--rm", "backup"]
    nowhere = runner.invoke(app, ["up", "--dir", str(tmp_path / "missing")])
    assert nowhere.exit_code == 2
    assert "deploy init" in nowhere.output


def test_operator_commands_run_inside_the_deployment(
    tmp_path: Path, fake_docker: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "sentinel.yaml"
    target.write_text("service: s\n")
    out = tmp_path / "sentinel-deploy"
    assert (
        runner.invoke(
            app, ["deploy", "init", "--target-config", str(target), "--dir", str(out)]
        ).exit_code
        == 0
    )
    monkeypatch.delenv("SENTINELAI_DATABASE_URL", raising=False)
    monkeypatch.setenv("SENTINELAI_DEPLOY_DIR", str(out))
    monkeypatch.setattr(sys, "argv", ["sentinelai", "report", "INC-1000"])
    result = runner.invoke(app, ["report", "INC-1000"])
    assert result.exit_code == 0, result.output
    call = json.loads(fake_docker.read_text().splitlines()[-1])
    assert call[-6:] == ["exec", "-T", "worker", "sentinelai", "report", "INC-1000"]


def test_send_deploy_signs_the_event(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sent: dict[str, Any] = {}

    def fake_post(
        url: str, *, content: bytes, headers: dict[str, str], timeout: float
    ) -> httpx.Response:
        sent.update(url=url, body=content, headers=headers)
        return httpx.Response(200, json={"recorded": True})

    monkeypatch.setattr(httpx, "post", fake_post)
    monkeypatch.setenv("SENTINELAI_URL", "https://sentinel.example.com/")
    monkeypatch.setenv("SENTINELAI_RELEASE_WEBHOOK_SECRET", "hook-secret")
    (tmp_path / "sentinel.yaml").write_text("service: checkout\n")
    result = runner.invoke(
        app,
        [
            "send-deploy",
            "--version",
            "v1.2.3",
            "--sha",
            "a" * 40,
            "--target-config",
            str(tmp_path / "sentinel.yaml"),
        ],
    )
    assert result.exit_code == 0, result.output
    assert sent["url"] == "https://sentinel.example.com/v1/events/releases"
    body = json.loads(sent["body"])
    assert (body["service"], body["version"], body["git_sha"], body["kind"]) == (
        "checkout",
        "v1.2.3",
        "a" * 40,
        "deploy",
    )
    assert len(body["idempotency_key"]) == 64
    headers = sent["headers"]
    expected = hmac.new(
        b"hook-secret",
        headers["X-Sentinel-Timestamp"].encode() + b"." + sent["body"],
        hashlib.sha256,
    ).hexdigest()
    assert headers["X-Sentinel-Signature"] == f"sha256={expected}"
    assert "hook-secret" not in result.output

    config = runner.invoke(
        app,
        [
            "send-deploy",
            "--version",
            "v2",
            "--kind",
            "config_change",
            "--changed-key",
            "TIMEOUT",
            "--service",
            "checkout",
            "--sha",
            "b" * 40,
        ],
    )
    assert config.exit_code == 0
    assert json.loads(sent["body"])["changed_keys"] == ["TIMEOUT"]
    bad = runner.invoke(app, ["send-deploy", "--version", "v2", "--kind", "nope", "--service", "x"])
    assert bad.exit_code == 2
