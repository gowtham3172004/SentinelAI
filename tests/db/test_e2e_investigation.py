"""Increment 5 acceptance: detection -> queued investigation -> report -> notification.

Real demo telemetry (S01 code regression, S33 database outage) is replayed with real deploy
SHAs. The worker claims the job that detection enqueued, freezes an evidence bundle, writes
a report (deterministic here; the model path is covered with a scripted model in the unit
tests) and notifies a local webhook receiver. Ground truth is read only by this test.
"""

from __future__ import annotations

import json
import secrets
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar

import psycopg
import pytest
from pydantic import SecretStr
from typer.testing import CliRunner

import democtl
from sentinelai.adapters.db import investigations as investigation_store
from sentinelai.adapters.db.session import tenant_transaction
from sentinelai.adapters.db.telemetry_store import PgTelemetryStore
from sentinelai.apps.worker import run_worker
from sentinelai.cli.main import app
from sentinelai.config.settings import Settings
from sentinelai.config.target import RepositoryConfig, load_target_config
from tests.db.test_e2e_demo_detection import (
    SCENARIO_TRAFFIC,
    event,
    payment_url,
    run_story,
    settings,
)
from tests.demo.conftest import probe
from tests.smtp_fake import smtp_server

pytestmark = pytest.mark.db
__all__ = ["payment_url"]


class Receiver(BaseHTTPRequestHandler):
    received: ClassVar[list[dict[str, Any]]] = []

    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        Receiver.received.append(json.loads(self.rfile.read(length)))
        self.send_response(204)
        self.end_headers()


@pytest.fixture
def webhook() -> Iterator[str]:
    Receiver.received = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/hook"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def tenant(db_url: str) -> Iterator[tuple[str, Any, PgTelemetryStore]]:
    slug = "inv-" + secrets.token_hex(4)
    with psycopg.connect(db_url, autocommit=True) as conn:
        row = conn.execute("INSERT INTO tenants (slug, name) VALUES (%s, 'inv') RETURNING id",
                           (slug,)).fetchone()  # fmt: skip
    assert row is not None
    with psycopg.connect(db_url) as conn:
        yield slug, row[0], PgTelemetryStore(conn, row[0], role="r_telemetry")


def sentinel_settings(db_url: str, slug: str, tmp_path: Path, hook: str | None,
                      smtp_port: int | None = None) -> Settings:  # fmt: skip
    return Settings(
        database_url=SecretStr(db_url),
        tenant=slug,
        data_dir=tmp_path / "data",
        webhook_url=SecretStr(hook) if hook else None,
        webhook_format="generic",
        smtp_host="127.0.0.1" if smtp_port else None,
        smtp_port=smtp_port or 587,
        smtp_security="none",
        smtp_to="oncall@example.com" if smtp_port else None,
    )


@pytest.mark.at("AT-NOT-01")
def test_s01_worker_investigates_reports_and_notifies(
    tenant: tuple[str, Any, PgTelemetryStore], tmp_path: Path, payment_url: str, db_url: str,
    webhook: str, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    slug, tenant_id, store = tenant
    ws = democtl.Workspace(tmp_path / ".demo")
    democtl.init(ws)
    baseline_sha, baseline = democtl.head(ws)
    requests = SCENARIO_TRAFFIC["S01"]
    healthy = probe(ws.repo, settings(tmp_path, payment_url, service_version=baseline),
                    requests).logs  # fmt: skip
    democtl.inject(ws, "S01")
    sha, version = democtl.head(ws)
    faulty = probe(ws.repo, settings(tmp_path, payment_url, service_version=version,
                                     git_sha=sha), requests).logs  # fmt: skip
    story = run_story(store, healthy, faulty, [
        event("deploy", baseline, 180, git_sha=baseline_sha),
        event("deploy", version, 3, git_sha=sha),
    ])  # fmt: skip
    (incident,) = story["incidents"]
    assert story["jobs"] == 1  # detection queued the investigation

    target = load_target_config(Path("demo/app/sentinel.yaml"))
    repository = RepositoryConfig(name="shop-api", url=str(ws.repo))
    target = target.model_copy(update={"repository": repository})
    with smtp_server() as (smtp_port, mailbox):
        cfg = sentinel_settings(db_url, slug, tmp_path, webhook, smtp_port)
        run_worker(cfg, target, threading.Event(), once=True, poll_s=0.1)

    with psycopg.connect(db_url) as conn:
        conn.execute("SET ROLE r_readonly")
        conn.execute("SELECT set_config('sentinel.tenant_id', %s, false)", (str(tenant_id),))
        row = conn.execute(
            "SELECT v.status, v.outcome, v.mode, v.report, v.bundle_sha256, i.status::text "
            "FROM investigations v JOIN incidents i ON i.id = v.incident_id "
            "WHERE i.public_id = %s", (incident["id"],),
        ).fetchone()  # fmt: skip
    assert row is not None, "the worker did not investigate the incident"
    status, outcome, mode, report, bundle_sha, incident_status = row
    assert (status, mode) == ("completed", "deterministic")
    assert outcome == "root_cause_identified"
    assert incident_status == "awaiting_human"
    truth = democtl.load_scenarios()["S01"].truth
    expected = {f"{loc['path']}:{loc['symbol']}" for loc in truth.locations}
    assert report["candidates"][0]["location"] in expected
    assert report["code_patch_appropriate"] is True
    assert report["bundle_sha256"] == bundle_sha
    assert "Roll back v1.1.0" in report["recommended_action"]
    # Battery v2 (ADR-0026): the release regression is not refuted, and the report says which
    # battery tested it.
    assert report["battery_version"] == 2
    assert report["evidence_level"] != "refuted"
    battery = {r["query"]: r["result"] for r in report["battery"]}
    assert battery["release_correlated(primary_fp)"] == "true"

    # History comes from existence checks over all release events, not the release window:
    # with a 1-minute window neither deploy is loaded, yet deploy history still exists.
    monkeypatch.setattr(investigation_store, "RELEASE_WINDOW", "1 minute")
    with psycopg.connect(db_url) as conn, tenant_transaction(conn, tenant_id, role="r_orch"):
        found = investigation_store.find_incident(conn, incident["id"])
        assert found is not None
        facts = investigation_store.load_facts(conn, found[0])
    assert facts is not None
    assert facts.history is not None
    assert not [r for r in facts.releases if r.kind == "deploy"]
    assert facts.history.deploys_recorded is True
    assert facts.history.config_changes_recorded is False
    assert facts.history.latency_baseline_samples > 0  # demo requests carry durations
    assert facts.history.latency_incident_samples > 0

    # The evidence bundle is frozen: the orchestrator role cannot change it.
    with psycopg.connect(db_url) as conn:
        conn.execute("SET ROLE r_orch")
        conn.execute("SELECT set_config('sentinel.tenant_id', %s, false)", (str(tenant_id),))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("UPDATE investigations SET bundle = '{}'::jsonb")

    mine = [m for m in Receiver.received if m["data"].get("public_id") == incident["id"]]
    assert {m["type"] for m in mine} == {"incident.created", "investigation.completed"}
    done = next(m for m in mine if m["type"] == "investigation.completed")
    assert done["data"]["top_location"] in expected

    # Email: an incident notice, then the full report (text + HTML) with evidence.
    subjects = [" ".join(str(m["Subject"]).split()) for m in mailbox.messages]
    assert any(s.startswith(f"[Sentinel] {incident['id']} sev") for s in subjects)
    report_mail = next(m for m in mailbox.messages if "report:" in str(m["Subject"]))
    html = report_mail.get_body(("html",))
    assert html is not None
    body = html.get_content()
    assert "Root cause" in body
    assert "normalize_customer_note" in body
    assert "<table>" in body  # the evidence index

    monkeypatch.setenv("SENTINELAI_DATABASE_URL", db_url)
    monkeypatch.setenv("SENTINELAI_TENANT", slug)
    shown = CliRunner().invoke(app, ["report", incident["id"], "--markdown"])
    assert shown.exit_code == 0, shown.output
    assert "normalize_customer_note" in shown.output
    assert "## Evidence" in shown.output


@pytest.mark.at("AT-RPT-02")
def test_s33_outage_report_recommends_no_code_change(
    tenant: tuple[str, Any, PgTelemetryStore], tmp_path: Path, payment_url: str, db_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """Through the operator CLI: report before any run, investigate, report, worker --once."""
    slug, _tenant_id, store = tenant
    ws = democtl.Workspace(tmp_path / ".demo")
    democtl.init(ws)
    requests = SCENARIO_TRAFFIC["S33"]
    healthy = probe(ws.repo, settings(tmp_path, payment_url, service_version="v1.0.0"),
                    requests).logs  # fmt: skip
    outage = democtl.load_scenarios()["S33"].scenario.fault.test_database_url
    faulty = probe(ws.repo, settings(tmp_path, payment_url, service_version="v1.0.0",
                                     database_url=outage), requests).logs  # fmt: skip
    story = run_story(store, healthy, faulty, [event("deploy", "v1.0.0", 180)])
    (incident,) = story["incidents"]

    monkeypatch.setenv("SENTINELAI_DATABASE_URL", db_url)
    monkeypatch.setenv("SENTINELAI_TENANT", slug)
    monkeypatch.setenv("SENTINELAI_TARGET_CONFIG", "demo/app/sentinel.yaml")
    runner = CliRunner()
    before = runner.invoke(app, ["report", incident["id"]])
    assert before.exit_code == 1
    assert "no investigation" in before.output
    assert runner.invoke(app, ["report", "INC-999999"]).exit_code == 1

    ran = runner.invoke(app, ["investigate", incident["id"], "--json"])
    assert ran.exit_code == 0, ran.output
    report = json.loads(ran.output)
    assert report["outcome"] == "report_only"
    assert report["code_patch_appropriate"] is False
    assert report["remediation"] == "infra_escalation"
    assert "no code change" in report["recommended_action"]

    stored = runner.invoke(app, ["report", incident["id"], "--json"])
    assert stored.exit_code == 0
    record = json.loads(stored.output)
    assert record["status"] == "completed"
    assert record["mode"] == "deterministic"
    human = runner.invoke(app, ["report", incident["id"]])
    assert human.exit_code == 0
    assert "infra_escalation" in human.output

    again = runner.invoke(app, ["investigate", incident["id"]])  # re-run: a new report
    assert again.exit_code == 0, again.output
    replayed = runner.invoke(app, ["replay", incident["id"]])  # AT-WF-06, from the transcript
    assert replayed.exit_code == 0, replayed.output
    assert "identical" in replayed.output
    assert "prediction battery v2 (as recorded)" in replayed.output
    idle = runner.invoke(app, ["worker", "--once"])
    assert idle.exit_code == 0, idle.output
    assert "worker stopped" in idle.output
