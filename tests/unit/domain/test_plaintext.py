from __future__ import annotations

from datetime import UTC, datetime

from sentinelai.domain.plaintext import parse_lines
from sentinelai.domain.telemetry import FieldMapping, SourceDefaults, normalise

LOG = """\
2026-12-14 10:00:01,123 INFO Started server on :8000
2026-12-14 10:00:05 ERROR Unhandled error in POST /orders
Traceback (most recent call last):
  File "/app/shop/api.py", line 40, in create_order
    note = normalize(body.note)
  File "/app/shop/orders/normalize.py", line 9, in normalize_customer_note
    return " ".join(note.strip().split())
AttributeError: 'NoneType' object has no attribute 'strip'
2026-12-14 10:00:06 WARNING slow query 1200ms
Exception in thread "main" java.lang.IllegalStateException: pool exhausted
\tat com.acme.db.Pool.get(Pool.java:42)
Caused by: java.net.ConnectException: refused
\tat java.base/sun.nio.ch.Net.connect(Net.java:579)
TypeError: Cannot read properties of undefined (reading 'id')
    at handler (/srv/app/src/routes/orders.js:12:20)
{"level": "error", "message": "already json", "service": "billing"}
panic: runtime error: index out of range [3] with length 2
goroutine 1 [running]:
main.main()
\t/src/main.go:8 +0x1d

just a line
"""


def test_plain_text_logs_become_structured_records() -> None:
    records = parse_lines(LOG.splitlines(), service="shop")
    assert [r["level"] for r in records] == ["info", "error", "warn", "error", "error", "error",
                                             "error", "info"]  # fmt: skip
    started, python, warning, java, node, as_json, go, plain = records
    assert started["timestamp"] == "2026-12-14T10:00:01.123000"
    assert python["message"] == "2026-12-14 10:00:05 ERROR Unhandled error in POST /orders"
    assert python["exception.type"] == "AttributeError"
    assert "normalize_customer_note" in python["exception.stacktrace"]
    assert warning["message"].endswith("slow query 1200ms")
    assert "exception.type" not in warning  # the next trace is not the warning's
    assert java["exception.type"] == "java.lang.IllegalStateException"
    assert "Caused by: java.net.ConnectException" in java["exception.stacktrace"]
    assert node["exception.type"] == "TypeError"
    assert "orders.js:12:20" in node["exception.stacktrace"]
    assert as_json == {"level": "error", "message": "already json", "service": "billing"}
    assert go["exception.type"] == "panic"
    assert "main.go:8" in go["exception.stacktrace"]
    assert plain == {"level": "info", "message": "just a line", "service": "shop"}


def test_records_normalise_and_fingerprint_like_structured_logs() -> None:
    (record,) = [r for r in parse_lines(LOG.splitlines(), service="shop")
                 if r.get("exception.type") == "AttributeError"]  # fmt: skip
    defaults = SourceDefaults(source_roots=("shop/",), app_roots=("/app",))
    normalised = normalise(record, mapping=FieldMapping(), defaults=defaults,
                           received=datetime(2026, 12, 14, tzinfo=UTC))  # fmt: skip
    assert normalised.service == "shop"
    assert normalised.exception_type == "AttributeError"
    assert normalised.frames[-1].function == "normalize_customer_note"
    assert normalised.frames[-1].path == "shop/orders/normalize.py"
    assert normalised.fingerprint is not None
