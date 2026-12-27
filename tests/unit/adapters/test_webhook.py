from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from sentinelai.adapters.notify.webhook import DeliveryError, Webhook, resolve_format

CREATED = {"public_id": "INC-1", "severity": "sev2", "title": "Errors on /orders",
           "class_prior": "regression_from_release"}  # fmt: skip
REPORT = {"public_id": "INC-1", "title": "Errors on /orders", "incident_class": "configuration",
          "outcome": "report_only", "mode": "llm", "summary": "Timeout set too low.",
          "recommended_action": "Revert PAYMENT_TIMEOUT.", "top_location": None}  # fmt: skip


def hook(handler: Any, url: str = "https://example.com/hook", **kw: Any) -> Webhook:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return Webhook(SecretStr(url), client=client, **kw)


@pytest.mark.parametrize(
    ("url", "expected"),
    [("https://hooks.slack.com/services/T/B/x", "slack"),
     ("https://discord.com/api/webhooks/1/abc", "discord"),
     ("https://alerts.example.com/sentinel", "generic")],
)  # fmt: skip
def test_format_detection(url: str, expected: str) -> None:
    assert resolve_format(url, "auto") == expected
    assert resolve_format(url, "generic") == "generic"


def test_slack_message() -> None:
    seen: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(json.loads(req.content))
        return httpx.Response(200)

    w = hook(handler, "https://hooks.slack.com/services/T/B/x")
    assert w.send("e1", "incident.created", CREATED)
    assert w.send("e2", "investigation.completed", REPORT)
    assert "*INC-1* sev2: Errors on /orders" in seen[0]["text"]
    assert "Next step: Revert PAYMENT_TIMEOUT." in seen[1]["text"]
    assert "sentinelai report INC-1" in seen[1]["text"]


def test_generic_webhook_is_signed_and_idempotent() -> None:
    captured: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured["headers"] = dict(req.headers)
        captured["body"] = req.content
        return httpx.Response(204)

    w = hook(handler, secret=SecretStr("s3cret"))
    assert w.send("evt-9", "investigation.completed", REPORT)
    headers, body = captured["headers"], captured["body"]
    assert headers["x-sentinel-event-id"] == "evt-9"
    expected = hmac.new(b"s3cret", headers["x-sentinel-timestamp"].encode() + b"." + body,
                        hashlib.sha256).hexdigest()  # fmt: skip
    assert headers["x-sentinel-signature"] == f"sha256={expected}"
    payload = json.loads(body)
    assert payload["type"] == "investigation.completed"
    assert payload["data"]["incident_class"] == "configuration"


def test_discord_uses_content() -> None:
    seen: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(json.loads(req.content))
        return httpx.Response(204)

    w = hook(handler, "https://discord.com/api/webhooks/1/abc")
    w.send("e", "incident.created", CREATED)
    assert "**INC-1**" in seen[0]["content"]


def test_retryable_failures_raise_and_rejections_are_dropped() -> None:
    for status in (429, 500, 503):
        with pytest.raises(DeliveryError):
            hook(lambda _r, s=status: httpx.Response(s)).send("e", "incident.created", CREATED)
    assert hook(lambda _r: httpx.Response(404)).send("e", "incident.created", CREATED) is False

    def down(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with pytest.raises(DeliveryError, match="unreachable"):
        hook(down).send("e", "incident.created", CREATED)


def test_plain_http_is_refused_except_localhost() -> None:
    with pytest.raises(ValueError, match="https"):
        Webhook(SecretStr("http://example.com/hook"))
    Webhook(SecretStr("http://127.0.0.1:9999/hook"))


def test_notify_test_command_reports_problems(monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner  # noqa: PLC0415

    from sentinelai.cli.main import app  # noqa: PLC0415

    runner = CliRunner()
    monkeypatch.delenv("SENTINELAI_WEBHOOK_URL", raising=False)
    missing = runner.invoke(app, ["notify-test"])
    assert missing.exit_code == 2
    assert "SENTINELAI_WEBHOOK_URL" in missing.output
    monkeypatch.setenv("SENTINELAI_WEBHOOK_URL", "http://example.com/hook")
    insecure = runner.invoke(app, ["notify-test"])
    assert insecure.exit_code == 2
    assert "https" in insecure.output
    monkeypatch.setenv("SENTINELAI_WEBHOOK_URL", "http://127.0.0.1:9/hook")  # nothing listens
    unreachable = runner.invoke(app, ["notify-test"])
    assert unreachable.exit_code == 1
    assert "unreachable" in unreachable.output
