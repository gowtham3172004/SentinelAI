from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from typer.testing import CliRunner

from sentinelai.apps import shipper as shipper_module
from sentinelai.apps.shipper import ShipError, Shipper, source_name, token_from_env_file
from sentinelai.cli.main import app

LOG = (
    "2026-12-14 10:00:01 INFO started\n"
    "2026-12-14 10:00:05 ERROR request failed\n"
    "Traceback (most recent call last):\n"
    '  File "/app/shop/orders.py", line 9, in normalize\n'
    "    return note.strip()\n"
    "AttributeError: 'NoneType' object has no attribute 'strip'\n"
)


class Receiver:
    def __init__(self, statuses: list[int] | None = None) -> None:
        self.statuses = list(statuses or [])
        self.batches: list[tuple[str, str, list[dict[str, Any]]]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        status = self.statuses.pop(0) if self.statuses else 200
        if status == 200:
            records = [json.loads(line) for line in request.content.decode().splitlines()]
            self.batches.append(
                (request.url.params["source"], request.headers["idempotency-key"], records)
            )
            assert request.headers["authorization"] == "Bearer tok"
        return httpx.Response(status, json={"accepted": 1})


def make(receiver: Receiver, service: str | None = "shop") -> Shipper:
    client = httpx.Client(transport=httpx.MockTransport(receiver))
    return Shipper("http://sentinel:8090/", "tok", service=service, client=client)


def test_ships_a_file_once_with_grouped_traces(tmp_path: Path) -> None:
    log = tmp_path / "App Server.log"
    log.write_text(LOG)
    receiver = Receiver()
    sent = make(receiver).ship([log], threading.Event(), follow=False)
    assert sent == 2
    ((source, key, records),) = receiver.batches
    assert source == source_name(log) == "ship-app-server.log"
    assert len(key) == 64
    assert records[1]["exception.type"] == "AttributeError"
    assert records[1]["service"] == "shop"


def test_follow_sends_new_lines_and_survives_truncation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shipper_module, "IDLE_FLUSH_S", 0.0)
    log = tmp_path / "app.log"
    log.write_text("old line before shipping started\n")
    receiver = Receiver()
    ship = make(receiver)
    stop = threading.Event()
    rounds = iter(
        [
            lambda: log.write_text(log.read_text() + "2026-12-14 10:00:01 ERROR first\n"),
            lambda: log.write_text("2026-12-14 10:00:02 WARNING after truncation\n"),
            stop.set,
        ]
    )
    monkeypatch.setattr(stop, "wait", lambda _t=None: (next(rounds)(), stop.is_set())[1])
    ship.ship([log], stop, follow=True, poll_s=0)
    messages = [r["message"] for _s, _k, batch in receiver.batches for r in batch]
    assert not any("old line" in m for m in messages)  # --follow starts at the end
    assert any(m.endswith("ERROR first") for m in messages)
    assert any(m.endswith("after truncation") for m in messages)


def test_retries_keep_the_same_idempotency_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sentinelai.apps.shipper.time.sleep", lambda _s: None)
    log = tmp_path / "app.log"
    log.write_text(LOG)
    receiver = Receiver([503, 502])
    keys: list[str] = []
    original = receiver.__call__

    def spy(request: httpx.Request) -> httpx.Response:
        keys.append(request.headers["idempotency-key"])
        return original(request)

    client = httpx.Client(transport=httpx.MockTransport(spy))
    Shipper("http://s", "tok", client=client).ship([log], threading.Event(), follow=False)
    assert len(keys) == 3
    assert len(set(keys)) == 1
    assert len(receiver.batches) == 1


def test_bad_token_and_missing_file(tmp_path: Path) -> None:
    log = tmp_path / "app.log"
    log.write_text(LOG)
    with pytest.raises(ShipError, match="ingest token"):
        make(Receiver([401])).ship([log], threading.Event(), follow=False)
    with pytest.raises(ShipError, match="does not exist"):
        make(Receiver()).ship([tmp_path / "nope.log"], threading.Event(), follow=False)


def test_token_from_deployment_env_file(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("SENTINELAI_VERSION=0.2.0\nSENTINELAI_INGEST_TOKEN=abc123\n")
    assert token_from_env_file(env) == "abc123"
    assert token_from_env_file(tmp_path / "missing") is None


def test_ship_command_needs_a_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SENTINELAI_INGEST_TOKEN", raising=False)
    log = tmp_path / "app.log"
    log.write_text(LOG)
    result = CliRunner().invoke(app, ["ship", str(log), "--dir", str(tmp_path / "none")])
    assert result.exit_code == 2
    assert "SENTINELAI_INGEST_TOKEN" in result.output


@pytest.mark.parametrize(
    ("args", "expected"),
    [([], "http://127.0.0.1:9123"), (["--url", "http://custom"], "http://custom")],
)
def test_ship_deployment_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str], expected: str
) -> None:
    monkeypatch.delenv("SENTINELAI_URL", raising=False)
    monkeypatch.delenv("SENTINELAI_INGEST_PORT", raising=False)
    (tmp_path / ".env").write_text("SENTINELAI_INGEST_PORT=9123\nSENTINELAI_INGEST_TOKEN=test\n")
    with patch("sentinelai.cli.setup.Shipper") as shipper:
        shipper.return_value.ship.return_value = 1
        result = CliRunner().invoke(app, ["ship", "app.log", "--dir", str(tmp_path), *args])
        assert result.exit_code == 0, result.exception
        assert shipper.call_args.args[0] == expected
