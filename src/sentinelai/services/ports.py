"""Port interfaces implemented by adapters."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol

from sentinelai.domain.codeintel import BlameLine, Commit, GrepHit
from sentinelai.domain.llm import CompletionRequest, CompletionResult
from sentinelai.domain.remediation import SandboxResult


class LLMProvider(Protocol):
    """One model provider endpoint. Implementations raise ``sentinelai.domain.llm`` errors."""

    @property
    def name(self) -> str: ...

    async def list_models(self) -> list[str]: ...

    async def complete(self, request: CompletionRequest) -> CompletionResult: ...


class GitReader(Protocol):
    """Read-only access to one repository's objects. Every query is pinned to a full SHA."""

    def resolve(self, rev: str) -> str: ...

    def list_files(self, sha: str) -> list[str]: ...

    def read_file(self, sha: str, path: str) -> bytes | None: ...

    def commit(self, sha: str) -> Commit: ...

    def log(
        self, base: str | None, head: str, paths: tuple[str, ...] = (), max_count: int = 200
    ) -> list[Commit]: ...

    def diff(
        self, base: str, head: str, paths: tuple[str, ...] = (), *, context: int = 3
    ) -> str: ...

    def blame(self, sha: str, path: str, start: int, end: int) -> list[BlameLine]: ...

    def grep(
        self, sha: str, pattern: str, paths: tuple[str, ...] = (), *, ignore_case: bool = False
    ) -> list[GrepHit]: ...

    def archive(self, sha: str) -> tuple[bytes, str]: ...


class Sandbox(Protocol):
    """Runs commands against a copy of the code, isolated from the network and the host.

    ``prepare`` builds a reusable environment for a revision (dependencies installed); ``run``
    starts a fresh, network-less container from it with ``files`` written on top.
    """

    def prepare(self, revision: str, archive: bytes, setup: str) -> str: ...

    def run(
        self, environment: str, files: Mapping[str, bytes], command: str, *, timeout_s: float
    ) -> SandboxResult: ...
