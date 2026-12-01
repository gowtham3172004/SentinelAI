"""``sentinelai code`` commands against a throwaway repository."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from sentinelai.cli.main import app
from tests.codeintel_repo import Repo, build

runner = CliRunner()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Repo:
    data = tmp_path / "data"
    monkeypatch.setenv("SENTINELAI_DATA_DIR", str(data))
    built = build(tmp_path)
    # build() mirrors into tmp/mirrors; the CLI uses <data>/mirrors, so mirror through the CLI.
    result = runner.invoke(app, ["code", "mirror", str(built.work), "--name", "demo"])
    assert result.exit_code == 0, result.output
    assert "created mirror demo" in result.output
    return built


def run(*args: str) -> dict[str, Any]:
    result = runner.invoke(app, ["code", *args, "--json"])
    assert result.exit_code == 0, result.output
    data: dict[str, Any] = json.loads(result.output)
    return data


def test_mirror_is_listed_and_refreshable(repo: Repo) -> None:
    assert run("mirrors")["mirrors"] == ["demo"]
    again = runner.invoke(app, ["code", "mirror", str(repo.work), "--name", "demo"])
    assert "refreshed mirror demo" in again.output


def test_queries_report_the_resolved_revision(repo: Repo, tmp_path: Path) -> None:
    hits = run("search", "strip", "--rev", "v2")
    assert hits["revision"] == repo.v2
    assert hits["hits"] == [{"path": "app/orders.py", "line": 5,
                             "text": '    return " ".join(note.strip().split())'}]  # fmt: skip
    symbols = run("symbol", "normalize", "--rev", "v1")
    assert [s["qualname"] for s in symbols["symbols"]] == ["normalize"]
    shown = run("show", "app/util.py", "--rev", "v1")
    assert "def helper" in str(shown["text"])
    assert shown["truncated"] is False
    function = run("function", "Service.create", "--rev", "v2")
    assert function["start"] == 9
    blame = run("blame", "app/orders.py", "--rev", "v2", "--start", "5", "--end", "5")
    assert blame["lines"][0]["commit"] == repo.v2
    log = run("log", "--from", "v1", "--to", "v2")
    assert [c["sha"] for c in log["commits"]] == [repo.v2]
    diff = run("diff", "v1", "v2")
    assert "if note is None" in str(diff["diff"])
    archive = run("archive", "--rev", "v1", "--out", str(tmp_path / "v1.tar"))
    assert len(str(archive["sha256"])) == 64
    assert (tmp_path / "v1.tar").stat().st_size == archive["bytes"]


def test_human_output_and_errors(repo: Repo) -> None:
    text = runner.invoke(app, ["code", "function", "normalize", "--rev", "v1"])
    assert text.exit_code == 0
    assert "app/orders.py:4-7" in text.output
    missing = runner.invoke(app, ["code", "show", "nope.py", "--rev", "v1"])
    assert missing.exit_code == 1
    assert "does not exist" in missing.output
    bad_rev = runner.invoke(app, ["code", "show", "app/util.py", "--rev", "no-such-tag"])
    assert bad_rev.exit_code == 1
    unknown = runner.invoke(app, ["code", "show", "a.py", "--rev", "v1", "--repo", "other"])
    assert unknown.exit_code == 2
    assert "no mirror named" in unknown.output


def test_repo_must_be_chosen_when_ambiguous(repo: Repo) -> None:
    runner.invoke(app, ["code", "mirror", str(repo.work), "--name", "second"])
    result = runner.invoke(app, ["code", "search", "x", "--rev", "v1"])
    assert result.exit_code == 2
    assert "--repo" in result.output
