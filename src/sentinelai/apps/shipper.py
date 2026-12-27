"""`sentinelai ship`: send a log file (plain text or JSON) to Sentinel's ingest API.

The simplest way to connect a local project: keep logging to a file, run `sentinelai ship
app.log --follow`.

- Plain-text lines and multi-line stack traces become structured records
  (``domain.plaintext``).
- Records go out in batches with an idempotency key, so a retried batch is never counted
  twice.
- Rotation and truncation are handled (the file shrank, or a new file replaced it).
- If Sentinel is unreachable, the batch is kept and retried with backoff; no line is
  dropped.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from sentinelai import __version__
from sentinelai.domain.plaintext import Grouper

MAX_BATCH = 500
IDLE_FLUSH_S = 2.0


class ShipError(RuntimeError):
    pass


@dataclass
class _File:
    path: Path
    position: int = 0
    identity: tuple[int, int] | None = None  # (device, inode) to notice rotation
    grouper: Grouper = field(default_factory=Grouper)
    pending: str = ""  # a partial last line
    last_data: float = 0.0


def source_name(path: Path) -> str:
    slug = re.sub(r"[^a-z0-9._-]+", "-", path.name.lower()).strip("-") or "file"
    return f"ship-{slug}"[:64]


class Shipper:
    def __init__(
        self,
        url: str,
        token: str,
        *,
        service: str | None = None,
        client: httpx.Client | None = None,
        on_sent: Callable[[str, int], None] | None = None,
    ) -> None:
        self._endpoint = url.rstrip("/") + "/v1/ingest/logs"
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/x-ndjson",
            "User-Agent": f"sentinelai-ship/{__version__}",
        }
        self._service = service
        self._client = client or httpx.Client(timeout=15)
        self._on_sent = on_sent

    def send(self, source: str, records: list[dict[str, Any]], key: str) -> None:
        """POST one batch (raises ShipError on failure; the caller retries the same batch)."""
        body = "\n".join(json.dumps(r, default=str, separators=(",", ":")) for r in records)
        try:
            response = self._client.post(
                self._endpoint,
                params={"source": source},
                content=body.encode(),
                headers={**self._headers, "Idempotency-Key": key},
            )
        except httpx.HTTPError as exc:
            raise ShipError(
                f"Sentinel unreachable at {self._endpoint} ({type(exc).__name__})"
            ) from None
        if response.status_code == 401:
            raise ShipError("Sentinel rejected the ingest token (SENTINELAI_INGEST_TOKEN)")
        if response.status_code >= 400:
            raise ShipError(f"Sentinel answered HTTP {response.status_code}: {response.text[:200]}")
        if self._on_sent:
            self._on_sent(source, len(records))

    def ship(
        self,
        paths: list[Path],
        stop: threading.Event,
        *,
        follow: bool,
        from_start: bool = False,
        poll_s: float = 1.0,
    ) -> int:
        """Send the files; with ``follow``, keep sending new lines until ``stop``."""
        files = [_File(p, grouper=Grouper(self._service)) for p in paths]
        for f in files:
            if not f.path.exists() and not follow:
                raise ShipError(f"{f.path} does not exist")
            if f.path.exists():
                stat = f.path.stat()
                f.identity = (stat.st_dev, stat.st_ino)
                f.position = 0 if (from_start or not follow) else stat.st_size
        sent = 0
        while True:
            for f in files:
                sent += self._drain(f, final=not follow)
            if not follow or stop.wait(poll_s):
                break
        for f in files:  # flush anything still grouped (a trace at the very end)
            sent += self._drain(f, final=True)
        return sent

    def _drain(self, f: _File, *, final: bool) -> int:
        records: list[dict[str, Any]] = []
        start = f.position
        data = self._read(f)
        if data:
            f.last_data = time.monotonic()
            text = f.pending + data.decode("utf-8", "replace")
            lines = text.split("\n")
            f.pending = lines.pop()  # incomplete last line waits for its newline
            for line in lines:
                records.extend(f.grouper.feed(line))
        idle = time.monotonic() - f.last_data > IDLE_FLUSH_S
        if final or idle:
            if f.pending and (final or idle):
                records.extend(f.grouper.feed(f.pending))
                f.pending = ""
            records.extend(f.grouper.flush())
        sent = 0
        for offset in range(0, len(records), MAX_BATCH):
            batch = records[offset : offset + MAX_BATCH]
            key = hashlib.sha256(
                f"{f.path}:{f.identity}:{start}:{f.position}:{offset}:{len(batch)}".encode()
            ).hexdigest()
            self._send_with_retry(source_name(f.path), batch, key)
            sent += len(batch)
        return sent

    def _read(self, f: _File) -> bytes:
        try:
            stat = f.path.stat()
        except FileNotFoundError:
            return b""
        identity = (stat.st_dev, stat.st_ino)
        if f.identity is not None and identity != f.identity and os.name != "nt":
            f.position = 0  # rotated: a new file took the name
        f.identity = identity
        if stat.st_size < f.position:
            f.position = 0  # truncated
        if stat.st_size == f.position:
            return b""
        with f.path.open("rb") as handle:
            handle.seek(f.position)
            data = handle.read(8 * 1024 * 1024)
        f.position += len(data)
        return data

    def _send_with_retry(self, source: str, batch: list[dict[str, Any]], key: str) -> None:
        delay = 1.0
        for attempt in range(8):
            try:
                self.send(source, batch, key)
                return
            except ShipError as exc:
                if "rejected the ingest token" in str(exc) or attempt == 7:
                    raise
                time.sleep(delay)
                delay = min(delay * 2, 30.0)


def token_from_env_file(path: Path) -> str | None:
    """Read SENTINELAI_INGEST_TOKEN from a deployment env file (sentinel-deploy/.env)."""
    if not path.is_file():
        return None
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("SENTINELAI_INGEST_TOKEN="):
            return line.split("=", 1)[1].strip() or None
    return None
