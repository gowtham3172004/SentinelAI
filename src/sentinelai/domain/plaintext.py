"""Turn ordinary log lines into structured records (for `sentinelai ship`).

Most local projects log plain text: ``2026-12-14 10:00:01 ERROR something failed`` followed by
a multi-line stack trace. JSON lines pass through untouched. Plain-text lines become records
with a level, a timestamp (when the line has one) and a message. Multi-line stack traces are
grouped into one record carrying the exception type, message and the full trace:
- Python ``Traceback (most recent call last):``
- Java and Kotlin ``Exception in thread`` / ``at ...``
- Node.js ``Error: ...`` / ``    at ...``
- Go ``panic:``
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from datetime import datetime
from typing import Any

_LEVEL = re.compile(r"\b(CRITICAL|FATAL|ERROR|ERR|WARNING|WARN|INFO|DEBUG|TRACE)\b", re.I)
_LEVELS = {
    "critical": "fatal",
    "fatal": "fatal",
    "error": "error",
    "err": "error",
    "warning": "warn",
    "warn": "warn",
    "info": "info",
    "debug": "debug",
    "trace": "debug",
}
_TIMESTAMP = re.compile(
    r"^\[?(?P<ts>\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?)\]?"
)
_PY_START = "Traceback (most recent call last):"
_PY_EXC = re.compile(
    r"^(?P<type>[A-Za-z_][\w.]*(?:Error|Exception|Exit|Interrupt|Warning|"
    r"Fault|Iteration|Exhausted))(?::\s?(?P<msg>.*))?$"
)
_JVM_EXC = re.compile(
    r"^(?:Exception in thread \"[^\"]*\"\s+)?(?:Caused by:\s+)?"
    r"(?P<type>(?:[a-z]\w*\.)+[A-Z]\w*(?:Exception|Error))(?::\s?(?P<msg>.*))?$"
)
_JS_EXC = re.compile(r"^(?:Uncaught\s+)?(?P<type>[A-Z]\w*Error)(?::\s?(?P<msg>.*))?$")
_FRAME = re.compile(r"^\s+(at\s|File\s\")|^\s+\S+\.go:\d+")


def _level(text: str) -> str:
    match = _LEVEL.search(text[:120])
    return _LEVELS[match.group(1).lower()] if match else "info"


def _timestamp(text: str) -> str | None:
    match = _TIMESTAMP.match(text.strip())
    if not match:
        return None
    raw = match.group("ts").replace(",", ".").replace(" ", "T", 1)
    try:
        return datetime.fromisoformat(raw).isoformat()
    except ValueError:
        return None


def _exception_line(line: str) -> tuple[str, str] | None:
    stripped = line.strip()
    for pattern in (_JVM_EXC, _PY_EXC, _JS_EXC):
        match = pattern.match(stripped)
        if match:
            return match.group("type"), (match.group("msg") or "").strip()
    return None


def _trace_start(text: str) -> str | None:
    """The kind of stack trace this line starts, if any."""
    stripped = text.strip()
    if _PY_START in text:
        return "python"
    if stripped.startswith("panic:"):
        return "go"
    if _exception_line(stripped) and not _LEVEL.search(stripped[:40]):
        return "jvm" if "." in stripped.split(":")[0] else "js"
    return None


class Grouper:
    """Feed lines one at a time; complete records come out as soon as they are known."""

    def __init__(self, service: str | None = None) -> None:
        self._service = service
        self._header: str | None = None  # the plain line that announced a trace
        self._trace: list[str] = []
        self._kind: str | None = None  # python | jvm | js | go

    def feed(self, line: str) -> Iterator[dict[str, Any]]:
        text = line.rstrip("\r\n")
        if not text.strip():
            return
        if self._kind == "pending":
            kind = _trace_start(text)
            if kind is not None and _level(self._header or "") in ("error", "fatal"):
                self._kind, self._trace = kind, [text]  # an error line heading its trace
                return
            yield from self.flush()
        elif self._kind is not None:
            if self._continues(text):
                self._trace.append(text)
                ends = not text.startswith((" ", "\t")) and _exception_line(text) is not None
                if self._kind == "python" and ends:
                    yield from self.flush()  # "Type: message" ends a Python trace
                return
            yield from self.flush()
        stripped = text.strip()
        if stripped.startswith("{"):
            try:
                record = json.loads(stripped)
            except json.JSONDecodeError:
                record = None
            if isinstance(record, dict):
                yield self._with_service(record)
                return
        kind = _trace_start(text)
        if kind is not None:
            self._kind, self._trace = kind, [text]
        else:
            self._header, self._kind = text, "pending"

    def _continues(self, text: str) -> bool:
        if self._kind == "python":
            indented = text.startswith((" ", "\t"))
            chained = text.startswith(("During handling", "The above exception"))
            return indented or chained or _exception_line(text) is not None
        if self._kind in ("jvm", "js"):
            return bool(_FRAME.match(text)) or text.strip().startswith(("Caused by:", "..."))
        if self._kind == "go":
            go_lines = ("\t", "goroutine ", "main.", "created by")
            return text.startswith(go_lines) or bool(_FRAME.match(text)) or "(" in text
        return False

    def flush(self) -> Iterator[dict[str, Any]]:
        header, trace, kind = self._header, self._trace, self._kind
        self._header, self._trace, self._kind = None, [], None
        if trace:
            yield self._trace_record(header, trace, kind or "python")
        elif header is not None:
            record: dict[str, Any] = {"level": _level(header), "message": header.strip()[:4000]}
            stamp = _timestamp(header)
            if stamp:
                record["timestamp"] = stamp
            yield self._with_service(record)

    def _trace_record(self, header: str | None, trace: list[str], kind: str) -> dict[str, Any]:
        if kind == "python":
            exc = next(
                (
                    _exception_line(t)
                    for t in reversed(trace)
                    if not t.startswith((" ", "\t")) and _exception_line(t)
                ),
                None,
            )
        elif kind == "go":
            exc = ("panic", trace[0].strip()[len("panic:") :].strip())
        else:
            exc = _exception_line(trace[0].strip())
        exc_type, exc_message = exc or ("Error", trace[-1].strip())
        record: dict[str, Any] = {
            "level": "error",
            "message": (header.strip() if header else f"{exc_type}: {exc_message}")[:4000],
            "exception.type": exc_type,
            "exception.message": exc_message[:2000],
            "exception.stacktrace": "\n".join(trace)[:32000],
        }
        stamp = _timestamp(header) if header else None
        if stamp:
            record["timestamp"] = stamp
        return self._with_service(record)

    def _with_service(self, record: dict[str, Any]) -> dict[str, Any]:
        if self._service and not any(k in record for k in ("service", "service.name", "svc")):
            record["service"] = self._service
        return record


def parse_lines(lines: Iterable[str], service: str | None = None) -> list[dict[str, Any]]:
    grouper = Grouper(service)
    records: list[dict[str, Any]] = []
    for line in lines:
        records.extend(grouper.feed(line))
    records.extend(grouper.flush())
    return records
