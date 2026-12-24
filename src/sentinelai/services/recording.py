"""Record and replay an investigation's external calls (AT-WF-03, AT-WF-06).

A transcript holds:
- ``facts``: the exact incident facts the run started from;
- ``model_calls``: for each model call in order, the request hash and the result;
- ``sandbox_calls``: for each sandbox prepare/run in order, the input hash and the result.

**Strict replay** answers every call from the transcript and fails on the first request that
differs. With the same facts and code, the report must come out identical.

**Resume** (lenient replay) answers calls from the transcript while they match, then goes
live for the rest. A retried job therefore never pays twice for model calls it already made,
and never runs the sandbox twice for the same inputs.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

from sentinelai.domain.llm import CompletionRequest, CompletionResult
from sentinelai.domain.remediation import SandboxError, SandboxResult
from sentinelai.services.ports import LLMProvider, Sandbox

TRANSCRIPT_VERSION = 1


class ReplayDivergence(RuntimeError):
    """A strict replay met a call the transcript does not have."""


def _hash(payload: Any) -> str:
    text = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def request_hash(request: CompletionRequest) -> str:
    return _hash(request.model_dump(mode="json"))


@dataclass
class Transcript:
    facts: dict[str, Any] = field(default_factory=dict)
    model_calls: list[dict[str, Any]] = field(default_factory=list)
    sandbox_calls: list[dict[str, Any]] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {
            "version": TRANSCRIPT_VERSION,
            "facts": self.facts,
            "model_calls": self.model_calls,
            "sandbox_calls": self.sandbox_calls,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Transcript:
        if not data:
            return cls()
        if data.get("version") != TRANSCRIPT_VERSION:
            raise ReplayDivergence(f"unsupported transcript version {data.get('version')}")
        return cls(
            dict(data.get("facts") or {}),
            list(data.get("model_calls") or []),
            list(data.get("sandbox_calls") or []),
        )


class RecordingProvider:
    """Wraps a provider; answers from ``replay`` while it matches, records everything."""

    def __init__(
        self,
        inner: LLMProvider | None,
        record: Transcript,
        replay: Transcript | None = None,
        *,
        strict: bool = False,
    ) -> None:
        self._inner = inner
        self._record = record
        self._replay = list(replay.model_calls) if replay else []
        self._strict = strict
        self.replayed = 0
        self.live = 0

    @property
    def name(self) -> str:
        return self._inner.name if self._inner else "replay"

    async def list_models(self) -> list[str]:
        return await self._inner.list_models() if self._inner else []

    async def complete(self, request: CompletionRequest) -> CompletionResult:
        key = request_hash(request)
        if self._replay:
            entry = self._replay[0]
            if entry.get("request") == key:
                self._replay.pop(0)
                result = CompletionResult.model_validate(entry["result"])
                self._record.model_calls.append(entry)
                self.replayed += 1
                return result
            self._replay = []  # diverged: never replay out of order
            if self._strict:
                raise ReplayDivergence("model request differs from the recorded run")
        if self._strict or self._inner is None:
            raise ReplayDivergence("the recorded run has no answer for this model request")
        result = await self._inner.complete(request)
        self._record.model_calls.append({"request": key, "result": result.model_dump(mode="json")})
        self.live += 1
        return result


class RecordingSandbox:
    """Wraps a sandbox the same way (prepare and run calls, in order)."""

    def __init__(
        self,
        inner: Sandbox | None,
        record: Transcript,
        replay: Transcript | None = None,
        *,
        strict: bool = False,
    ) -> None:
        self._inner = inner
        self._record = record
        self._replay = list(replay.sandbox_calls) if replay else []
        self._strict = strict

    def _next(self, key: str) -> dict[str, Any] | None:
        if self._replay and self._replay[0].get("input") == key:
            entry = self._replay.pop(0)
            self._record.sandbox_calls.append(entry)
            return entry
        self._replay = []
        if self._strict or self._inner is None:
            raise ReplayDivergence("the recorded run has no answer for this sandbox call")
        return None

    def prepare(self, revision: str, archive: bytes, setup: str) -> str:
        key = _hash(
            {
                "op": "prepare",
                "revision": revision,
                "setup": setup,
                "archive": hashlib.sha256(archive).hexdigest(),
            }
        )
        entry = self._next(key)
        if entry is not None:
            if "error" in entry:
                raise SandboxError(str(entry["error"]))
            return str(entry["environment"])
        assert self._inner is not None  # noqa: S101 - _next raised otherwise
        try:
            environment = self._inner.prepare(revision, archive, setup)
        except SandboxError as exc:
            self._record.sandbox_calls.append({"input": key, "error": str(exc)})
            raise
        self._record.sandbox_calls.append({"input": key, "environment": environment})
        return environment

    def run(
        self, environment: str, files: Mapping[str, bytes], command: str, *, timeout_s: float
    ) -> SandboxResult:
        key = _hash(
            {
                "op": "run",
                "environment": environment,
                "command": command,
                "files": {p: hashlib.sha256(c).hexdigest() for p, c in sorted(files.items())},
            }
        )
        entry = self._next(key)
        if entry is not None:
            return SandboxResult(**entry["result"])
        assert self._inner is not None  # noqa: S101
        result = self._inner.run(environment, files, command, timeout_s=timeout_s)
        self._record.sandbox_calls.append({"input": key, "result": asdict(result)})
        return result
