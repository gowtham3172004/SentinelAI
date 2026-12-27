from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from sentinelai.domain.codeintel import (
    MAX_BYTES,
    MAX_LINES,
    CodeIntelError,
    FingerprintFrames,
    FrameRef,
    MappedFrame,
    bound_lines,
    changed_lines,
    enclosing_symbol,
    pre_rank,
    python_symbols,
    require_sha,
    resolve_frame_path,
    safe_repo_path,
)

SOURCE = """import functools


@functools.cache
def top(x):
    def inner(y):
        return y
    return inner(x)


class Repo:
    def save(self):
        return 1

    async def load(self):
        return 2
"""


def test_python_symbols_have_qualified_names_and_ranges() -> None:
    symbols = {s.qualname: s for s in python_symbols("m.py", SOURCE)}
    assert set(symbols) == {"top", "top.inner", "Repo", "Repo.save", "Repo.load"}
    assert (symbols["top"].start, symbols["top"].end) == (4, 8)  # decorator included
    assert symbols["Repo.save"].kind == "method"
    assert symbols["top.inner"].kind == "function"
    assert symbols["Repo"].kind == "class"
    assert python_symbols("bad.py", "def broken(:\n") == []


def test_enclosing_symbol_prefers_innermost_function() -> None:
    symbols = python_symbols("m.py", SOURCE)
    assert enclosing_symbol(symbols, 7).qualname == "top.inner"  # type: ignore[union-attr]
    assert enclosing_symbol(symbols, 8).qualname == "top"  # type: ignore[union-attr]
    assert enclosing_symbol(symbols, 13).qualname == "Repo.save"  # type: ignore[union-attr]
    assert enclosing_symbol(symbols, 14).qualname == "Repo"  # type: ignore[union-attr]
    assert enclosing_symbol(symbols, 1) is None


@pytest.mark.at("AT-CI-03")
def test_outputs_are_bounded_with_a_truncated_flag() -> None:
    many = [f"line {n}" for n in range(500)]
    out = bound_lines(many)
    assert out.truncated
    assert out.total_lines == 500
    assert len(out.text.splitlines()) == MAX_LINES
    wide = ["x" * 4000] * 10
    out = bound_lines(wide)
    assert out.truncated
    assert len(out.text.encode()) <= MAX_BYTES
    small = bound_lines(["a", "b"])
    assert not small.truncated
    assert small.text == "a\nb"


@given(st.lists(st.text(max_size=300), max_size=400))
def test_bounding_never_exceeds_limits(lines: list[str]) -> None:
    out = bound_lines(lines)
    assert len(out.text.encode("utf-8")) <= MAX_BYTES
    if not out.truncated:
        assert out.text == "\n".join(lines)
    else:
        assert len(lines) > MAX_LINES or len("\n".join(lines).encode("utf-8")) >= MAX_BYTES


def test_changed_lines_from_zero_context_diff() -> None:
    diff = """diff --git a/a.py b/a.py
--- a/a.py
+++ b/a.py
@@ -3,3 +3,1 @@ def f():
-    if x:
-        return
-    y
+    z
@@ -10,2 +8,0 @@
-gone
-gone
diff --git a/new.py b/new.py
--- /dev/null
+++ b/new.py
@@ -0,0 +1,4 @@
+a
diff --git a/old.py b/old.py
--- a/old.py
+++ /dev/null
@@ -1 +0,0 @@
-x
"""
    assert changed_lines(diff) == {"a.py": [(3, 3), (8, 9)], "new.py": [(1, 4)]}


def test_resolve_frame_path_handles_deploy_layouts() -> None:
    tree = ["shop/orders/normalize.py", "shop/api.py", "tests/shop/api.py"]
    assert resolve_frame_path("shop/api.py", tree) == "shop/api.py"
    assert resolve_frame_path("/srv/app/shop/orders/normalize.py", tree) == \
        "shop/orders/normalize.py"  # fmt: skip
    assert resolve_frame_path("C:\\build\\shop\\api.py", tree) == "shop/api.py"
    assert resolve_frame_path("/x/tests/shop/api.py", tree) == "tests/shop/api.py"  # longest
    assert resolve_frame_path("/x/other.py", tree) is None


@pytest.mark.parametrize("bad", ["", "-x", "/abs", "../up", "a/../../up", "C:/x"])
def test_safe_repo_path_rejects(bad: str) -> None:
    with pytest.raises(CodeIntelError):
        safe_repo_path(bad)


def test_safe_repo_path_normalises_and_sha_validation() -> None:
    assert safe_repo_path("a/./b\\c.py") == "a/b/c.py"
    assert require_sha("a" * 40) == "a" * 40
    for bad in ("a" * 39, "A" * 40, "HEAD"):
        with pytest.raises(CodeIntelError):
            require_sha(bad)


def _mapped(frame: FrameRef, *, file_changed: bool, fn_changed: bool,
            mismatch: bool = False) -> MappedFrame:  # fmt: skip
    return MappedFrame(frame, frame.path, None, mismatch, None, None, False, file_changed,
                       fn_changed, None, None)  # fmt: skip


def test_pre_rank_scores_follow_the_feature_table() -> None:
    release = datetime(2026, 11, 1, 12, tzinfo=UTC)
    handler = FrameRef("shop/api.py", "create_order", 40, True)
    culprit = FrameRef("shop/normalize.py", "normalize", 9, True)
    lib = FrameRef("site-packages/db.py", "execute", 3, False)
    fps = [
        FingerprintFrames("fp1", 90, release + timedelta(minutes=2), False, (handler, culprit)),
        FingerprintFrames("fp2", 10, release - timedelta(days=3), True, (lib,)),
    ]
    mapped = {
        ("shop/normalize.py", "normalize"): _mapped(culprit, file_changed=True, fn_changed=True),
        ("shop/api.py", "create_order"): _mapped(handler, file_changed=False, fn_changed=False),
        ("site-packages/db.py", "execute"): _mapped(
            lib, file_changed=False, fn_changed=False, mismatch=True
        ),
    }
    ranked = pre_rank(fps, mapped, release_at=release)
    assert [c.function for c in ranked] == ["normalize", "create_order", "execute"]
    top = ranked[0]
    assert top.features == {"innermost_in_app": 3, "first_seen_after_release": 2,
                            "occurrence_share": 1.8, "file_changed_in_range": 3,
                            "function_changed_in_range": 2}  # fmt: skip
    assert top.score == 11.8
    assert ranked[1].features == {"first_seen_after_release": 2, "occurrence_share": 1.8}
    assert ranked[2].features == {"library_only": -3, "occurrence_share": 0.2,
                                  "revision_mismatch": -2}  # fmt: skip


def test_pre_rank_without_release_or_mapping() -> None:
    frame = FrameRef("a.py", "f", 1, True)
    ranked = pre_rank([FingerprintFrames("fp", 5, datetime.now(UTC), False, (frame,))], {},
                      release_at=None)  # fmt: skip
    assert ranked[0].features == {"innermost_in_app": 3, "occurrence_share": 2.0}
    assert pre_rank([], {}, release_at=None) == []
