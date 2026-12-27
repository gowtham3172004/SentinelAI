"""Reproduction tests and fix proposals: model contracts and the rules that bound them.

Pure. The model may propose:
- **A reproduction test:** one new test file under the tests folder.
- **A fix:** exact search-and-replace edits to existing files.

The rules below decide whether a proposal is acceptable before anything runs in a sandbox.
Sentinel never applies a fix to the user's repository. A fix is a suggestion with a diff and,
when a sandbox is available, verification evidence.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from posixpath import normpath
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from sentinelai.domain.investigation import Citation

MAX_TEST_CHARS = 8000
MAX_EDIT_CHARS = 4000


class RemediationError(ValueError):
    """A proposal breaks the rules (path, scope or an edit that does not apply)."""


# --------------------------------------------------------------------------- model contracts


class ReproductionPlan(BaseModel):
    """A minimal test that fails the same way production fails."""

    model_config = ConfigDict(extra="forbid")

    test_path: Annotated[str, StringConstraints(max_length=200)]
    test_code: Annotated[str, StringConstraints(min_length=1, max_length=MAX_TEST_CHARS)]
    expected_exception: Annotated[str, StringConstraints(max_length=120)]
    rationale: Annotated[str, StringConstraints(max_length=800)]


class FileEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: Annotated[str, StringConstraints(max_length=300)]
    search: Annotated[str, StringConstraints(min_length=1, max_length=MAX_EDIT_CHARS)]
    replace: Annotated[str, StringConstraints(max_length=MAX_EDIT_CHARS)]


class FixProposal(BaseModel):
    """The smallest change that removes the root cause, as exact edits."""

    model_config = ConfigDict(extra="forbid")

    summary: Annotated[str, StringConstraints(max_length=600)]
    edits: list[FileEdit] = Field(min_length=1, max_length=5)
    rationale: Annotated[str, StringConstraints(max_length=1200)]
    citations: list[Citation] = Field(min_length=1)


# --------------------------------------------------------------------------- rules


def _clean(path: str) -> str:
    clean = normpath(path.replace("\\", "/").strip())
    if not clean or clean.startswith(("/", "-", "..")) or "/../" in f"/{clean}/" or ":" in clean:
        raise RemediationError(f"unsafe path: {path!r}")
    return clean


def check_test_path(path: str, tests_root: str, existing: Sequence[str]) -> str:
    """A new file inside the tests folder; it must not overwrite an existing file."""
    clean = _clean(path)
    root = tests_root.strip("/").rstrip("/") + "/" if tests_root.strip("/") else ""
    if root and not clean.startswith(root):
        raise RemediationError(f"the reproduction test must be under {root} (got {clean})")
    if clean in set(existing):
        raise RemediationError(f"{clean} already exists; use a new file name")
    return clean


def apply_edits(files: Mapping[str, str], edits: Sequence[FileEdit]) -> dict[str, str]:
    """Apply exact search/replace edits. Each search text must occur exactly once."""
    changed: dict[str, str] = {}
    for edit in edits:
        path = _clean(edit.path)
        current = changed.get(path, files.get(path))
        if current is None:
            raise RemediationError(f"{path} does not exist at the deployed revision")
        count = current.count(edit.search)
        if count != 1:
            where = "not found" if count == 0 else f"found {count} times"
            raise RemediationError(f"edit for {path}: the search text was {where}")
        changed[path] = current.replace(edit.search, edit.replace, 1)
    return changed


@dataclass(frozen=True)
class Scope:
    max_files: int = 3
    max_changed_lines: int = 60
    protected: tuple[str, ...] = ()  # path prefixes that must never be edited


def changed_line_count(before: str, after: str) -> int:
    diff = difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="", n=0)
    return sum(1 for line in diff if line[:1] in "+-" and not line.startswith(("+++", "---")))


def check_scope(files: Mapping[str, str], changed: Mapping[str, str], scope: Scope) -> None:
    if len(changed) > scope.max_files:
        raise RemediationError(f"the fix touches {len(changed)} files (limit {scope.max_files})")
    for path in changed:
        if any(path.startswith(p.rstrip("/")) for p in scope.protected if p):
            raise RemediationError(f"{path} is protected (sentinel.yaml sensitive_modules)")
    total = sum(changed_line_count(files[p], changed[p]) for p in changed)
    if total > scope.max_changed_lines:
        raise RemediationError(f"the fix changes {total} lines (limit {scope.max_changed_lines})")


def unified_diff(files: Mapping[str, str], changed: Mapping[str, str]) -> str:
    parts: list[str] = []
    for path in sorted(changed):
        parts.extend(difflib.unified_diff(
            files[path].splitlines(keepends=True), changed[path].splitlines(keepends=True),
            fromfile=f"a/{path}", tofile=f"b/{path}",
        ))  # fmt: skip
    return "".join(parts)


def signature_matches(output: str, exception_type: str, function: str | None) -> bool:
    """Did the run fail the way production failed (same exception, same function if known)?"""
    short = exception_type.rsplit(".", 1)[-1]
    if not short or not re.search(rf"\b{re.escape(short)}\b", output):
        return False
    return function is None or re.search(rf"\b{re.escape(function)}\b", output) is not None


ReproStatus = Literal["reproduced", "not_reproduced", "skipped", "error"]
FixStatus = Literal["verified", "failed_verification", "unverified", "rejected", "skipped"]


@dataclass(frozen=True)
class Reproduction:
    status: ReproStatus
    detail: str
    test_path: str | None = None
    test_code: str | None = None
    output: str = ""


@dataclass(frozen=True)
class SuggestedFix:
    status: FixStatus
    summary: str
    rationale: str = ""
    diff: str = ""
    detail: str = ""
    output: str = ""
    citations: tuple[str, ...] = ()
    edits: tuple[dict[str, str], ...] = ()  # exact search/replace edits, machine-applicable


@dataclass(frozen=True)
class SandboxResult:
    exit_code: int
    output: str
    timed_out: bool = False
    seconds: float = 0.0


class SandboxError(RuntimeError):
    """The sandbox could not prepare or run (not a test failure)."""
