"""Code intelligence service over a real throwaway repository."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from sentinelai.domain.codeintel import CodeIntelError, FingerprintFrames, FrameRef
from sentinelai.services.codeintel import CodeIntel
from tests.codeintel_repo import Repo, build


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    return build(tmp_path)


@pytest.fixture
def ci(repo: Repo) -> CodeIntel:
    return CodeIntel(repo.mirror)


@pytest.mark.at("AT-CI-01")
def test_golden_queries(ci: CodeIntel, repo: Repo) -> None:
    assert ci.resolve("v2") == repo.v2
    [symbol] = ci.find_symbol(repo.v2, "Service.create")
    assert (symbol.path, symbol.start, symbol.end) == ("app/orders.py", 9, 10)
    assert {s.qualname for s in ci.find_symbol(repo.v2, "normalize")} == {"normalize"}
    assert ci.find_symbol(repo.v2, "create")[0].qualname == "Service.create"

    fn = ci.get_function(repo.v1, "normalize")
    assert (fn.start, fn.end) == (4, 7)
    assert "if note is None" in fn.content.text
    assert len(fn.file_sha256) == 64

    excerpt = ci.get_file(repo.v2, "app/orders.py", 4, 5)
    assert excerpt.content.text.splitlines()[0].strip() == "4  def normalize(note):"
    with pytest.raises(CodeIntelError, match="does not exist"):
        ci.get_file(repo.v2, "nope.py")
    with pytest.raises(CodeIntelError, match="no function"):
        ci.get_function(repo.v2, "missing")

    result = ci.search_text(repo.v2, "strip")
    assert [(h.path, h.line) for h in result.hits] == [("app/orders.py", 5)]
    assert not result.truncated
    assert "-    if note is None:" in ci.diff(repo.v1, repo.v2).text
    assert [c.sha for c in ci.log(repo.v1, repo.v2)] == [repo.v2]
    assert ci.blame(repo.v2, "app/orders.py", 5, 5)[0].commit == repo.v2


def test_suspect_range_lists_commits_and_changed_lines(ci: CodeIntel, repo: Repo) -> None:
    suspect = ci.suspect_range(repo.v1, repo.v2)
    assert suspect.shas == {repo.v2}
    assert set(suspect.changed) == {"app/orders.py"}
    assert ci.suspect_range(None, repo.v2).commits == ()


@pytest.mark.at("AT-CI-05")
def test_frame_mapping_and_revision_mismatch(ci: CodeIntel, repo: Repo) -> None:
    suspect = ci.suspect_range(repo.v1, repo.v2)
    good = ci.map_frame(repo.v2, FrameRef("/srv/app/app/orders.py", "normalize", 5, True), suspect)
    assert good.resolved_path == "app/orders.py"
    assert not good.revision_mismatch
    assert good.symbol is not None
    assert good.symbol.qualname == "normalize"
    assert good.blame_commit == repo.v2
    assert good.in_suspect_range
    assert good.file_changed_in_range
    assert good.function_changed_in_range
    assert good.excerpt is not None
    assert ">" in good.excerpt.text

    caller = ci.map_frame(repo.v2, FrameRef("app/orders.py", "create", 10, True), suspect)
    assert not caller.revision_mismatch
    assert caller.file_changed_in_range
    assert not caller.function_changed_in_range

    stale = ci.map_frame(repo.v2, FrameRef("app/orders.py", "normalize", 7, True), suspect)
    assert stale.revision_mismatch
    assert "not inside a function" in (stale.mismatch_reason or "")
    wrong = ci.map_frame(repo.v2, FrameRef("app/orders.py", "save", 10, True), suspect)
    assert wrong.revision_mismatch
    assert "Service.create" in (wrong.mismatch_reason or "")
    gone = ci.map_frame(repo.v2, FrameRef("app/deleted.py", "f", 1, True), suspect)
    assert gone.revision_mismatch
    assert gone.resolved_path is None
    beyond = ci.map_frame(repo.v2, FrameRef("app/util.py", "helper", 99, True), suspect)
    assert beyond.revision_mismatch


def test_localize_ranks_the_changed_function_first(ci: CodeIntel, repo: Repo) -> None:
    release = datetime(2026, 11, 1, 10, tzinfo=UTC)
    fp = FingerprintFrames(
        "fp1", 42, release + timedelta(minutes=3), False,
        (FrameRef("app/orders.py", "create", 10, True),
         FrameRef("app/orders.py", "normalize", 5, True)),
    )  # fmt: skip
    result = ci.localize(repo.v2, repo.v1, [fp], release_at=release)
    assert result.candidates[0].function == "normalize"
    assert result.candidates[0].qualname == "normalize"
    assert result.candidates[0].score > result.candidates[1].score
    assert result.notes == ()
    no_prev = ci.localize(repo.v2, None, [fp], release_at=None)
    assert "suspect range is empty" in no_prev.notes[0]
