"""A tiny in-process SMTP server for tests (EHLO, AUTH PLAIN/LOGIN, MAIL, RCPT, DATA)."""

from __future__ import annotations

import base64
import socketserver
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from email import message_from_bytes, policy
from email.message import EmailMessage


@dataclass
class Mailbox:
    username: str | None = None
    password: str | None = None
    messages: list[EmailMessage] = field(default_factory=list)
    envelopes: list[tuple[str, list[str]]] = field(default_factory=list)


def _handler(box: Mailbox) -> type[socketserver.StreamRequestHandler]:
    class Handler(socketserver.StreamRequestHandler):
        def reply(self, line: str) -> None:
            self.wfile.write((line + "\r\n").encode())

        def handle(self) -> None:  # noqa: PLR0912 - one branch per SMTP verb
            self.reply("220 fake ESMTP")
            sender, rcpts, authed = "", [], box.username is None
            while True:
                raw = self.rfile.readline()
                if not raw:
                    return
                line = raw.decode().strip()
                verb = line.split(" ", 1)[0].upper()
                if verb in ("EHLO", "HELO"):
                    self.wfile.write(b"250-fake\r\n250 AUTH PLAIN LOGIN\r\n")
                elif verb == "AUTH":
                    parts = line.split()
                    if parts[1].upper() == "PLAIN":
                        token = parts[2] if len(parts) > 2 else ""
                        if not token:
                            self.reply("334 ")
                            token = self.rfile.readline().decode().strip()
                        _, user, pw = base64.b64decode(token).decode().split("\x00")
                    else:
                        self.reply("334 VXNlcm5hbWU6")
                        user = base64.b64decode(self.rfile.readline().strip()).decode()
                        self.reply("334 UGFzc3dvcmQ6")
                        pw = base64.b64decode(self.rfile.readline().strip()).decode()
                    authed = (user, pw) == (box.username, box.password)
                    self.reply("235 ok" if authed else "535 authentication failed")
                elif verb == "MAIL":
                    if not authed:
                        self.reply("530 authentication required")
                        continue
                    sender = line.split(":", 1)[1].strip(" <>")
                    self.reply("250 ok")
                elif verb == "RCPT":
                    rcpts.append(line.split(":", 1)[1].strip(" <>"))
                    self.reply("250 ok")
                elif verb == "DATA":
                    self.reply("354 go ahead")
                    data = b""
                    while True:
                        chunk = self.rfile.readline()
                        if chunk in (b".\r\n", b".\n", b""):
                            break
                        data += chunk[1:] if chunk.startswith(b"..") else chunk
                    message = message_from_bytes(data, policy=policy.default)
                    assert isinstance(message, EmailMessage)
                    box.messages.append(message)
                    box.envelopes.append((sender, list(rcpts)))
                    rcpts = []
                    self.reply("250 queued")
                elif verb == "QUIT":
                    self.reply("221 bye")
                    return
                else:
                    self.reply("250 ok")

    return Handler


@contextmanager
def smtp_server(
    username: str | None = None, password: str | None = None
) -> Iterator[tuple[int, Mailbox]]:
    box = Mailbox(username, password)
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _handler(box))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_address[1], box
    finally:
        server.shutdown()
        server.server_close()
