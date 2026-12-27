"""``sentinelai code``: read-only code intelligence over local git mirrors (D2 section 7).

Every query is pinned to a revision. Tags, branches and short SHAs are accepted for
convenience and resolved to a full SHA, which every answer reports.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.markup import escape

from sentinelai.adapters.git.mirror import GitMirror, mirror_path
from sentinelai.config.settings import Settings
from sentinelai.domain.codeintel import Bounded, CodeIntelError
from sentinelai.services.codeintel import CodeIntel, Excerpt

code_app = typer.Typer(help="Read-only code intelligence over git mirrors.", no_args_is_help=True)
console = Console(highlight=False, soft_wrap=True)
err_console = Console(stderr=True, highlight=False)

JsonOption = Annotated[bool, typer.Option("--json", help="Machine-readable JSON output.")]
RepoOption = Annotated[
    str | None, typer.Option("--repo", help="Mirror name (default: the only mirror).")
]
RevOption = Annotated[str, typer.Option("--rev", help="Revision: SHA, tag or branch.")]
PathsOption = Annotated[list[str] | None, typer.Option("--path", help="Limit to these paths.")]


def _fail(message: str, code: int = 1) -> typer.Exit:
    err_console.print(f"[red]error:[/red] {escape(message)}")
    return typer.Exit(code)


def mirrors_root() -> Path:
    return Settings().mirrors_dir


def open_mirror(name: str | None) -> GitMirror:
    root = mirrors_root()
    if name is None:
        found = sorted(p.stem for p in root.glob("*.git")) if root.is_dir() else []
        if len(found) != 1:
            hint = f"mirrors: {', '.join(found)}" if found else "run `sentinelai code mirror`"
            raise _fail(f"choose a mirror with --repo ({hint})", 2)
        name = found[0]
    try:
        path = mirror_path(root, name)
        if not path.exists():
            raise _fail(f"no mirror named {name!r} (run `sentinelai code mirror SOURCE`)", 2)
        return GitMirror.open(path)
    except CodeIntelError as exc:
        raise _fail(str(exc), 2) from None


def _emit(payload: dict[str, Any], json_output: bool, text: str) -> None:
    if json_output:
        typer.echo(json.dumps(payload, default=str, indent=2))
    else:
        console.print(escape(text))


def _bounded_note(bounded: Bounded) -> str:
    return f"\n... truncated ({bounded.total_lines} lines in full)" if bounded.truncated else ""


def _excerpt(ex: Excerpt) -> dict[str, Any]:
    return {"revision": ex.revision, "path": ex.path, "start": ex.start, "end": ex.end,
            "file_sha256": ex.file_sha256, "text": ex.content.text,
            "truncated": ex.content.truncated}  # fmt: skip


@code_app.command("mirror")
def code_mirror(
    source: Annotated[str, typer.Argument(help="Git URL or local path of the repository.")],
    name: Annotated[str, typer.Option("--name", help="Mirror name, e.g. the service name.")],
) -> None:
    """Create a bare mirror, or refresh it if it already exists."""
    try:
        path = mirror_path(mirrors_root(), name)
        if path.exists():
            GitMirror.open(path).fetch()
            console.print(f"refreshed mirror {name} ({path})")
        else:
            GitMirror.create(source, path)
            console.print(f"created mirror {name} ({path})")
    except CodeIntelError as exc:
        raise _fail(str(exc)) from None


@code_app.command("mirrors")
def code_mirrors(json_output: JsonOption = False) -> None:
    """List local mirrors."""
    root = mirrors_root()
    names = sorted(p.stem for p in root.glob("*.git")) if root.is_dir() else []
    _emit({"root": str(root), "mirrors": names}, json_output,
          "\n".join(names) if names else f"no mirrors in {root}")  # fmt: skip


def _ci(repo: str | None) -> CodeIntel:
    return CodeIntel(open_mirror(repo))


def _resolve(ci: CodeIntel, rev: str) -> str:
    try:
        return ci.resolve(rev)
    except CodeIntelError as exc:
        raise _fail(str(exc)) from None


@code_app.command("search")
def code_search(
    pattern: Annotated[str, typer.Argument(help="Extended regular expression.")],
    rev: RevOption,
    repo: RepoOption = None,
    paths: PathsOption = None,
    json_output: JsonOption = False,
) -> None:
    """Search file contents at a revision (git grep; no working tree)."""
    ci = _ci(repo)
    sha = _resolve(ci, rev)
    try:
        result = ci.search_text(sha, pattern, paths or [])
    except CodeIntelError as exc:
        raise _fail(str(exc)) from None
    lines = [f"{h.path}:{h.line}: {h.text}" for h in result.hits]
    note = "\n... truncated (more matches)" if result.truncated else ""
    _emit({"revision": sha, "hits": [asdict(h) for h in result.hits],
           "truncated": result.truncated}, json_output,
          ("\n".join(lines) or "no matches") + note)  # fmt: skip


@code_app.command("symbol")
def code_symbol(
    name: Annotated[str, typer.Argument(help="Simple or qualified name.")],
    rev: RevOption,
    repo: RepoOption = None,
    json_output: JsonOption = False,
) -> None:
    """Find definitions (Python) at a revision."""
    ci = _ci(repo)
    sha = _resolve(ci, rev)
    symbols = ci.find_symbol(sha, name)
    lines = [f"{s.path}:{s.start}-{s.end}  {s.kind} {s.qualname}" for s in symbols]
    _emit({"revision": sha, "symbols": [asdict(s) for s in symbols]}, json_output,
          "\n".join(lines) or "no definitions found")  # fmt: skip


@code_app.command("show")
def code_show(
    path: Annotated[str, typer.Argument(help="Repository-relative path.")],
    rev: RevOption,
    repo: RepoOption = None,
    start: Annotated[int, typer.Option(help="First line.")] = 1,
    end: Annotated[int | None, typer.Option(help="Last line.")] = None,
    json_output: JsonOption = False,
) -> None:
    """Print a line range of a file at a revision."""
    ci = _ci(repo)
    sha = _resolve(ci, rev)
    try:
        ex = ci.get_file(sha, path, start, end)
    except CodeIntelError as exc:
        raise _fail(str(exc)) from None
    _emit(_excerpt(ex), json_output, ex.content.text + _bounded_note(ex.content))


@code_app.command("function")
def code_function(
    qualname: Annotated[str, typer.Argument(help="Qualified name, e.g. Service.create.")],
    rev: RevOption,
    repo: RepoOption = None,
    json_output: JsonOption = False,
) -> None:
    """Print one function (Python) at a revision."""
    ci = _ci(repo)
    sha = _resolve(ci, rev)
    try:
        ex = ci.get_function(sha, qualname)
    except CodeIntelError as exc:
        raise _fail(str(exc)) from None
    header = f"{ex.path}:{ex.start}-{ex.end}"
    body = ex.content.text + _bounded_note(ex.content)
    _emit(_excerpt(ex), json_output, f"{header}\n{body}")


@code_app.command("blame")
def code_blame(
    path: Annotated[str, typer.Argument(help="Repository-relative path.")],
    rev: RevOption,
    start: Annotated[int, typer.Option(help="First line.")],
    end: Annotated[int, typer.Option(help="Last line.")],
    repo: RepoOption = None,
    json_output: JsonOption = False,
) -> None:
    """Commit per line at a revision."""
    ci = _ci(repo)
    sha = _resolve(ci, rev)
    try:
        lines = ci.blame(sha, path, start, end)
    except CodeIntelError as exc:
        raise _fail(str(exc)) from None
    text = "\n".join(f"{b.commit[:12]} {b.line:>5}  {b.content}" for b in lines)
    _emit({"revision": sha, "path": path, "lines": [asdict(b) for b in lines]}, json_output,
          text)  # fmt: skip


@code_app.command("log")
def code_log(
    to: Annotated[str, typer.Option("--to", help="Newest revision (inclusive).")],
    since: Annotated[
        str | None, typer.Option("--from", help="Exclusive base revision, e.g. the last release.")
    ] = None,
    repo: RepoOption = None,
    paths: PathsOption = None,
    json_output: JsonOption = False,
) -> None:
    """Commits after --from up to --to (the suspect range between two releases)."""
    ci = _ci(repo)
    head = _resolve(ci, to)
    base = _resolve(ci, since) if since else None
    commits = ci.log(base, head, paths or [])
    text = "\n".join(f"{c.sha[:12]} {c.committed_at:%Y-%m-%d %H:%M} {c.author}: {c.subject}"
                     for c in commits)  # fmt: skip
    _emit({"from": base, "to": head, "commits": [asdict(c) for c in commits]}, json_output,
          text or "no commits")  # fmt: skip


@code_app.command("diff")
def code_diff(
    base: Annotated[str, typer.Argument(help="Old revision.")],
    head: Annotated[str, typer.Argument(help="New revision.")],
    repo: RepoOption = None,
    paths: PathsOption = None,
    json_output: JsonOption = False,
) -> None:
    """Changes between two revisions."""
    ci = _ci(repo)
    a, b = _resolve(ci, base), _resolve(ci, head)
    diff = ci.diff(a, b, paths or [])
    _emit({"from": a, "to": b, "diff": diff.text, "truncated": diff.truncated}, json_output,
          (diff.text or "no changes") + _bounded_note(diff))  # fmt: skip


@code_app.command("archive")
def code_archive(
    rev: RevOption,
    out: Annotated[Path, typer.Option("--out", help="Where to write the tar file.")],
    repo: RepoOption = None,
    json_output: JsonOption = False,
) -> None:
    """Write a tar of a revision and print its SHA-256 (what the sandbox will verify)."""
    ci = _ci(repo)
    sha = _resolve(ci, rev)
    data, digest = ci.archive(sha)
    out.write_bytes(data)
    _emit({"revision": sha, "sha256": digest, "bytes": len(data), "path": str(out)},
          json_output, f"{out}  sha256={digest}  revision={sha}")  # fmt: skip
