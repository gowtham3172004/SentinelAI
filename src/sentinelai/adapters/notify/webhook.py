"""One outgoing webhook for incident and report notifications (ADR-023: one webhook).

Formats:
- ``slack``: ``{"text": ...}``; also accepted by Mattermost and Rocket.Chat.
- ``discord``: ``{"content": ...}``.
- ``generic``: the event as JSON. ``X-Sentinel-Event-Id`` makes delivery idempotent for the
  receiver. With a secret, ``X-Sentinel-Signature: sha256=HMAC(secret, "<timestamp>.<body>")``
  is added, the same scheme Sentinel accepts for release events.

``auto`` picks the format from the URL. Delivery is at-least-once:
- **5xx, 429 or network errors** raise, so the outbox batch is retried.
- **Other 4xx** are logged and dropped, so one misconfigured receiver cannot block every later
  notification.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from pydantic import SecretStr

from sentinelai import __version__
from sentinelai.adapters.redaction import register_secret

log = logging.getLogger(__name__)
Format = Literal["auto", "slack", "discord", "generic"]
SEVERITY_ICON = {"sev1": "🔴", "sev2": "🟠", "sev3": "🟡", "sev4": "🔵"}


class DeliveryError(RuntimeError):
    """Retryable delivery failure."""


def resolve_format(url: str, fmt: Format) -> Literal["slack", "discord", "generic"]:
    if fmt != "auto":
        return fmt
    host = urlsplit(url).hostname or ""
    if host.endswith("hooks.slack.com"):
        return "slack"
    if host.endswith(("discord.com", "discordapp.com")) and "/api/webhooks/" in url:
        return "discord"
    return "generic"


def message_text(event_type: str, payload: dict[str, Any]) -> str:
    """A short human message for chat formats."""
    incident = payload.get("public_id", "incident")
    if event_type == "incident.created":
        icon = SEVERITY_ICON.get(str(payload.get("severity")), "⚠️")
        cls = payload.get("class_prior", "unknown")
        return (f"{icon} *{incident}* {payload.get('severity', '')}: {payload.get('title', '')}\n"
                f"Classified as {cls}. Investigating now.")  # fmt: skip
    if event_type == "investigation.completed":
        lines = [f"📋 *{incident}* report ready: {payload.get('title', '')}",
                 f"Cause: {payload.get('incident_class')} ({payload.get('outcome')}, "
                 f"{payload.get('mode')})"]  # fmt: skip
        if payload.get("summary"):
            lines.append(str(payload["summary"])[:600])
        if payload.get("top_location"):
            lines.append(f"Most likely code: `{payload['top_location']}`")
        if payload.get("recommended_action"):
            lines.append(f"Next step: {str(payload['recommended_action'])[:400]}")
        lines.append(f"Full report: `sentinelai report {incident}`")
        return "\n".join(lines)
    return f"{event_type}: {json.dumps(payload, default=str)[:500]}"


class Webhook:
    def __init__(self, url: SecretStr, *, secret: SecretStr | None = None, fmt: Format = "auto",
                 client: httpx.Client | None = None, timeout_s: float = 10.0) -> None:  # fmt: skip
        raw = url.get_secret_value()
        parts = urlsplit(raw)
        if parts.scheme != "https" and parts.hostname not in ("localhost", "127.0.0.1"):
            raise ValueError("the webhook URL must use https (plain http only for localhost)")
        register_secret(raw)  # chat webhook URLs are credentials
        self._url = raw
        self._secret = secret.get_secret_value().encode() if secret else None
        self._format = resolve_format(raw, fmt)
        self._client = client or httpx.Client(timeout=timeout_s)

    @property
    def format(self) -> str:
        return self._format

    def send(self, event_id: str, event_type: str, payload: dict[str, Any]) -> bool:
        """Deliver one event. Returns False when the receiver permanently rejected it."""
        if self._format == "slack":
            body: dict[str, Any] = {"text": message_text(event_type, payload)}
        elif self._format == "discord":
            body = {"content": message_text(event_type, payload).replace("*", "**")[:1900]}
        else:
            body = {"id": event_id, "type": event_type, "data": payload,
                    "text": message_text(event_type, payload)}  # fmt: skip
        data = json.dumps(body, default=str, separators=(",", ":")).encode()
        headers = {"Content-Type": "application/json", "User-Agent": f"sentinelai/{__version__}",
                   "X-Sentinel-Event": event_type, "X-Sentinel-Event-Id": event_id}  # fmt: skip
        if self._secret and self._format == "generic":
            stamp = str(int(time.time()))
            digest = hmac.new(self._secret, stamp.encode() + b"." + data, hashlib.sha256)
            headers["X-Sentinel-Timestamp"] = stamp
            headers["X-Sentinel-Signature"] = f"sha256={digest.hexdigest()}"
        try:
            response = self._client.post(self._url, content=data, headers=headers)
        except httpx.HTTPError as exc:
            raise DeliveryError(f"webhook unreachable ({type(exc).__name__})") from None
        if response.status_code == 429 or response.status_code >= 500:
            raise DeliveryError(f"webhook answered HTTP {response.status_code}")
        if response.status_code >= 400:
            log.warning("webhook rejected %s %s with HTTP %s; dropped", event_type, event_id,
                        response.status_code)  # fmt: skip
            return False
        return True
