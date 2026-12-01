"""Code intelligence: pure types and algorithms (D2 §7, docs/design/03 §6).

Nothing here touches git or the filesystem. Adapters read objects from a mirror; services
combine these functions into query tools, frame mapping and localisation.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from posixpath import normpath

MAX_LINES = 200
MAX_BYTES = 16 * 1024
EXCERPT_CONTEXT = 30
_SHA = re.compile(r"^[0-9a-f]{40}$|^[0-9a-f]{64}$")


class CodeIntelError(ValueError):
    """A query was malformed or refers to something that does not exist."""


def require_sha(value: str) -> str:
    if not _SHA.match(value):
        raise CodeIntelError(f"not a full commit SHA: {value!r}")
    return value


def safe_repo_path(path: str) -> str:
    """Normalise a repository-relative path; refuse anything that could escape or be an option."""
    clean = path.replace("\\", "/").strip()
    if not clean or clean.startswith(("-", "/")) or ":" in clean.split("/")[0]:
        raise CodeIntelError(f"invalid repository path: {path!r}")
    normal = normpath(clean)
    if normal == ".." or normal.startswith("../") or "\x00" in normal:
        raise CodeIntelError(f"invalid repository path: {path!r}")
    return normal


# --------------------------------------------------------------------------- git facts


@dataclass(frozen=True)
class Commit:
    sha: str
    parents: tuple[str, ...]
    author: str
    committed_at: datetime
    subject: str


@dataclass(frozen=True)
class BlameLine:
    line: int
    commit: str
    author: str
    content: str


@dataclass(frozen=True)
class GrepHit:
    path: str
    line: int
    text: str


# --------------------------------------------------------------------------- bounded output


@dataclass(frozen=True)
class Bounded:
    """Tool output capped at ``MAX_LINES`` lines and ``MAX_BYTES`` bytes (AT-CI-03)."""

    text: str
    truncated: bool
    total_lines: int


def bound_lines(lines: Sequence[str], *, max_lines: int = MAX_LINES,
                max_bytes: int = MAX_BYTES) -> Bounded:  # fmt: skip
    kept: list[str] = []
    size = 0
    for line in lines[:max_lines]:
        encoded = len(line.encode("utf-8")) + 1
        if size + encoded > max_bytes:
            break
        kept.append(line)
        size += encoded
    return Bounded("\n".join(kept), truncated=len(kept) < len(lines), total_lines=len(lines))


def bound_text(text: str, **limits: int) -> Bounded:
    return bound_lines(text.splitlines(), **limits)


# --------------------------------------------------------------------------- symbols


@dataclass(frozen=True)
class Symbol:
    path: str
    name: str
    qualname: str
    kind: str  # function | method | class
    start: int
    end: int

    def contains(self, line: int) -> bool:
        return self.start <= line <= self.end


def python_symbols(path: str, source: str) -> list[Symbol]:
    """Functions, methods and classes with qualified names and line ranges (decorators included).

    Returns ``[]`` for files that do not parse; the caller records that as a limitation.
    """
    try:
        tree = ast.parse(source, filename=path)
    except (SyntaxError, ValueError):
        return []
    symbols: list[Symbol] = []

    def visit(node: ast.AST, prefix: str, in_class: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                qualname = f"{prefix}.{child.name}" if prefix else child.name
                if isinstance(child, ast.ClassDef):
                    kind = "class"
                else:
                    kind = "method" if in_class else "function"
                start = min([child.lineno, *(d.lineno for d in child.decorator_list)])
                end = child.end_lineno or child.lineno
                symbols.append(Symbol(path, child.name, qualname, kind, start, end))
                visit(child, qualname, isinstance(child, ast.ClassDef))
            else:
                visit(child, prefix, in_class)

    visit(tree, "", in_class=False)
    return symbols


def enclosing_symbol(symbols: Iterable[Symbol], line: int) -> Symbol | None:
    """The innermost function or method containing ``line`` (classes only as a last resort)."""
    containing = [s for s in symbols if s.contains(line)]
    functions = [s for s in containing if s.kind != "class"]
    pool = functions or containing
    return min(pool, key=lambda s: s.end - s.start) if pool else None


def resolve_frame_path(frame_path: str, tree_paths: Iterable[str]) -> str | None:
    """Map a stack-trace path to a file in the tree: exact match, else a unique path suffix.

    Deploy layouts differ (``/srv/app/shop/x.py`` vs ``shop/x.py``), so a tree file whose path
    is a suffix of the frame path matches when exactly one does.
    """
    clean = frame_path.replace("\\", "/")
    paths = set(tree_paths)
    if clean in paths:
        return clean
    matches = [p for p in paths if clean.endswith("/" + p)]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:  # prefer the longest (most specific) suffix if it is unique
        longest = max(len(p) for p in matches)
        best = [p for p in matches if len(p) == longest]
        return best[0] if len(best) == 1 else None
    return None


# --------------------------------------------------------------------------- diffs

_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(?P<start>\d+)(?:,(?P<count>\d+))? @@")


def changed_lines(unified_diff: str) -> dict[str, list[tuple[int, int]]]:
    """New-side line ranges touched per file, from ``git diff -U0`` output.

    A pure deletion is recorded as the two lines around it, so a function whose body only lost
    lines still counts as changed.
    """
    ranges: dict[str, list[tuple[int, int]]] = {}
    current: str | None = None
    for line in unified_diff.splitlines():
        if line.startswith("+++ "):
            target = line[4:].strip()
            current = None if target == "/dev/null" else target.removeprefix("b/")
            if current is not None:
                ranges.setdefault(current, [])
        elif line.startswith("@@") and current is not None:
            match = _HUNK.match(line)
            if not match:
                continue
            start = int(match["start"])
            count = int(match["count"]) if match["count"] is not None else 1
            if count == 0:
                ranges[current].append((max(start, 1), start + 1))
            else:
                ranges[current].append((start, start + count - 1))
    return ranges


def overlaps(symbol: Symbol, spans: Iterable[tuple[int, int]]) -> bool:
    return any(start <= symbol.end and end >= symbol.start for start, end in spans)


# --------------------------------------------------------------------------- frame mapping


@dataclass(frozen=True)
class FrameRef:
    """One stack frame as recorded by telemetry."""

    path: str
    function: str
    line: int | None
    in_app: bool


@dataclass(frozen=True)
class MappedFrame:
    """D2 §7.5: one frame resolved against the deployed revision."""

    frame: FrameRef
    resolved_path: str | None
    symbol: Symbol | None
    revision_mismatch: bool
    mismatch_reason: str | None
    blame_commit: str | None
    in_suspect_range: bool
    file_changed_in_range: bool
    function_changed_in_range: bool
    excerpt: Bounded | None
    excerpt_start: int | None


# --------------------------------------------------------------------------- pre-ranking


@dataclass(frozen=True)
class FingerprintFrames:
    """An incident fingerprint with its frames (outermost first) and statistics."""

    fingerprint: str
    occurrences: int
    first_seen: datetime
    library_only: bool
    frames: tuple[FrameRef, ...]


@dataclass(frozen=True)
class Candidate:
    path: str
    function: str
    score: float
    features: Mapping[str, float]
    fingerprints: tuple[str, ...] = ()
    resolved_path: str | None = None
    qualname: str | None = None
    line: int | None = None


@dataclass
class _Acc:
    features: dict[str, float] = field(default_factory=dict)
    fingerprints: set[str] = field(default_factory=set)
    occurrences: int = 0
    mapped: MappedFrame | None = None

    def bump(self, name: str, value: float) -> None:
        self.features[name] = max(self.features.get(name, value), value)


RECENT_AFTER_RELEASE = timedelta(minutes=30)


def pre_rank(
    fingerprints: Sequence[FingerprintFrames],
    mapped: Mapping[tuple[str, str], MappedFrame],
    *,
    release_at: datetime | None,
) -> list[Candidate]:
    """Deterministic candidate scoring (D2 §7.6), highest first, with each feature recorded.

    ``mapped`` holds frame-mapping results keyed by (frame path, frame function).
    """
    total = sum(f.occurrences for f in fingerprints) or 1
    acc: dict[tuple[str, str], _Acc] = {}
    for fp in fingerprints:
        frames = [f for f in fp.frames if f.in_app] or (list(fp.frames) if fp.library_only else [])
        innermost = frames[-1] if frames else None
        seen: set[tuple[str, str]] = set()
        for frame in frames:
            key = (frame.path, frame.function)
            entry = acc.setdefault(key, _Acc())
            entry.fingerprints.add(fp.fingerprint)
            if key not in seen:
                entry.occurrences += fp.occurrences
                seen.add(key)
            if frame is innermost and frame.in_app:
                entry.bump("innermost_in_app", 3)
            if fp.library_only:
                entry.bump("library_only", -3)
            if release_at is not None and timedelta(0) <= fp.first_seen - release_at \
                    <= RECENT_AFTER_RELEASE:  # fmt: skip
                entry.bump("first_seen_after_release", 2)
            if entry.mapped is None and key in mapped:
                entry.mapped = mapped[key]

    candidates: list[Candidate] = []
    for (path, function), entry in acc.items():
        features = dict(entry.features)
        features["occurrence_share"] = round(2 * entry.occurrences / total, 3)
        m = entry.mapped
        if m is not None:
            if m.file_changed_in_range:
                features["file_changed_in_range"] = 3
            if m.function_changed_in_range:
                features["function_changed_in_range"] = 2
            if m.revision_mismatch:
                features["revision_mismatch"] = -2
        candidates.append(
            Candidate(
                path=path,
                function=function,
                score=round(sum(features.values()), 3),
                features=features,
                fingerprints=tuple(sorted(entry.fingerprints)),
                resolved_path=m.resolved_path if m else None,
                qualname=m.symbol.qualname if m and m.symbol else None,
                line=m.frame.line if m else None,
            )
        )
    return sorted(candidates, key=lambda c: (-c.score, c.path, c.function))
