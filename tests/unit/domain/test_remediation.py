from __future__ import annotations

import pytest

from sentinelai.domain.remediation import (
    FileEdit,
    RemediationError,
    Scope,
    apply_edits,
    changed_line_count,
    check_scope,
    check_test_path,
    signature_matches,
    unified_diff,
)

FILES = {"app/orders.py": "def normalize(note):\n    return note.strip()\n",
         "app/pay.py": "def pay():\n    return 1\n"}  # fmt: skip


def test_test_path_must_be_new_and_inside_tests() -> None:
    assert check_test_path("tests/test_repro.py", "tests/", list(FILES)) == "tests/test_repro.py"
    assert check_test_path("tests\\sub\\t.py", "tests", list(FILES)) == "tests/sub/t.py"
    for bad, why in [("app/test_x.py", "under tests/"), ("../tests/x.py", "unsafe"),
                     ("/etc/x.py", "unsafe"), ("tests/../app/x.py", "under tests/")]:  # fmt: skip
        with pytest.raises(RemediationError, match=why):
            check_test_path(bad, "tests/", list(FILES))
    with pytest.raises(RemediationError, match="already exists"):
        check_test_path("app/orders.py", "", list(FILES))


def test_edits_apply_exactly_once() -> None:
    guard = "    if note is None:\n        return None\n    return note.strip()"
    edit = FileEdit(path="app/orders.py", search="    return note.strip()", replace=guard)
    changed = apply_edits(FILES, [edit])
    assert "if note is None" in changed["app/orders.py"]
    assert "app/pay.py" not in changed
    assert changed_line_count(FILES["app/orders.py"], changed["app/orders.py"]) == 2
    diff = unified_diff(FILES, changed)
    assert diff.startswith("--- a/app/orders.py\n+++ b/app/orders.py")
    assert "+    if note is None:" in diff

    for bad, why in [
        (FileEdit(path="app/orders.py", search="nope", replace="x"), "not found"),
        (FileEdit(path="app/missing.py", search="x", replace="y"), "does not exist"),
        (FileEdit(path="../etc/passwd", search="x", replace="y"), "unsafe"),
    ]:
        with pytest.raises(RemediationError, match=why):
            apply_edits(FILES, [bad])
    twice = {"a.py": "x = 1\nx = 1\n"}
    with pytest.raises(RemediationError, match="found 2 times"):
        apply_edits(twice, [FileEdit(path="a.py", search="x = 1", replace="x = 2")])


def test_scope_limits_files_lines_and_protected_modules() -> None:
    changed = {"app/orders.py": FILES["app/orders.py"] + "x = 1\n" * 5}
    check_scope(FILES, changed, Scope(max_files=1, max_changed_lines=5))
    with pytest.raises(RemediationError, match="changes 5 lines"):
        check_scope(FILES, changed, Scope(max_changed_lines=4))
    two = {**changed, "app/pay.py": "def pay():\n    return 2\n"}
    with pytest.raises(RemediationError, match="touches 2 files"):
        check_scope(FILES, two, Scope(max_files=1))
    with pytest.raises(RemediationError, match="protected"):
        check_scope(FILES, two, Scope(protected=("app/pay.py",)))


def test_signature_matching() -> None:
    out = (
        "E   AttributeError: 'NoneType' object has no attribute 'strip'\n"
        "app/orders.py:2: in normalize"
    )
    assert signature_matches(out, "AttributeError", "normalize")
    assert signature_matches(out, "builtins.AttributeError", None)
    assert not signature_matches(out, "KeyError", "normalize")
    assert not signature_matches(out, "AttributeError", "pay")
    assert not signature_matches(out, "", None)
