"""Battery v2 on the five scenarios v1 refuted wrongly (ADR-0026), without Docker or a model.

Each test builds the scenario's real repository and release history, parses a stack trace of
the shape the scenario's trigger prints, and goes through the production fact, localisation
and battery code. It checks three things:
- v1 refutes the true cause, documenting the baseline;
- v2 does not refute it, with the scenario's deploy history and with none at all;
- genuine contradictions still refute under v2 (negative controls).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from sentinelai.apps.benchmark import (
    Repo,
    Scenario,
    battery_comparison,
    build_repo,
    facts_from_logs,
    load_scenarios,
)
from sentinelai.domain.enums import IncidentClass
from sentinelai.domain.predictions import BATTERY_CLASSES, assess, evaluate
from sentinelai.services.codeintel import CodeIntel
from sentinelai.services.graph import investigate
from sentinelai.services.investigation import (
    HistoryFacts,
    IncidentFacts,
    battery_input,
    localize,
)

SCENARIOS = Path("benchmarks/scenarios")
CODE = (IncidentClass.CODE_DEFECT, IncidentClass.REGRESSION_FROM_RELEASE)

PY_HEAD = "2026-12-15 10:00:00,900 INFO POST /cart 201\n2026-12-15 10:00:01,050 ERROR {route} 500\n"
JS_HEAD = "2026-12-15T10:00:00.900Z INFO GET /ok 200\n2026-12-15T10:00:01.050Z ERROR {route} 500\n"

# A stack trace of the shape each scenario's trigger prints in the sandbox (/work).
LOGS = {
    "PY-02": PY_HEAD.format(route="POST /cart/lines") + "Traceback (most recent call last):\n"
    '  File "/work/app/traffic.py", line 11, in <module>\n    line_total(sku, qty)\n'
    '  File "/work/app/pricing.py", line 6, in line_total\n'
    '    return product["price_cents"] * quantity\n'
    "KeyError: 'price_cents'\n",
    "PY-06": PY_HEAD.format(route="POST /checkout") + "Traceback (most recent call last):\n"
    '  File "/work/app/traffic.py", line 11, in <module>\n    checkout(lines)\n'
    '  File "/work/app/checkout.py", line 8, in checkout\n'
    '    return {"amount_cents": cart.total(), "currency": "EUR"}\n'
    "AttributeError: 'Cart' object has no attribute 'total'\n",
    "PY-05": PY_HEAD.format(route="POST /cart") + "Traceback (most recent call last):\n"
    '  File "/work/app/traffic.py", line 11, in <module>\n    parse_quantity(raw)\n'
    '  File "/work/app/cart.py", line 3, in parse_quantity\n    quantity = int(raw)\n'
    "ValueError: invalid literal for int() with base 10: '2.0'\n",
    "JS-01": JS_HEAD.format(route="GET /labels/:id")
    + "TypeError: Cannot read properties of undefined (reading 'zip')\n"
    "    at shippingLabel (file:///work/src/labels.mjs:5:46)\n"
    "    at file:///work/src/traffic.mjs:5:5\n"
    "    at ModuleJob.run (node:internal/modules/esm/module_job:271:25)\n",
    "JS-04": JS_HEAD.format(route="GET /products") + "TypeError: value.toFixed is not a function\n"
    "    at formatPrice (file:///work/src/format.mjs:2:23)\n"
    "    at file:///work/src/traffic.mjs:6:5\n"
    "    at ModuleJob.run (node:internal/modules/esm/module_job:271:25)\n",
}
CRASH = {
    "PY-02": "line_total",
    "PY-06": "checkout",
    "PY-05": "parse_quantity",
    "JS-01": "shippingLabel",
    "JS-04": "formatPrice",
}
CONTRACT_BREAKS = ("JS-01", "PY-02", "PY-06")  # release renamed something; caller unchanged
LATENT = ("PY-05", "JS-04")  # the bug shipped long ago


def scenario_facts(scenario_id: str, tmp_path: Path) -> tuple[Scenario, Repo, IncidentFacts]:
    (scenario,) = load_scenarios(SCENARIOS, [scenario_id])
    repo = build_repo(scenario, tmp_path)
    facts = facts_from_logs(scenario, LOGS[scenario_id], repo)
    # The log parsed as the real one does: the crash is the innermost in-app frame.
    assert facts.frames[0].frames[-1].function.endswith(CRASH[scenario_id]), facts.frames
    return scenario, repo, facts


def without_deploy_history(facts: IncidentFacts) -> IncidentFacts:
    """A first report: Sentinel was never told about a deploy (no send-deploy)."""
    assert facts.history is not None
    return replace(
        facts,
        releases=tuple(r for r in facts.releases if r.kind not in ("deploy", "rollback")),
        suspected_release=None,
        previous_release=None,
        history=replace(facts.history, deploys_recorded=False),
    )


def battery(scenario: Scenario, repo: Repo, facts: IncidentFacts) -> dict[str, dict[str, Any]]:
    return battery_comparison(scenario, facts, localize(facts, CodeIntel(repo.mirror)))


ALL = (*CONTRACT_BREAKS, *LATENT)


@pytest.mark.parametrize("scenario_id", ALL)
def test_v1_baseline_refuted_the_true_cause(scenario_id: str, tmp_path: Path) -> None:
    scenario, repo, facts = scenario_facts(scenario_id, tmp_path)
    assert facts.history is not None
    assert facts.history.deploys_recorded is True  # the scenario's release history
    assert battery(scenario, repo, facts)["v1"]["truth_level"] == "refuted"


@pytest.mark.parametrize("scenario_id", ALL)
def test_v2_does_not_refute_the_true_cause_with_deploy_history(
    scenario_id: str, tmp_path: Path
) -> None:
    scenario, repo, facts = scenario_facts(scenario_id, tmp_path)
    v2 = battery(scenario, repo, facts)["v2"]
    assert v2["truth_level"] != "refuted", v2["truth_refutations"]


@pytest.mark.parametrize("scenario_id", ALL)
def test_v2_does_not_refute_the_true_cause_without_deploy_history(
    scenario_id: str, tmp_path: Path
) -> None:
    scenario, repo, facts = scenario_facts(scenario_id, tmp_path)
    bare = without_deploy_history(facts)
    v2 = battery(scenario, repo, bare)["v2"]
    assert v2["truth_level"] != "refuted", v2["truth_refutations"]
    assert v2["results"]["release_correlated(primary_fp)"] == "insufficient_data"
    # The absence of deploy data is reported as untested, not hidden.
    if scenario.truth_class == IncidentClass.REGRESSION_FROM_RELEASE:
        assert any("release_correlated" in u for u in v2["truth_untested"])


@pytest.mark.parametrize("scenario_id", ALL)
@pytest.mark.parametrize("history", ["with", "without"])
async def test_deterministic_report_is_not_refuted(
    scenario_id: str, history: str, tmp_path: Path
) -> None:
    _, repo, facts = scenario_facts(scenario_id, tmp_path)
    if history == "without":
        facts = without_deploy_history(facts)
    outcome = await investigate(facts, codeintel=CodeIntel(repo.mirror), model=None)
    report = outcome.report
    assert report.battery_version == 2
    assert report.incident_class in {c.value for c in CODE}
    assert report.evidence_level != "refuted", report.levels


# ---------------------------------------------------------------- negative controls


def outage_log(scenario_id: str) -> str:
    """The same request path, but the innermost frame is a database driver failing to connect."""
    lines = LOGS[scenario_id].rstrip("\n").split("\n")
    if scenario_id.startswith("PY"):
        return "\n".join([
            *lines[:-1],  # drop the original exception line
            '  File "/usr/local/lib/python3.12/site-packages/psycopg/connection.py", line 119, '
            "in connect",
            "    raise last_ex.with_traceback(None)",
            "psycopg.OperationalError: connection failed: Connection refused",
        ]) + "\n"  # fmt: skip
    return "\n".join([
        *lines[:2],  # the request lines; the original exception line is replaced
        "SequelizeConnectionRefusedError: connect ECONNREFUSED 10.0.0.5:5432",
        "    at ConnectionManager.connect "
        "(file:///work/node_modules/sequelize/lib/dialects/postgres/connection-manager.js:184:24)",
        *lines[3:],
    ]) + "\n"  # fmt: skip


@pytest.mark.parametrize("scenario_id", ALL)
def test_control_library_connection_error_refutes_code(scenario_id: str, tmp_path: Path) -> None:
    """Same service and request path, but a connection failure raised inside a library."""
    (scenario,) = load_scenarios(SCENARIOS, [scenario_id])
    repo = build_repo(scenario, tmp_path)
    outage = facts_from_logs(scenario, outage_log(scenario_id), repo)
    assert not outage.frames[0].frames[-1].in_app  # raised in the driver, not the app
    results = evaluate(battery_input(outage, localize(outage, CodeIntel(repo.mirror))), 2)
    assert {r.query: r.result for r in results}["multi_service_errors(connection)"] == "true"
    for cls in CODE:
        rivals = [c for c in BATTERY_CLASSES if c != cls]
        verdict = assess(cls, rivals, results, 2)
        assert verdict.level == "refuted", (cls, verdict)
        assert any("multi_service_errors" in r for r in verdict.refutations)


@pytest.mark.parametrize("scenario_id", ALL)
def test_control_no_recent_deploy_refutes_a_regression_only(
    scenario_id: str, tmp_path: Path
) -> None:
    """Deploy history exists, but nothing was deployed in the 30 min before the error."""
    _, repo, facts = scenario_facts(scenario_id, tmp_path)
    old = facts.first_seen - timedelta(hours=6)
    quiet = replace(
        facts,
        releases=tuple(replace(r, at=old) if r.kind == "deploy" else r for r in facts.releases),
        history=HistoryFacts(True, False, 0, 0),
    )
    results = evaluate(battery_input(quiet, localize(quiet, CodeIntel(repo.mirror))), 2)

    def level(cls: IncidentClass) -> str:
        return assess(cls, [c for c in BATTERY_CLASSES if c != cls], results, 2).level

    assert level(IncidentClass.REGRESSION_FROM_RELEASE) == "refuted"
    assert level(IncidentClass.CODE_DEFECT) != "refuted"
