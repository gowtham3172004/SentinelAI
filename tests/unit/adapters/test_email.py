from __future__ import annotations

import pytest
from pydantic import SecretStr
from typer.testing import CliRunner

from sentinelai.adapters.notify.email import Email, incident_mail, parse_recipients, report_mail
from sentinelai.adapters.notify.webhook import DeliveryError
from sentinelai.cli.main import app
from tests.smtp_fake import smtp_server

REPORT = """# INC-1000: AttributeError on /orders

## Root cause
normalize() calls strip() on None.

## Suggested fix

```diff
+    if note is None:
+        return None
```

## Evidence

| ID | Kind | Title |
|---|---|---|
| E-1 | incident_summary | INC-1000 |
"""


def mailer(port: int, username: str | None = None, password: SecretStr | None = None) -> Email:
    return Email(
        host="127.0.0.1",
        port=port,
        sender="Sentinel <alerts@example.com>",
        recipients="oncall@example.com, Lead <lead@example.com>",
        security="none",
        username=username,
        password=password,
    )


def test_report_mail_has_text_html_and_all_recipients() -> None:
    with smtp_server("alerts@example.com", "app-password") as (port, box):
        email = mailer(port, username="alerts@example.com", password=SecretStr("app-password"))
        payload = {"public_id": "INC-1000", "incident_class": "regression_from_release",
                   "fix_status": "verified", "title": "AttributeError on /orders",
                   "severity": "sev2"}  # fmt: skip
        subject, text, severity, headline = report_mail(payload, REPORT)
        email.send(email.compose(subject, text, severity=severity, headline=headline))
    (message,) = box.messages
    assert box.envelopes[0][1] == ["oncall@example.com", "lead@example.com"]
    subject = " ".join(str(message["Subject"]).split())
    assert subject.startswith("[Sentinel] INC-1000 report: regression_from_release")
    assert "verified fix suggested" in subject
    plain = message.get_body(("plain",))
    html = message.get_body(("html",))
    assert plain is not None
    assert "## Root cause" in plain.get_content()
    assert html is not None
    content = html.get_content()
    assert "<h2>Root cause</h2>" in content
    assert "<table>" in content
    assert "if note is None" in content
    assert 'class="banner sev2"' in content


def test_incident_mail() -> None:
    payload = {"public_id": "INC-7", "severity": "sev1", "title": "DB down",
               "class_prior": "infrastructure"}  # fmt: skip
    subject, text, severity, _ = incident_mail(payload)
    assert subject == "[Sentinel] INC-7 sev1: DB down (investigating)"
    assert "infrastructure" in text
    assert severity == "sev1"


def test_failures_become_delivery_errors() -> None:
    with smtp_server("alerts@example.com", "right") as (port, _box):
        wrong = mailer(port, username="alerts@example.com", password=SecretStr("wrong"))
        with pytest.raises(DeliveryError, match="login failed"):
            wrong.send(wrong.compose("s", "t"))
    closed = mailer(1)
    with pytest.raises(DeliveryError, match="unreachable"):
        closed.send(closed.compose("s", "t"))


def test_recipients_are_validated() -> None:
    assert parse_recipients("a@x.org, B <b@y.org>") == ["a@x.org", "b@y.org"]
    with pytest.raises(ValueError, match="at least one"):
        parse_recipients("nobody")


def test_notify_test_sends_an_email(monkeypatch: pytest.MonkeyPatch) -> None:
    with smtp_server() as (port, box):
        monkeypatch.delenv("SENTINELAI_WEBHOOK_URL", raising=False)
        monkeypatch.setenv("SENTINELAI_SMTP_HOST", "127.0.0.1")
        monkeypatch.setenv("SENTINELAI_SMTP_PORT", str(port))
        monkeypatch.setenv("SENTINELAI_SMTP_SECURITY", "none")
        monkeypatch.setenv("SENTINELAI_SMTP_TO", "oncall@example.com")
        result = CliRunner().invoke(app, ["notify-test"])
    assert result.exit_code == 0, result.output
    assert "email" in result.output
    assert str(box.messages[0]["Subject"]).strip().startswith("[Sentinel] INC-TEST")
