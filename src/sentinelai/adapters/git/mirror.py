"""Read-only access to a bare git mirror (D2 §7.2).

- Files are read from git objects, never from a working tree, so repository hooks, filters
  and checkout machinery never run.
- Every invocation:
  - Ignores system and global git configuration.
  - Disables hooks and fsmonitor.
  - Refuses the ``ext`` transport.
  - Runs with a timeout.
- The mirror's own config file is checked against an allow-list before any command runs. A
  mirror carrying filter, textconv, hook or include settings is rejected, not used (AT-CI-02).
- Repository content is untrusted data: it is returned as text and never executed.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import shutil
import subprocess  # nosec B404 - git is invoked with fixed argument vectors, never a shell
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from sentinelai.adapters.redaction import register_secret
from sentinelai.domain.codeintel import (
    BlameLine,
    CodeIntelError,
    Commit,
    GrepHit,
    require_sha,
    safe_repo_path,
)

DEFAULT_TIMEOUT_S = 30.0
MAX_OUTPUT_BYTES = 64 * 1024 * 1024
PYTHON_GREP_MAX_FILE_BYTES = 2 * 1024 * 1024
_MIRROR_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

# Mirror config keys git writes itself for `clone --mirror`. Anything else is refused.
_ALLOWED_CONFIG = re.compile(
    r"^(core\.(repositoryformatversion|filemode|bare|ignorecase|precomposeunicode|symlinks"
    r"|logallrefupdates)"
    r"|remote\.origin\.(url|fetch|mirror|tagopt)"
    r"|extensions\.objectformat"
    r"|gc\.auto|fetch\.prune|protocol\.version)=",
    re.IGNORECASE,
)


class GitError(CodeIntelError):
    """git failed, timed out, or the mirror is unsafe to use."""


def _git_binary() -> str:
    found = shutil.which("git")
    if found is None:
        raise GitError("git is not installed or not on PATH")
    return found


def _environment() -> dict[str, str]:
    keep = {k: v for k, v in os.environ.items() if k in {"PATH", "SYSTEMROOT", "TEMP", "TMP"}}
    return {
        **keep,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_OPTIONAL_LOCKS": "0",
        "LC_ALL": "C",
        "HOME": os.devnull,
    }


_HARDENING = ("-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false",
              "-c", "protocol.ext.allow=never", "-c", "core.quotePath=false")  # fmt: skip


class GitMirror:
    """One bare mirror. Construct with :meth:`open` (validates) or :meth:`create`."""

    def __init__(self, path: Path, *, timeout_s: float = DEFAULT_TIMEOUT_S) -> None:
        self.path = path
        self._timeout_s = timeout_s
        self._git = _git_binary()
        self._pcre: bool | None = None  # learned on the first search

    # ------------------------------------------------------------------ lifecycle

    @classmethod
    def open(cls, path: Path, *, timeout_s: float = DEFAULT_TIMEOUT_S) -> GitMirror:
        mirror = cls(path, timeout_s=timeout_s)
        mirror.check_config()
        return mirror

    @classmethod
    def create(
        cls, source: str, path: Path, *, timeout_s: float = 600.0, token: str | None = None
    ) -> GitMirror:
        """``git clone --mirror`` with no hook templates.

        The user's credential helpers still apply to the clone, so private repositories work.
        Reads never use them.
        """
        if path.exists():
            raise GitError(f"mirror already exists: {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        if source.startswith("-"):
            raise GitError(f"invalid source: {source!r}")
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", **_token_env(token)}
        args = [_git_binary(), *_HARDENING, "clone", "--mirror", "--quiet", "--template=",
                "--", source, str(path)]  # fmt: skip
        local = Path(source)
        if "://" not in source and local.exists():
            # A local repository the operator chose. Owned by another user is normal for a
            # container mount, and git only honours `safe.directory` from global config, so
            # this clone gets a throwaway global config that trusts exactly this path (local
            # paths need no credential helpers). Reads never need it.
            resolved = local.resolve().as_posix()
            with tempfile.TemporaryDirectory() as scratch:
                trust = Path(scratch) / "gitconfig"
                trust.write_text(
                    f"[safe]\n\tdirectory = {resolved}\n\tdirectory = {resolved}/.git\n",
                    encoding="utf-8",
                )
                _run(args, env={**env, "GIT_CONFIG_GLOBAL": str(trust)}, timeout_s=timeout_s,
                     cwd=None)  # fmt: skip
        else:
            _run(args, env=env, timeout_s=timeout_s, cwd=None)
        return cls.open(path)

    def fetch(self, *, timeout_s: float = 600.0, token: str | None = None) -> None:
        self.check_config()
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", **_token_env(token)}
        _run([self._git, *_HARDENING, "--git-dir", str(self.path), "fetch", "--prune", "--quiet",
              "origin"], env=env, timeout_s=timeout_s, cwd=None)  # fmt: skip

    def check_config(self) -> None:
        config = self.path / "config"
        if not config.is_file() or not (self.path / "objects").is_dir():
            raise GitError(f"not a bare git repository: {self.path}")
        listing = self._raw("config", "--file", str(config), "--list").decode("utf-8", "replace")
        unsafe = [line.split("=", 1)[0] for line in listing.splitlines()
                  if line and not _ALLOWED_CONFIG.match(line)]  # fmt: skip
        if unsafe:
            raise GitError(f"mirror config has settings Sentinel refuses to honour: {unsafe}")

    # ------------------------------------------------------------------ objects

    def resolve(self, rev: str) -> str:
        if rev.startswith("-") or not rev.strip():
            raise GitError(f"invalid revision: {rev!r}")
        out = self._raw("rev-parse", "--verify", "--quiet", "--end-of-options", f"{rev}^{{commit}}")
        return require_sha(out.decode().strip())

    def list_files(self, sha: str) -> list[str]:
        out = self._raw("ls-tree", "-r", "-z", "--name-only", "--full-tree", require_sha(sha))
        return [p for p in out.decode("utf-8", "replace").split("\x00") if p]

    def read_file(self, sha: str, path: str) -> bytes | None:
        spec = f"{require_sha(sha)}:{safe_repo_path(path)}"
        exists = self._run_unchecked("cat-file", "-e", spec)
        if exists.returncode != 0:
            return None
        return self._raw("cat-file", "blob", spec)

    def commit(self, sha: str) -> Commit:
        out = self._raw("show", "-s", "--format=%H%x00%P%x00%an%x00%cI%x00%s", require_sha(sha))
        return _parse_commits(out.decode("utf-8", "replace"))[0]

    def log(self, base: str | None, head: str, paths: tuple[str, ...] = (),
            max_count: int = 200) -> list[Commit]:  # fmt: skip
        """Commits reachable from ``head`` but not from ``base``, newest first."""
        range_spec = f"{require_sha(base)}..{require_sha(head)}" if base else require_sha(head)
        args = ["log", f"--max-count={max_count}", "--format=%H%x00%P%x00%an%x00%cI%x00%s%x1e",
                range_spec, "--", *(safe_repo_path(p) for p in paths)]  # fmt: skip
        return _parse_commits(self._raw(*args).decode("utf-8", "replace"))

    def diff(self, base: str, head: str, paths: tuple[str, ...] = (), *, context: int = 3) -> str:
        out = self._raw("diff", "--no-color", "--no-ext-diff", "--no-textconv", f"-U{context}",
                        require_sha(base), require_sha(head), "--",
                        *(safe_repo_path(p) for p in paths))  # fmt: skip
        return out.decode("utf-8", "replace")

    def blame(self, sha: str, path: str, start: int, end: int) -> list[BlameLine]:
        if start < 1 or end < start:
            raise GitError(f"invalid line range {start}-{end}")
        out = self._raw("blame", "--porcelain", "-L", f"{start},{end}", require_sha(sha), "--",
                        safe_repo_path(path))  # fmt: skip
        return _parse_blame(out.decode("utf-8", "replace"))

    def grep(self, sha: str, pattern: str, paths: tuple[str, ...] = (), *,
             ignore_case: bool = False) -> list[GrepHit]:  # fmt: skip
        """Regex search with Perl-compatible syntax (``\\w``, ``\\d``, ``\\b`` work everywhere).

        Uses ``git grep -P`` when git has PCRE (backtracking-limited). Otherwise (Apple's git,
        for example) the same blobs are scanned with Python's ``re``, so a pattern means the
        same thing on every platform.
        """
        sha = require_sha(sha)
        clean = tuple(safe_repo_path(p) for p in paths)
        if self._pcre is not False:
            args = ["grep", "-n", "-I", "-P", "--no-color", "--full-name", "--no-textconv"]
            if ignore_case:
                args.append("-i")
            args += ["-e", pattern, sha, "--", *clean]
            result = self._run_unchecked(*args)
            if result.returncode == 1:
                self._pcre = True
                return []  # no match
            if result.returncode == 0:
                self._pcre = True
                return _parse_grep(result.stdout, sha)
            message = _stderr(result)
            if "pcre" not in message.lower() and "perl" not in message.lower():
                raise GitError(f"git grep failed: {message}")
            self._pcre = False  # this git has no PCRE support
        return self._grep_python(sha, pattern, clean, ignore_case=ignore_case)

    def _grep_python(self, sha: str, pattern: str, paths: tuple[str, ...], *,
                     ignore_case: bool) -> list[GrepHit]:  # fmt: skip
        try:
            regex = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
        except re.error as exc:
            raise GitError(f"invalid regular expression: {exc}") from None
        files = [
            f
            for f in self.list_files(sha)
            if not paths or any(f == p or f.startswith(p.rstrip("/") + "/") for p in paths)
        ]
        hits: list[GrepHit] = []
        for path, data in self._read_blobs(sha, files):
            if b"\x00" in data[:8192] or len(data) > PYTHON_GREP_MAX_FILE_BYTES:
                continue  # binary or very large: skipped, like `git grep -I`
            for number, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
                if regex.search(line):
                    hits.append(GrepHit(path, number, line))
        return hits

    def _read_blobs(self, sha: str, paths: list[str]) -> list[tuple[str, bytes]]:
        """Read many files at a revision with one ``git cat-file --batch`` process."""
        if not paths:
            return []
        request = "".join(f"{sha}:{p}\n" for p in paths).encode("utf-8")
        try:
            result = subprocess.run(  # noqa: S603  # nosec B603 - fixed argv, no shell
                [self._git, *_HARDENING, "--git-dir", str(self.path), "cat-file", "--batch"],
                input=request, capture_output=True, env=_environment(),
                timeout=self._timeout_s, cwd=self.path, check=False,
            )  # fmt: skip
        except subprocess.TimeoutExpired:
            raise GitError(f"git timed out after {self._timeout_s:.0f}s") from None
        if result.returncode != 0:
            raise GitError(f"git cat-file failed: {_stderr(result)}")
        out, position, blobs = result.stdout, 0, []
        for path in paths:
            end = out.index(b"\n", position)
            header = out[position:end].split()
            position = end + 1
            if len(header) < 3 or header[1] != b"blob":
                continue  # missing or not a blob (e.g. a submodule)
            size = int(header[2])
            blobs.append((path, out[position : position + size]))
            position += size + 1
        return blobs

    def archive(self, sha: str) -> tuple[bytes, str]:
        """``git archive`` tar of a revision and its SHA-256 (stable per revision, AT-CI-04)."""
        data = self._raw("archive", "--format=tar", require_sha(sha))
        return data, hashlib.sha256(data).hexdigest()

    # ------------------------------------------------------------------ plumbing

    def _run_unchecked(self, *args: str) -> subprocess.CompletedProcess[bytes]:
        return _run([self._git, *_HARDENING, "--git-dir", str(self.path), *args],
                    env=_environment(), timeout_s=self._timeout_s, cwd=self.path,
                    check=False)  # fmt: skip

    def _raw(self, *args: str) -> bytes:
        result = self._run_unchecked(*args)
        if result.returncode != 0:
            raise GitError(f"git {args[0]} failed: {_stderr(result)}")
        return result.stdout


def _token_env(token: str | None) -> dict[str, str]:
    """HTTPS token auth through git's environment config: never in argv, URLs or the mirror.

    Works for GitHub (``x-access-token``), GitLab and Bitbucket app passwords and most hosts.
    """
    if not token:
        return {}
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    register_secret(token)
    register_secret(basic)
    return {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.extraHeader",
            "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}"}  # fmt: skip


def mirror_path(root: Path, name: str) -> Path:
    if not _MIRROR_NAME.match(name):
        raise GitError(f"invalid mirror name: {name!r}")
    return root / f"{name}.git"


def _run(args: list[str], *, env: dict[str, str], timeout_s: float, cwd: Path | None,
         check: bool = True) -> subprocess.CompletedProcess[bytes]:  # fmt: skip
    try:
        result = subprocess.run(  # noqa: S603  # nosec B603 - fixed argv, no shell
            args,
            capture_output=True,
            env=env,
            timeout=timeout_s,
            cwd=cwd,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        raise GitError(f"git timed out after {timeout_s:.0f}s") from None
    if len(result.stdout) > MAX_OUTPUT_BYTES:
        raise GitError("git output exceeded the size limit")
    if check and result.returncode != 0:
        raise GitError(f"git failed: {_stderr(result)}")
    return result


def _stderr(result: subprocess.CompletedProcess[bytes]) -> str:
    """git's most useful error line: the first ``fatal:``/``error:`` line, else the last one."""
    lines = [ln.strip() for ln in result.stderr.decode("utf-8", "replace").splitlines()
             if ln.strip()]  # fmt: skip
    if not lines:
        return f"exit {result.returncode}"
    first = next((ln for ln in lines if ln.startswith(("fatal:", "error:"))), lines[-1])
    return first[:300]


def _parse_grep(stdout: bytes, sha: str) -> list[GrepHit]:
    hits: list[GrepHit] = []
    prefix = f"{sha}:"
    for line in stdout.decode("utf-8", "replace").splitlines():
        body = line.removeprefix(prefix)
        path, _, rest = body.partition(":")
        number, _, text = rest.partition(":")
        if number.isdigit():
            hits.append(GrepHit(path, int(number), text))
    return hits


def _parse_commits(text: str) -> list[Commit]:
    commits: list[Commit] = []
    for chunk in text.split("\x1e"):
        record = chunk.strip("\n")
        if not record.strip():
            continue
        sha, parents, author, when, subject = record.split("\x00", 4)
        commits.append(
            Commit(
                sha.strip(),
                tuple(parents.split()),
                author,
                datetime.fromisoformat(when).astimezone(UTC),
                subject.strip(),
            )
        )
    return commits


def _parse_blame(text: str) -> list[BlameLine]:
    lines: list[BlameLine] = []
    authors: dict[str, str] = {}
    current: tuple[str, int] | None = None
    header = re.compile(r"^([0-9a-f]{40}|[0-9a-f]{64}) \d+ (\d+)")
    for raw in text.splitlines():
        match = header.match(raw)
        if match:
            current = (match[1], int(match[2]))
        elif raw.startswith("author ") and current is not None:
            authors[current[0]] = raw[len("author ") :]
        elif raw.startswith("\t") and current is not None:
            sha, number = current
            lines.append(BlameLine(number, sha, authors.get(sha, ""), raw[1:]))
            current = None
    return lines
