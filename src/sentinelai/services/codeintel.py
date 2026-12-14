"""Code intelligence service (D2 §7.4-7.6): query tools, frame mapping and pre-ranking.

Facts only. Nothing here asks a model, and every answer is pinned to a full commit SHA. Symbol
indexing is Python-first (``ast``). For other languages the same tools work at file and line
level: search, read, blame, diffs and the suspect range are language-agnostic.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

from sentinelai.domain.codeintel import (
    EXCERPT_CONTEXT,
    MAX_LINES,
    BlameLine,
    Bounded,
    Candidate,
    CodeIntelError,
    Commit,
    FingerprintFrames,
    FrameRef,
    GrepHit,
    MappedFrame,
    Symbol,
    bound_lines,
    bound_text,
    changed_lines,
    enclosing_symbol,
    overlaps,
    pre_rank,
    python_symbols,
    require_sha,
    resolve_frame_path,
    safe_repo_path,
)
from sentinelai.services.ports import GitReader

MAX_INDEXED_FILE_BYTES = 1024 * 1024
_MODULE_LEVEL = frozenset({"<module>", "<anonymous>", "<lambda>"})


@dataclass(frozen=True)
class Excerpt:
    """A line range of one file at one revision, with the whole file's SHA-256 for checking."""

    revision: str
    path: str
    start: int
    end: int
    content: Bounded
    file_sha256: str


@dataclass(frozen=True)
class SearchResult:
    revision: str
    hits: tuple[GrepHit, ...]
    truncated: bool


@dataclass(frozen=True)
class SuspectRange:
    """Commits after the previous release up to and including the deployed one (D2 §7.5)."""

    previous: str | None
    deployed: str
    commits: tuple[Commit, ...]
    changed: dict[str, list[tuple[int, int]]] = field(default_factory=dict)

    @property
    def shas(self) -> frozenset[str]:
        return frozenset(c.sha for c in self.commits)


@dataclass(frozen=True)
class Localization:
    revision: str
    suspect: SuspectRange
    frames: tuple[MappedFrame, ...]
    candidates: tuple[Candidate, ...]
    notes: tuple[str, ...]


class CodeIntel:
    def __init__(self, git: GitReader) -> None:
        self._git = git
        self._trees: dict[str, list[str]] = {}
        self._symbols: dict[tuple[str, str], list[Symbol]] = {}

    # ------------------------------------------------------------------ basics

    def resolve(self, rev: str) -> str:
        return self._git.resolve(rev)

    def files(self, sha: str) -> list[str]:
        sha = require_sha(sha)
        if sha not in self._trees:
            self._trees[sha] = self._git.list_files(sha)
        return self._trees[sha]

    def _text(self, sha: str, path: str) -> tuple[str, str] | None:
        data = self._git.read_file(sha, path)
        if data is None:
            return None
        return data.decode("utf-8", "replace"), hashlib.sha256(data).hexdigest()

    def read_text(self, sha: str, path: str) -> str | None:
        """Whole file text at a revision, or ``None`` if it does not exist."""
        loaded = self._text(require_sha(sha), safe_repo_path(path))
        return loaded[0] if loaded else None

    def symbols(self, sha: str, path: str) -> list[Symbol]:
        key = (require_sha(sha), safe_repo_path(path))
        if key not in self._symbols:
            found: list[Symbol] = []
            if key[1].endswith(".py"):
                data = self._git.read_file(*key)
                if data is not None and len(data) <= MAX_INDEXED_FILE_BYTES:
                    found = python_symbols(key[1], data.decode("utf-8", "replace"))
            self._symbols[key] = found
        return self._symbols[key]

    # ------------------------------------------------------------------ query tools (§7.4)

    def search_text(self, sha: str, pattern: str, paths: Sequence[str] = ()) -> SearchResult:
        hits = self._git.grep(require_sha(sha), pattern, tuple(paths))
        return SearchResult(sha, tuple(hits[:MAX_LINES]), truncated=len(hits) > MAX_LINES)

    def find_symbol(self, sha: str, name: str) -> list[Symbol]:
        """Definitions whose simple or qualified name matches (``a.b`` matches ``X.a.b``)."""
        matches: list[Symbol] = []
        for path in self.files(sha):
            for symbol in self.symbols(sha, path):
                if name in (symbol.name, symbol.qualname) or symbol.qualname.endswith("." + name):
                    matches.append(symbol)
        return matches[:MAX_LINES]

    def get_file(self, sha: str, path: str, start: int = 1, end: int | None = None) -> Excerpt:
        path = safe_repo_path(path)
        loaded = self._text(require_sha(sha), path)
        if loaded is None:
            raise CodeIntelError(f"{path} does not exist at {sha[:12]}")
        text, digest = loaded
        lines = text.splitlines()
        first = max(start, 1)
        last = min(end if end is not None else len(lines), len(lines))
        numbered = [f"{n:>5}  {lines[n - 1]}" for n in range(first, last + 1)]
        return Excerpt(sha, path, first, last, bound_lines(numbered), digest)

    def get_function(self, sha: str, qualname: str) -> Excerpt:
        matches = [s for s in self.find_symbol(sha, qualname) if s.kind != "class"]
        exact = [s for s in matches if s.qualname == qualname] or matches
        if not exact:
            raise CodeIntelError(f"no function {qualname!r} at {sha[:12]}")
        if len(exact) > 1:
            where = ", ".join(f"{s.path}:{s.qualname}" for s in exact[:5])
            raise CodeIntelError(f"{qualname!r} is ambiguous at {sha[:12]}: {where}")
        symbol = exact[0]
        return self.get_file(sha, symbol.path, symbol.start, symbol.end)

    def blame(self, sha: str, path: str, start: int, end: int) -> list[BlameLine]:
        end = min(end, start + MAX_LINES - 1)
        return self._git.blame(require_sha(sha), safe_repo_path(path), start, end)

    def log(self, base: str | None, head: str, paths: Sequence[str] = ()) -> list[Commit]:
        return self._git.log(base, head, tuple(paths))

    def diff(self, base: str, head: str, paths: Sequence[str] = ()) -> Bounded:
        return bound_text(self._git.diff(base, head, tuple(paths)))

    def archive(self, sha: str) -> tuple[bytes, str]:
        return self._git.archive(require_sha(sha))

    # ------------------------------------------------------------------ change correlation

    def suspect_range(self, previous: str | None, deployed: str) -> SuspectRange:
        deployed = require_sha(deployed)
        if previous is None:
            return SuspectRange(None, deployed, ())
        previous = require_sha(previous)
        commits = tuple(self._git.log(previous, deployed))
        changed = changed_lines(self._git.diff(previous, deployed, context=0))
        return SuspectRange(previous, deployed, commits, changed)

    def map_frame(self, sha: str, frame: FrameRef, suspect: SuspectRange) -> MappedFrame:
        """D2 §7.5: resolve the frame at ``sha``, check the function, excerpt and blame it."""
        resolved = resolve_frame_path(frame.path, self.files(sha))
        if resolved is None:
            return _mismatch(frame, None, "file not found at the deployed revision")
        loaded = self._text(sha, resolved)
        assert loaded is not None  # noqa: S101 - listed in the tree a moment ago
        lines = loaded[0].splitlines()
        line = frame.line
        if line is None or not 1 <= line <= len(lines):
            return _mismatch(frame, resolved, "line outside the file at the deployed revision")

        symbol = enclosing_symbol(self.symbols(sha, resolved), line)
        reason: str | None = None
        if resolved.endswith(".py") and frame.function not in _MODULE_LEVEL:
            if symbol is None:
                reason = f"line {line} is not inside a function named {frame.function}"
            elif symbol.name != frame.function:
                reason = f"line {line} is inside {symbol.qualname}, not {frame.function}"

        blame = self._git.blame(sha, resolved, line, line)
        commit = blame[0].commit if blame else None
        spans = suspect.changed.get(resolved, [])
        if symbol is not None:
            function_changed = overlaps(symbol, spans)
        else:
            function_changed = any(start <= line <= end for start, end in spans)
        first = max(1, line - EXCERPT_CONTEXT)
        last = min(len(lines), line + EXCERPT_CONTEXT)
        excerpt = bound_lines([f"{n:>5}{'>' if n == line else ' '} {lines[n - 1]}"
                               for n in range(first, last + 1)])  # fmt: skip
        return MappedFrame(
            frame=frame,
            resolved_path=resolved,
            symbol=symbol,
            revision_mismatch=reason is not None,
            mismatch_reason=reason,
            blame_commit=commit,
            in_suspect_range=commit in suspect.shas if commit else False,
            file_changed_in_range=resolved in suspect.changed,
            function_changed_in_range=function_changed,
            excerpt=excerpt,
            excerpt_start=first,
        )

    def localize(
        self,
        deployed: str,
        previous: str | None,
        fingerprints: Sequence[FingerprintFrames],
        *,
        release_at: datetime | None,
    ) -> Localization:
        """Map every in-app frame of the incident's fingerprints and pre-rank candidates."""
        deployed = require_sha(deployed)
        suspect = self.suspect_range(previous, deployed)
        notes: list[str] = []
        if previous is None:
            notes.append("no previous release revision: the suspect range is empty")
        mapped: dict[tuple[str, str], MappedFrame] = {}
        for fp in fingerprints:
            frames = [f for f in fp.frames if f.in_app] or list(fp.frames)
            for frame in reversed(frames):  # innermost first
                key = (frame.path, frame.function)
                if key not in mapped:
                    mapped[key] = self.map_frame(deployed, frame, suspect)
        mismatches = [m for m in mapped.values() if m.revision_mismatch]
        if mismatches:
            notes.append(f"{len(mismatches)} frame(s) do not match the deployed revision; "
                         "telemetry may come from a different build")  # fmt: skip
        candidates = pre_rank(fingerprints, mapped, release_at=release_at)
        return Localization(deployed, suspect, tuple(mapped.values()), tuple(candidates),
                            tuple(notes))  # fmt: skip


def _mismatch(frame: FrameRef, resolved: str | None, reason: str) -> MappedFrame:
    return MappedFrame(
        frame=frame,
        resolved_path=resolved,
        symbol=None,
        revision_mismatch=True,
        mismatch_reason=reason,
        blame_commit=None,
        in_suspect_range=False,
        file_changed_in_range=False,
        function_changed_in_range=False,
        excerpt=None,
        excerpt_start=None,
    )
