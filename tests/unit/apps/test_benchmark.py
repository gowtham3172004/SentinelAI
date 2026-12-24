"""The benchmark harness without Docker or a model: scenarios, facts, scoring, results."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from sentinelai.apps.benchmark import (
    Result,
    RunConfig,
    build_repo,
    facts_from_logs,
    load_scenarios,
    summarize,
    write_results,
)
from sentinelai.domain.enums import IncidentClass
from sentinelai.domain.remediation import FileEdit, apply_edits

SCENARIOS = Path("benchmarks/scenarios")


def test_every_scenario_loads_and_is_consistent() -> None:
    scenarios = load_scenarios(SCENARIOS)
    assert len(scenarios) >= 20
    assert len({s.id for s in scenarios}) == len(scenarios)
    languages = Counter(s.language for s in scenarios)
    assert {"python", "go"} <= set(languages)
    assert languages["javascript"] + languages["typescript"] >= 5
    for s in scenarios:
        assert s.truth_class in s.acceptable_classes, s.id
        if s.category == "code":
            assert s.locations, s.id
            assert s.hidden_test is not None, s.id
            assert s.reference_fix, s.id
            faulty = apply_edits(s.files, [FileEdit(**e.model_dump()) for e in s.fault])
            fixed = apply_edits(
                {**s.files, **faulty}, [FileEdit(**e.model_dump()) for e in s.reference_fix]
            )
            assert fixed != faulty, s.id
        else:
            assert s.truth_class not in (
                IncidentClass.CODE_DEFECT,
                IncidentClass.REGRESSION_FROM_RELEASE,
            ), s.id
    assert any(s.category == "configuration" for s in scenarios)
    assert any(s.category == "infrastructure" for s in scenarios)
    assert any(s.latent for s in scenarios if s.category == "code")


PY01_LOG = """2026-12-15 10:00:01,001 INFO POST /orders 201
2026-12-15 10:00:01,050 ERROR POST /orders 500
Traceback (most recent call last):
  File "/work/app/traffic.py", line 13, in <module>
    create_order(customer, items, note)
  File "/work/app/orders.py", line 9, in create_order
    return {"customer": customer, "items": items, "note": normalize_note(note)}
  File "/work/app/orders.py", line 3, in normalize_note
    return " ".join(note.strip().split()) or None
AttributeError: 'NoneType' object has no attribute 'strip'
"""


def test_real_logs_become_facts_with_release_history(tmp_path: Path) -> None:
    (scenario,) = load_scenarios(SCENARIOS, ["PY-01"])
    repo = build_repo(scenario, tmp_path)
    assert repo.deployed != repo.v1
    facts = facts_from_logs(scenario, PY01_LOG, repo)
    assert facts.class_prior == IncidentClass.REGRESSION_FROM_RELEASE
    assert facts.suspected_release is not None
    assert facts.suspected_release.git_sha == repo.deployed
    assert facts.previous_release is not None
    assert facts.previous_release.git_sha == repo.v1
    (fp,) = facts.fingerprints
    assert fp.exception_type == "AttributeError"
    assert facts.frames[0].frames[-1].function == "normalize_note"
    assert facts.frames[0].frames[-1].path == "app/orders.py"


def test_latent_and_config_scenarios_have_no_suspect_release(tmp_path: Path) -> None:
    (latent,) = load_scenarios(SCENARIOS, ["PY-05"])
    repo = build_repo(latent, tmp_path / "a")
    assert repo.deployed == repo.v1  # the bug ships in the only release
    log = (
        "2026-12-15 10:00:01 ERROR POST /cart 500\nTraceback (most recent call last):\n"
        '  File "/work/app/cart.py", line 3, in parse_quantity\n    quantity = int(raw)\n'
        "ValueError: invalid literal for int() with base 10: '2.0'\n"
    )
    facts = facts_from_logs(latent, log, repo)
    assert facts.suspected_release is None
    assert facts.class_prior == IncidentClass.CODE_DEFECT


def test_logs_without_errors_are_rejected(tmp_path: Path) -> None:
    (scenario,) = load_scenarios(SCENARIOS, ["PY-01"])
    repo = build_repo(scenario, tmp_path)
    from sentinelai.apps.benchmark import BenchmarkError  # noqa: PLC0415

    with pytest.raises(BenchmarkError, match="no error"):
        facts_from_logs(scenario, "2026-12-15 10:00:01 INFO all good\n", repo)


def test_summary_and_results_files(tmp_path: Path) -> None:
    results = [
        Result(
            "PY-01",
            "python",
            "code",
            "a",
            mode="llm",
            predicted_class="regression_from_release",
            class_correct=True,
            root_cause_correct=True,
            top1=True,
            top3=True,
            reproduction="reproduced",
            fix_status="verified",
            fix_correct=True,
            hidden_test_valid=True,
            citations_total=10,
            citations_invalid=1,
            model_reports=2,
            model_reports_rejected=1,
            model_calls=4,
            input_tokens=100,
            output_tokens=50,
            seconds=10,
        ),
        Result(
            "PY-09",
            "python",
            "configuration",
            "b",
            mode="deterministic",
            predicted_class="configuration",
            class_correct=True,
            root_cause_correct=True,
            seconds=4,
        ),
        Result("GO-01", "go", "code", "c", status="error", error="boom"),
    ]
    summary = summarize(results, RunConfig("gemini", "m"))
    assert summary["completed"] == 2
    assert summary["root_cause_accuracy"] == "2/2 (100%)"
    assert summary["localization_top1"] == "1/1 (100%)"
    assert summary["citation_validity"] == "9/10 (90.0%)"
    assert summary["model_reports_rejected"] == "1/2"
    assert summary["deterministic_fallbacks"] == 1
    assert summary["errors"] == ["GO-01: boom"]
    json_path, md_path = write_results(results, RunConfig("gemini", "m"), tmp_path)
    data = json.loads(json_path.read_text())
    assert data["meta"]["provider"] == "gemini"
    assert len(data["results"]) == 3
    table = md_path.read_text()
    assert "| PY-01 | python | code | regression_from_release | yes |" in table
    assert "error: boom" in table


def test_results_can_be_reloaded_to_resume_a_run(tmp_path: Path) -> None:
    from sentinelai.apps.benchmark import load_results, result_name  # noqa: PLC0415

    config = RunConfig("gemini", "m/x")
    name = result_name(config)
    assert name.endswith("-gemini-m_x")
    first = [Result("PY-01", "python", "code", "a", class_correct=True)]
    json_path, _ = write_results(first, config, tmp_path, name)
    write_results([*first, Result("GO-01", "go", "code", "b")], config, tmp_path, name)
    reloaded = load_results(json_path)  # the same file, rewritten after every scenario
    assert [r.id for r in reloaded] == ["PY-01", "GO-01"]
    assert reloaded[0].class_correct is True


def _battery(level: str, wrong: int, untested: int = 0) -> dict[str, object]:
    return {"truth_class": "code_defect", "truth_level": level, "truth_refutations": [],
            "truth_confirmations": [], "truth_untested": ["q"] * untested,
            "wrong_refuted": ["infrastructure"] * wrong, "wrong_total": 6,
            "results": {}}  # fmt: skip


def test_battery_comparison_is_summarised_per_version(tmp_path: Path) -> None:
    """ADR-0026: v1 and v2 on the same facts, independent of whether the model run finished."""
    results = [
        Result("PY-05", "python", "code", "a",
               battery={"v1": _battery("refuted", 4), "v2": _battery("hypothesis", 3, 2)}),
        Result("PY-01", "python", "code", "b", status="error", error="rate limited",
               battery={"v1": _battery("supported", 5), "v2": _battery("supported", 5, 1)}),
        Result("GO-01", "go", "code", "c", status="error", error="no trace"),  # never triggered
    ]  # fmt: skip
    summary = summarize(results, RunConfig(None, None))
    assert summary["battery_v1_true_cause_refuted"] == "1/2"
    assert summary["battery_v2_true_cause_refuted"] == "0/2"
    assert summary["battery_v1_true_cause_supported"] == "1/2"
    assert summary["battery_v2_wrong_classes_refuted"] == "8/12 (67%)"
    assert summary["battery_v1_wrong_classes_refuted"] == "9/12 (75%)"
    assert summary["battery_v2_true_cause_untested_predictions"] == "3 across 2 scenarios"
    assert summary["completed"] == 1  # model metrics still count completed runs only
    json_path, md_path = write_results(results, RunConfig(None, None), tmp_path)
    assert "| PY-05 | code_defect | refuted | hypothesis | 4/6 | 3/6 | 2 |" in md_path.read_text()
    from sentinelai.apps.benchmark import load_results  # noqa: PLC0415

    assert load_results(json_path)[0].battery["v2"]["truth_level"] == "hypothesis"
