"""Increment 4 acceptance (AT-CI-06): from a detected incident to ranked code locations.

The S01 demo regression runs for real (baseline, then the faulty release), its real telemetry
is replayed into Sentinel with deploy events carrying the real git SHAs, and detection opens an
incident. Code intelligence then maps the incident's real stack frames onto the deployed
revision of a mirror of the demo repository. The ground-truth location must rank in the top 3.
Ground truth is read only by this test, never by Sentinel.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from typer.testing import CliRunner

import democtl
from sentinelai.adapters.db.incident_code import load_incident_code
from sentinelai.adapters.db.telemetry_store import PgTelemetryStore
from sentinelai.adapters.git.mirror import GitMirror
from sentinelai.cli.main import app
from sentinelai.services.codeintel import CodeIntel
from tests.db.test_e2e_demo_detection import (
    SCENARIO_TRAFFIC,
    event,
    payment_url,
    run_story,
    settings,
)
from tests.demo.conftest import probe

pytestmark = pytest.mark.db
__all__ = ["payment_url"]  # fixture re-exported for pytest


@pytest.fixture
def tenant(db_url: str) -> Iterator[tuple[str, PgTelemetryStore]]:
    slug = "loc-" + secrets.token_hex(4)
    with psycopg.connect(db_url, autocommit=True) as conn:
        row = conn.execute("INSERT INTO tenants (slug, name) VALUES (%s, 'loc') RETURNING id",
                           (slug,)).fetchone()  # fmt: skip
    assert row is not None
    with psycopg.connect(db_url) as conn:
        yield slug, PgTelemetryStore(conn, row[0], role="r_telemetry")


@pytest.mark.at("AT-CI-06")
def test_s01_incident_localizes_to_the_ground_truth_function(
    tenant: tuple[str, PgTelemetryStore], tmp_path: Path, payment_url: str, db_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    slug, store = tenant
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

    with store.transaction() as tx:
        context = load_incident_code(tx.conn, incident["id"])
    assert context is not None
    assert context.suspected
    assert context.deployed is not None
    assert context.deployed.git_sha == sha
    assert context.previous is not None
    assert context.previous.git_sha == baseline_sha
    assert context.fingerprints
    assert context.fingerprints[0].frames

    mirror = GitMirror.create(str(ws.repo), tmp_path / "data" / "mirrors" / "shop-api.git")
    result = CodeIntel(mirror).localize(sha, baseline_sha, context.fingerprints,
                                        release_at=context.deployed.occurred_at)  # fmt: skip
    truth = democtl.load_scenarios()["S01"].truth
    expected = {(loc["path"], loc["symbol"]) for loc in truth.locations}
    top3 = [(c.resolved_path, c.qualname) for c in result.candidates[:3]]
    assert expected & set(top3), f"ground truth {expected} not in top 3 {top3}"
    assert top3[0] in expected  # the pre-ranker alone already puts it first
    assert [c.sha for c in result.suspect.commits] == [sha]
    best = result.candidates[0]
    assert best.features["file_changed_in_range"] == 3
    assert best.features["function_changed_in_range"] == 2
    mapped = next(m for m in result.frames if m.symbol and m.symbol.qualname == best.qualname)
    assert mapped.blame_commit == sha
    assert mapped.in_suspect_range
    assert not mapped.revision_mismatch

    # The same answer through the CLI, as an operator would run it.
    monkeypatch.setenv("SENTINELAI_DATABASE_URL", db_url)
    monkeypatch.setenv("SENTINELAI_TENANT", slug)
    monkeypatch.setenv("SENTINELAI_DATA_DIR", str(tmp_path / "data"))
    out = CliRunner().invoke(app, ["incidents", "localize", incident["id"], "--json"])
    assert out.exit_code == 0, out.output
    payload = json.loads(out.output)
    first = payload["candidates"][0]
    assert (first["path"], first["qualname"]) in expected
    assert payload["deployed"] == {"version": version, "sha": sha}
    assert payload["previous"]["sha"] == baseline_sha
    human = CliRunner().invoke(app, ["incidents", "localize", incident["id"]])
    assert human.exit_code == 0, human.output
    assert "normalize_customer_note" in human.output
