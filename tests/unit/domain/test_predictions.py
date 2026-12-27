from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from sentinelai.domain.enums import IncidentClass as C
from sentinelai.domain.predictions import (
    BATTERY_CLASSES,
    BATTERY_VERSION,
    MIN_LATENCY_SAMPLES,
    QUERIES,
    VERSIONS,
    BatteryInput,
    QueryResult,
    assess,
    evaluate,
    expectation,
    render,
)

T0 = datetime(2026, 12, 15, 12, tzinfo=UTC)


@pytest.mark.parametrize("cause", [C.CODE_DEFECT, C.REGRESSION_FROM_RELEASE])
@pytest.mark.parametrize("downstream", [True, False])
def test_v2_contradictions_when_trace_or_resource_results_are_available(
    cause: C, downstream: bool
) -> None:
    # Lean ingest has neither source. Exercise the assessment boundary directly.
    result = (
        QueryResult("downstream_error_share>=0.5", "true", "6 of 10 requests")
        if downstream
        else QueryResult("precedes(error_onset, resource_onset)", "false", "resource first")
    )
    assert assess(cause, [C.INFRASTRUCTURE], (result,), 2).level == "refuted"


def facts(**overrides: Any) -> BatteryInput:
    base: dict[str, Any] = {
        "first_error": T0, "deploys": [T0 - timedelta(minutes=3)], "config_changes": [],
        "primary_first_seen": T0, "primary_exception": "AttributeError",
        "primary_message": "'NoneType' object has no attribute 'strip'",
        "primary_library_only": False, "top_frame_in_suspect_range": True,
        "changed_paths": ["app/orders.py"], "latency_ratio": None, "has_signals": True,
    }  # fmt: skip
    base.update(overrides)
    return BatteryInput(**base)


def results(version: int = 1, **overrides: Any) -> dict[str, str]:
    return {r.query: r.result for r in evaluate(facts(**overrides), version)}


# --------------------------------------------------------------------------- battery v1
# Kept unchanged: v1 investigations must replay exactly (ADR-0026 §5).


def test_code_regression_battery() -> None:
    r = results()
    assert set(r) == set(QUERIES)
    assert r["release_correlated(primary_fp)"] == "true"
    assert r["in_suspect_range(top_in_app_frame)"] == "true"
    assert r["config_change_precedes(30)"] == "false"
    assert r["multi_service_errors(connection)"] == "false"
    assert r["dependency_diff_nonempty"] == "false"
    assert r["metric_shift(p95_latency, x2)"] == "false"
    assert r["precedes(error_onset, resource_onset)"] == "insufficient_data"
    battery = evaluate(facts(), 1)
    code = assess(C.REGRESSION_FROM_RELEASE, [C.CONFIGURATION, C.INFRASTRUCTURE], battery, 1)
    assert code.level == "supported"
    assert code.refutations == ()
    infra = assess(C.INFRASTRUCTURE, [C.REGRESSION_FROM_RELEASE], battery, 1)
    assert infra.level == "refuted"
    assert any("release_correlated" in r for r in infra.refutations)


def test_outage_and_config_batteries() -> None:
    outage = evaluate(facts(deploys=[T0 - timedelta(days=2)], primary_exception="OperationalError",
                            primary_message="connection refused", primary_library_only=True,
                            top_frame_in_suspect_range=None, changed_paths=None), 1)  # fmt: skip
    assert assess(C.INFRASTRUCTURE, [C.CODE_DEFECT], outage, 1).level == "supported"
    assert assess(C.CODE_DEFECT, [C.INFRASTRUCTURE], outage, 1).level == "refuted"
    config = evaluate(facts(deploys=[], config_changes=[T0 - timedelta(minutes=2)],
                            top_frame_in_suspect_range=None, changed_paths=None), 1)  # fmt: skip
    config_ok = assess(C.CONFIGURATION, [C.CODE_DEFECT, C.INFRASTRUCTURE], config, 1)
    assert config_ok.level == "supported"
    assert assess(C.EXTERNAL_DEPENDENCY, [C.CONFIGURATION], config, 1).level == "refuted"


def test_without_rivals_nothing_discriminates() -> None:
    assert assess(C.REGRESSION_FROM_RELEASE, [], evaluate(facts(), 1), 1).level == "hypothesis"


@pytest.mark.parametrize(
    ("overrides", "query", "expected"),
    [
        ({"changed_paths": ["requirements.txt", "app/x.py"]}, "dependency_diff_nonempty", "true"),
        ({"changed_paths": ["web/package-lock.json"]}, "dependency_diff_nonempty", "true"),
        ({"latency_ratio": 3.0}, "metric_shift(p95_latency, x2)", "true"),
        ({"latency_ratio": None, "has_signals": False}, "metric_shift(p95_latency, x2)",
         "insufficient_data"),
        ({"primary_first_seen": None, "primary_exception": None},
         "release_correlated(primary_fp)", "insufficient_data"),
        ({"deploys": [T0 + timedelta(minutes=5)]}, "release_correlated(primary_fp)", "false"),
    ],
)  # fmt: skip
def test_individual_predicates(overrides: dict[str, Any], query: str, expected: str) -> None:
    assert results(**overrides)[query] == expected


def test_table_and_rendering() -> None:
    assert expectation("in_suspect_range(top_in_app_frame)", C.CODE_DEFECT, 1) == "T"
    assert expectation("in_suspect_range(top_in_app_frame)", C.CONFIGURATION, 1) == "F"
    assert expectation("dependency_diff_nonempty", C.UNKNOWN, 1) == "."
    text = render(evaluate(facts(), 1), 1)
    assert "battery_version 1" in text
    assert "release_correlated(primary_fp): true" in text


# --------------------------------------------------------------------------- battery v2
# ADR-0026: code_defect and regression_from_release are separate; "the crashing code changed"
# is soft for code causes; missing history and too few latency samples are insufficient_data.

CODE_CLASSES = (C.CODE_DEFECT, C.REGRESSION_FROM_RELEASE)
NON_CODE = (C.CONFIGURATION, C.DEPENDENCY_CHANGE, C.EXTERNAL_DEPENDENCY, C.INFRASTRUCTURE)
RIVALS = list(BATTERY_CLASSES)


def v2(**overrides: Any) -> tuple[Any, ...]:
    return evaluate(facts(**overrides), 2)


def level(cls: C, battery: tuple[Any, ...]) -> str:
    return assess(cls, RIVALS, battery, 2).level


def test_v2_is_the_default_and_v1_is_kept() -> None:
    assert BATTERY_VERSION == 2
    assert VERSIONS == (1, 2)
    assert evaluate(facts()) == evaluate(facts(), 2)
    with pytest.raises(ValueError, match="unknown battery version"):
        evaluate(facts(), 3)


@pytest.mark.parametrize(
    ("query", "cls", "v1", "v2"),
    [
        ("release_correlated(primary_fp)", C.CODE_DEFECT, "T", "."),
        ("release_correlated(primary_fp)", C.REGRESSION_FROM_RELEASE, "T", "T"),
        ("in_suspect_range(top_in_app_frame)", C.CODE_DEFECT, "T", "t"),
        ("in_suspect_range(top_in_app_frame)", C.REGRESSION_FROM_RELEASE, "T", "t"),
        ("multi_service_errors(connection)", C.CODE_DEFECT, "F", "F"),
        ("multi_service_errors(connection)", C.REGRESSION_FROM_RELEASE, "F", "F"),
        ("downstream_error_share>=0.5", C.CODE_DEFECT, "F", "F"),
        ("precedes(error_onset, resource_onset)", C.CODE_DEFECT, "T", "T"),
    ],
)
def test_v2_changes_only_the_code_columns(query: str, cls: C, v1: str, v2: str) -> None:
    assert expectation(query, cls, 1) == v1
    assert expectation(query, cls, 2) == v2


def test_v2_non_code_columns_equal_v1() -> None:
    for query in QUERIES:
        for cls in (*NON_CODE, C.RESOURCE_EXHAUSTION, C.PERFORMANCE):
            assert expectation(query, cls, 2) == expectation(query, cls, 1), (query, cls)


def test_v2_rendering_names_the_version_and_columns() -> None:
    text = render(v2(), 2)
    assert text.startswith("battery_version 2")
    assert "code_defect, regression_from_release, configuration" in text
    assert "t = true supports but false does not contradict" in text


# Renamed field: deploy 3 min earlier, the crashing caller did not change (JS-01, PY-02, PY-06).
CONTRACT_BREAK = {"top_frame_in_suspect_range": False, "deploys_recorded": True}
# Latent bug: the only deploy was days ago (PY-05, JS-04).
LATENT = {"deploys": [T0 - timedelta(days=3)], "top_frame_in_suspect_range": None,
          "changed_paths": None, "deploys_recorded": True}  # fmt: skip
# No deploy has ever been recorded (a first report without send-deploy).
NO_HISTORY = {"deploys": [], "deploys_recorded": False, "top_frame_in_suspect_range": None,
              "changed_paths": None}  # fmt: skip


def test_contract_break_is_no_longer_refuted() -> None:
    v1 = evaluate(facts(**CONTRACT_BREAK), 1)
    assert assess(C.REGRESSION_FROM_RELEASE, RIVALS, v1, 1).level == "refuted"
    battery = v2(**CONTRACT_BREAK)
    for cls in CODE_CLASSES:
        assert assess(cls, RIVALS, battery, 2).refutations == (), cls
    # The unchanged frame is not evidence for code either: no confirmation from it.
    regression = assess(C.REGRESSION_FROM_RELEASE, RIVALS, battery, 2)
    assert not any("in_suspect_range" in c for c in regression.confirmations)
    assert any("release_correlated" in c for c in regression.confirmations)


def test_latent_bug_is_a_code_defect_not_a_regression() -> None:
    assert assess(C.CODE_DEFECT, RIVALS, evaluate(facts(**LATENT), 1), 1).level == "refuted"
    battery = v2(**LATENT)
    assert level(C.CODE_DEFECT, battery) != "refuted"
    # Deploy history exists, but no deploy preceded the error: a genuine contradiction.
    regression = assess(C.REGRESSION_FROM_RELEASE, RIVALS, battery, 2)
    assert regression.level == "refuted"
    assert "this service has deploy history" in regression.refutations[0]


def test_without_any_deploy_history_nothing_is_refuted_by_its_absence() -> None:
    r = {q.query: q for q in v2(**NO_HISTORY)}
    assert r["release_correlated(primary_fp)"].result == "insufficient_data"
    assert "ever been recorded" in r["release_correlated(primary_fp)"].detail
    for cls in CODE_CLASSES:
        verdict = assess(cls, RIVALS, v2(**NO_HISTORY), 2)
        assert verdict.level != "refuted", cls
        assert any("release_correlated" in u for u in verdict.untested) == (
            cls == C.REGRESSION_FROM_RELEASE
        )
    # v1 read the same absence as a contradiction.
    assert assess(C.CODE_DEFECT, RIVALS, evaluate(facts(**NO_HISTORY), 1), 1).level == "refuted"


def test_history_outside_the_loaded_window_still_counts() -> None:
    """The deploy list is a 2-hour window; the flag comes from the whole history."""
    r = results(2, deploys=[], deploys_recorded=True)
    assert r["release_correlated(primary_fp)"] == "false"
    r = results(2, deploys=[], deploys_recorded=None)  # unknown: fall back to the list
    assert r["release_correlated(primary_fp)"] == "insufficient_data"
    r = results(2, deploys=[T0 - timedelta(days=9)], deploys_recorded=None)
    assert r["release_correlated(primary_fp)"] == "false"


def test_config_history() -> None:
    assert results(2, config_changes_recorded=False)["config_change_precedes(30)"] == (
        "insufficient_data"
    )
    assert results(2, config_changes_recorded=True)["config_change_precedes(30)"] == "false"
    recent = [T0 - timedelta(minutes=2)]
    assert (
        results(2, config_changes=recent, config_changes_recorded=True)[
            "config_change_precedes(30)"
        ]
        == "true"
    )
    # With history and no recent change, external/infrastructure keep their confirmation.
    outage = v2(primary_exception="OperationalError", primary_message="connection refused",
                primary_library_only=True, top_frame_in_suspect_range=None, changed_paths=None,
                deploys=[T0 - timedelta(days=2)], deploys_recorded=True,
                config_changes_recorded=True)  # fmt: skip
    assert level(C.INFRASTRUCTURE, outage) == "supported"


@pytest.mark.parametrize(
    ("samples", "expected"),
    [
        (None, "insufficient_data"),
        ((0, 0), "insufficient_data"),
        ((MIN_LATENCY_SAMPLES - 1, 500), "insufficient_data"),
        ((500, MIN_LATENCY_SAMPLES - 1), "insufficient_data"),
        ((MIN_LATENCY_SAMPLES, MIN_LATENCY_SAMPLES), "false"),
        ((800, 120), "false"),
    ],
)
def test_latency_needs_enough_samples_in_both_windows(
    samples: tuple[int, int] | None, expected: str
) -> None:
    result = {q.query: q for q in v2(latency_samples=samples)}["metric_shift(p95_latency, x2)"]
    assert result.result == expected
    if expected == "insufficient_data":
        assert f"need {MIN_LATENCY_SAMPLES} in each window" in result.detail


def test_a_fired_latency_signal_decides_regardless_of_counts() -> None:
    r = results(2, latency_ratio=3.0, latency_samples=None)
    assert r["metric_shift(p95_latency, x2)"] == "true"
    r = results(2, latency_ratio=1.5, latency_samples=(0, 0))
    assert r["metric_shift(p95_latency, x2)"] == "false"
    # Performance is refuted only on enough data, never on silence.
    assert level(C.PERFORMANCE, v2(latency_samples=(5, 5))) != "refuted"
    assert level(C.PERFORMANCE, v2(latency_samples=(400, 400))) == "refuted"


# ---- negative controls: genuine contradictions must still refute under v2


def test_library_connection_error_still_refutes_code() -> None:
    battery = v2(primary_exception="ConnectionRefusedError",
                 primary_message="[Errno 111] Connection refused", primary_library_only=True,
                 **CONTRACT_BREAK)  # fmt: skip
    for cls in CODE_CLASSES:
        verdict = assess(cls, RIVALS, battery, 2)
        assert verdict.level == "refuted", cls
        assert any("multi_service_errors" in r for r in verdict.refutations)


def test_changed_crashing_code_still_refutes_non_code_causes() -> None:
    battery = v2(deploys_recorded=True)
    for cls in NON_CODE:
        assert level(cls, battery) == "refuted", cls
    for cls in CODE_CLASSES:
        assert level(cls, battery) == "supported", cls


def test_soft_expectation_never_refutes_and_never_counts_absence() -> None:
    verdict = assess(C.CODE_DEFECT, RIVALS, v2(top_frame_in_suspect_range=False), 2)
    assert not any("in_suspect_range" in x for x in
                   (*verdict.refutations, *verdict.confirmations, *verdict.untested))  # fmt: skip


def test_code_defect_is_not_automatically_supported() -> None:
    """Without discriminating data the level stays 'hypothesis', not 'supported'."""
    battery = v2(primary_exception=None, primary_first_seen=None, **NO_HISTORY)
    verdict = assess(C.CODE_DEFECT, RIVALS, battery, 2)
    assert verdict.level == "hypothesis"
    assert verdict.confirmations == ()
    assert verdict.untested  # what could not be tested is listed, not hidden
