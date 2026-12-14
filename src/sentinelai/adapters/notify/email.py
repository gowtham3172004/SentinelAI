"""Email notifications over SMTP: the full report, evidence and suggested fix.

Configure with environment variables (or ``deploy/.env``):

    SENTINELAI_SMTP_HOST=smtp.example.com
    SENTINELAI_SMTP_PORT=587                  # 587 STARTTLS (default), 465 SSL, 25 none
    SENTINELAI_SMTP_SECURITY=starttls         # starttls | ssl | none
    SENTINELAI_SMTP_USERNAME=alerts@example.com
    SENTINELAI_SMTP_PASSWORD=...              # an app password for Gmail and Microsoft 365
    SENTINELAI_SMTP_FROM=Sentinel AI <alerts@example.com>
    SENTINELAI_SMTP_TO=oncall@example.com, lead@example.com

Each mail has a plain-text part (the Markdown report) and an HTML part. Delivery is retried
through the outbox on temporary failures (connection errors, 4xx SMTP replies).
"""

from __future__ import annotations

import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate, getaddresses, make_msgid
from html import escape
from typing import Any, Literal

import markdown as md
from pydantic import SecretStr

from sentinelai import __version__
from sentinelai.adapters.notify.webhook import DeliveryError
from sentinelai.adapters.redaction import register_secret

Security = Literal["starttls", "ssl", "none"]
STYLE = """
body{font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;color:#1f2328;
max-width:860px;margin:0 auto;padding:16px;line-height:1.5}
h1{font-size:22px;border-bottom:1px solid #d0d7de;padding-bottom:6px}
h2{font-size:17px;margin-top:24px;border-bottom:1px solid #eaeef2;padding-bottom:4px}
table{border-collapse:collapse;margin:8px 0}td,th{border:1px solid #d0d7de;padding:4px 8px;
font-size:13px;text-align:left;vertical-align:top}th{background:#f6f8fa}
pre{background:#f6f8fa;padding:10px;overflow-x:auto;font-size:12px;border-radius:6px}
code{font-family:SFMono-Regular,Consolas,Menlo,monospace;font-size:12px}
.banner{padding:10px 14px;border-radius:6px;margin-bottom:12px;font-weight:600}
.sev1{background:#ffebe9;border:1px solid #ff8182}.sev2{background:#fff1e5;border:1px solid #fb8f44}
.sev3{background:#fff8c5;border:1px solid #d4a72c}.sev4{background:#ddf4ff;border:1px solid #54aeff}
.footer{color:#656d76;font-size:12px;margin-top:28px}
"""


def parse_recipients(value: str) -> list[str]:
    addresses = [addr for _name, addr in getaddresses([value]) if "@" in addr]
    if not addresses:
        raise ValueError("SENTINELAI_SMTP_TO needs at least one email address")
    return addresses


def to_html(markdown_text: str, severity: str | None, headline: str) -> str:
    body = md.markdown(markdown_text, extensions=["tables", "fenced_code", "sane_lists"])
    banner = (
        f'<div class="banner {escape(severity or "")}">{escape(headline)}</div>' if headline else ""
    )
    return (
        f"<!doctype html><html><head><meta charset='utf-8'><style>{STYLE}</style></head>"
        f"<body>{banner}{body}<p class='footer'>Sent by Sentinel AI {__version__}. Sentinel "
        "never changes your code or systems; suggested fixes are for your review.</p>"
        "</body></html>"
    )


class Email:
    def __init__(
        self,
        *,
        host: str,
        port: int,
        sender: str,
        recipients: str,
        security: Security = "starttls",
        username: str | None = None,
        password: SecretStr | None = None,
        timeout_s: float = 20.0,
    ) -> None:
        self._host, self._port, self._security = host, port, security
        self._sender = sender
        self._recipients = parse_recipients(recipients)
        self._username = username
        self._password = password.get_secret_value() if password else None
        if self._password:
            register_secret(self._password)
        self._timeout_s = timeout_s

    @property
    def recipients(self) -> list[str]:
        return list(self._recipients)

    def compose(
        self, subject: str, markdown_text: str, *, severity: str | None = None, headline: str = ""
    ) -> EmailMessage:
        message = EmailMessage()
        message["Subject"] = subject[:250]
        message["From"] = self._sender
        message["To"] = ", ".join(self._recipients)
        message["Date"] = formatdate(localtime=False)
        domain = self._sender.rsplit("@", 1)[-1].strip("> ") or "sentinel.local"
        message["Message-ID"] = make_msgid(domain=domain)
        message["X-Mailer"] = f"Sentinel AI {__version__}"
        message.set_content(markdown_text)
        message.add_alternative(to_html(markdown_text, severity, headline), subtype="html")
        return message

    def send(self, message: EmailMessage) -> None:
        context = ssl.create_default_context()
        try:
            if self._security == "ssl":
                client: smtplib.SMTP = smtplib.SMTP_SSL(
                    self._host, self._port, timeout=self._timeout_s, context=context
                )
            else:
                client = smtplib.SMTP(self._host, self._port, timeout=self._timeout_s)
            with client:
                client.ehlo()
                if self._security == "starttls":
                    client.starttls(context=context)
                    client.ehlo()
                if self._username and self._password:
                    client.login(self._username, self._password)
                client.send_message(message)
        except smtplib.SMTPAuthenticationError:
            raise DeliveryError("SMTP login failed (check username and app password)") from None
        except smtplib.SMTPResponseException as exc:
            raise DeliveryError(f"SMTP server answered {exc.smtp_code}") from None
        except (OSError, smtplib.SMTPException) as exc:
            raise DeliveryError(f"SMTP server unreachable ({type(exc).__name__})") from None


def incident_mail(payload: dict[str, Any]) -> tuple[str, str, str | None, str]:
    """(subject, markdown, severity, headline) for a new incident."""
    pid, sev = payload.get("public_id", "incident"), payload.get("severity")
    title = payload.get("title", "")
    text = (
        f"# {pid}: {title}\n\nSeverity **{sev}**, classified as "
        f"**{payload.get('class_prior', 'unknown')}**. Sentinel is investigating; the full "
        f"report follows in a separate email.\n\nIn the terminal: `sentinelai report {pid}`.\n"
    )
    return f"[Sentinel] {pid} {sev}: {title} (investigating)", text, sev, f"New incident {pid}"


def report_mail(payload: dict[str, Any], report_md: str) -> tuple[str, str, str | None, str]:
    """(subject, markdown, severity, headline) for a finished investigation."""
    pid = payload.get("public_id", "incident")
    cause = payload.get("incident_class", "unknown")
    fix = payload.get("fix_status")
    suffix = {
        "verified": ", verified fix suggested",
        "unverified": ", fix suggested",
        "failed_verification": "",
    }.get(str(fix), "")
    subject = f"[Sentinel] {pid} report: {cause}{suffix} - {payload.get('title', '')}"
    return subject, report_md, payload.get("severity"), f"Investigation report for {pid}"
