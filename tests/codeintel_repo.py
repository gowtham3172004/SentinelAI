"""Builds a small throwaway git repository with two releases, plus its bare mirror."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from sentinelai.adapters.git.mirror import GitMirror

V1 = {
    "app/orders.py": '''"""Orders."""


def normalize(note):
    if note is None:
        return None
    return note.strip()


class Service:
    def create(self, note):
        return normalize(note)
''',
    "app/util.py": "def helper():\n    return 1\n",
    "README.md": "demo\n",
}
V2_ORDERS = '''"""Orders."""


def normalize(note):
    return " ".join(note.strip().split())


class Service:
    def create(self, note):
        return normalize(note)
'''


@dataclass(frozen=True)
class Repo:
    work: Path
    mirror: GitMirror
    v1: str
    v2: str


def git(cwd: Path, *args: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_DATE": "2026-11-01T10:00:00Z",
           "GIT_COMMITTER_DATE": "2026-11-01T10:00:00Z"}  # fmt: skip
    out = subprocess.run(  # noqa: S603
        ["git", "-c", "user.name=Dev", "-c", "user.email=dev@example.invalid",  # noqa: S607
         "-c", "core.autocrlf=false", "-c", "init.defaultBranch=main", *args],
        cwd=cwd, env=env, capture_output=True, text=True, check=True,
    )  # fmt: skip
    return out.stdout.strip()


def build(tmp: Path) -> Repo:
    work = tmp / "work"
    work.mkdir()
    git(work, "init", "-q")
    for path, content in V1.items():
        (work / path).parent.mkdir(parents=True, exist_ok=True)
        (work / path).write_bytes(content.encode())
    git(work, "add", ".")
    git(work, "commit", "-q", "-m", "release 1")
    git(work, "tag", "v1")
    (work / "app/orders.py").write_bytes(V2_ORDERS.encode())
    git(work, "commit", "-q", "-am", "simplify normalize")
    git(work, "tag", "v2")
    v1, v2 = git(work, "rev-parse", "v1"), git(work, "rev-parse", "v2")
    mirror = GitMirror.create(str(work), tmp / "mirrors" / "demo.git")
    return Repo(work, mirror, v1, v2)
