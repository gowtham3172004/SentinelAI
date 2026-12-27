"""Git mirror adapter against a real throwaway repository (needs the git CLI, like CI has)."""

from __future__ import annotations

import io
import tarfile
from pathlib import Path

import pytest

from sentinelai.adapters.git.mirror import GitError, GitMirror, mirror_path
from sentinelai.domain.codeintel import CodeIntelError
from tests.codeintel_repo import V1, V2_ORDERS, Repo, build


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    return build(tmp_path)


@pytest.mark.at("AT-CI-01")
def test_reads_are_pinned_to_revisions(repo: Repo) -> None:
    m = repo.mirror
    assert m.resolve("v1") == repo.v1
    assert m.resolve(repo.v2[:10]) == repo.v2
    assert sorted(m.list_files(repo.v1)) == sorted(V1)
    assert m.read_file(repo.v1, "app/orders.py") == V1["app/orders.py"].encode()
    assert m.read_file(repo.v2, "app/orders.py") == V2_ORDERS.encode()
    assert m.read_file(repo.v2, "app/missing.py") is None
    commits = m.log(repo.v1, repo.v2)
    assert [c.sha for c in commits] == [repo.v2]
    assert commits[0].subject == "simplify normalize"
    assert m.commit(repo.v1).parents == ()
    assert "-    if note is None:" in m.diff(repo.v1, repo.v2, ("app/orders.py",))
    hits = m.grep(repo.v2, r"def \w+", ("app",))
    assert {(h.path, h.text) for h in hits} >= {("app/orders.py", "def normalize(note):"),
                                                ("app/util.py", "def helper():")}  # fmt: skip
    assert m.grep(repo.v2, "no-such-text-anywhere") == []


@pytest.mark.at("AT-CI-01")
def test_blame_attributes_lines_to_commits(repo: Repo) -> None:
    lines = repo.mirror.blame(repo.v2, "app/orders.py", 4, 5)
    assert [(b.line, b.commit) for b in lines] == [(4, repo.v1), (5, repo.v2)]
    assert lines[1].content == '    return " ".join(note.strip().split())'
    assert lines[0].author == "Dev"


@pytest.mark.at("AT-CI-04")
def test_archive_is_stable_and_matches_the_revision(repo: Repo) -> None:
    first, digest = repo.mirror.archive(repo.v1)
    again, digest_again = repo.mirror.archive(repo.v1)
    assert digest == digest_again
    assert first == again
    assert repo.mirror.archive(repo.v2)[1] != digest
    with tarfile.open(fileobj=io.BytesIO(first)) as tar:
        files = {m.name: tar.extractfile(m).read() for m in tar.getmembers() if m.isfile()}  # type: ignore[union-attr]
    assert files == {path: content.encode() for path, content in V1.items()}


@pytest.mark.at("AT-CI-02")
def test_planted_hooks_and_filters_never_execute(repo: Repo, tmp_path: Path) -> None:
    """A hostile mirror config (filter, textconv, hooks path) is refused before anything runs."""
    marker = tmp_path / "pwned"
    hooks = repo.mirror.path / "hooks"
    hooks.mkdir(exist_ok=True)
    for hook in ("post-checkout", "reference-transaction", "pre-auto-gc"):
        script = hooks / hook
        script.write_text(f"#!/bin/sh\ntouch '{marker.as_posix()}'\n")
        script.chmod(0o755)
    # Hooks alone: every read still works, and no hook ran.
    m = GitMirror.open(repo.mirror.path)
    m.read_file(repo.v2, "app/orders.py")
    m.archive(repo.v2)
    m.blame(repo.v2, "app/orders.py", 1, 3)
    m.grep(repo.v2, "def")
    assert not marker.exists()

    with (repo.mirror.path / "config").open("a") as config:
        config.write(f'[filter "evil"]\n\tsmudge = touch {marker.as_posix()}\n')
    with pytest.raises(GitError, match="refuses to honour"):
        GitMirror.open(repo.mirror.path)
    with pytest.raises(GitError, match="refuses to honour"):
        m.fetch()
    assert not marker.exists()


@pytest.mark.parametrize("bad", ["--output=/tmp/x", "-p", "../outside", "/etc/passwd", ""])
def test_rejects_option_injection_and_escaping_paths(repo: Repo, bad: str) -> None:
    with pytest.raises(CodeIntelError):
        repo.mirror.read_file(repo.v2, bad)


def test_rejects_short_shas_and_option_revisions(repo: Repo) -> None:
    with pytest.raises(CodeIntelError):
        repo.mirror.read_file(repo.v2[:12], "app/orders.py")
    with pytest.raises(GitError):
        repo.mirror.resolve("--all")
    with pytest.raises(GitError):
        repo.mirror.resolve("no-such-tag")


def test_mirror_naming_and_creation_rules(repo: Repo, tmp_path: Path) -> None:
    assert mirror_path(tmp_path, "shop-api").name == "shop-api.git"
    for bad in ("../x", "-x", "a/b", ""):
        with pytest.raises(GitError):
            mirror_path(tmp_path, bad)
    with pytest.raises(GitError, match="already exists"):
        GitMirror.create(str(repo.work), repo.mirror.path)
    with pytest.raises(GitError, match="not a bare git repository"):
        GitMirror.open(tmp_path / "nowhere.git")


def test_fetch_picks_up_new_commits(repo: Repo) -> None:
    from tests.codeintel_repo import git  # noqa: PLC0415

    (repo.work / "app/util.py").write_text("def helper():\n    return 2\n")
    git(repo.work, "commit", "-q", "-am", "v3")
    new = git(repo.work, "rev-parse", "HEAD")
    with pytest.raises(GitError):
        repo.mirror.commit(new)
    repo.mirror.fetch()
    assert repo.mirror.commit(new).subject == "v3"


@pytest.fixture(params=["git", "python"])
def engine(request: pytest.FixtureRequest, repo: Repo) -> GitMirror:
    """Both search engines: git's PCRE grep, and the Python fallback used when git lacks PCRE."""
    mirror = GitMirror.open(repo.mirror.path)
    if request.param == "python":
        mirror._pcre = False
    return mirror


@pytest.mark.at("AT-CI-01")
def test_search_semantics_are_identical_on_both_engines(engine: GitMirror, repo: Repo) -> None:
    def found(pattern: str, *paths: str, ignore_case: bool = False) -> set[tuple[str, int]]:
        hits = engine.grep(repo.v1, pattern, paths, ignore_case=ignore_case)
        return {(h.path, h.line) for h in hits}

    assert found(r"def \w+\(") == {("app/orders.py", 4), ("app/orders.py", 11),
                                   ("app/util.py", 1)}  # fmt: skip
    assert found(r"return \d") == {("app/util.py", 2)}
    assert found(r"\bnote\b", "app/orders.py") == {("app/orders.py", 4), ("app/orders.py", 5),
                                                   ("app/orders.py", 7), ("app/orders.py", 11),
                                                   ("app/orders.py", 12)}  # fmt: skip
    assert found("SERVICE", ignore_case=True) == {("app/orders.py", 10)}
    assert found("SERVICE") == set()
    assert found(r"def \w+", "app/util.py") == {("app/util.py", 1)}
    assert found("demo", "app") == set()
    hit = engine.grep(repo.v1, "helper", ("app/util.py",))[0]
    assert hit.text == "def helper():"
    with pytest.raises(GitError):
        engine.grep(repo.v1, "(unclosed")


def test_python_engine_skips_binary_files(repo: Repo) -> None:
    from tests.codeintel_repo import git  # noqa: PLC0415

    (repo.work / "blob.bin").write_bytes(b"\x00\x01needle\x00")
    (repo.work / "text.txt").write_text("needle\n")
    git(repo.work, "add", ".")
    git(repo.work, "commit", "-q", "-m", "binary")
    head = git(repo.work, "rev-parse", "HEAD")
    repo.mirror.fetch()
    mirror = GitMirror.open(repo.mirror.path)
    mirror._pcre = False
    assert [(h.path, h.line) for h in mirror.grep(head, "needle")] == [("text.txt", 1)]
