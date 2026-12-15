from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from sentinelai.domain.enums import IncidentClass as C
from sentinelai.domain.predictions import (
    QUERIES,
    BatteryInput,
    assess,
    evaluate,
    expectation,
    render,
)

T0 = datetime(2026, 12, 15, 12, tzinfo=UTC)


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


def results(**overrides: Any) -> dict[str, str]:
    return {r.query: r.result for r in evaluate(facts(**overrides))}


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
    battery = evaluate(facts())
    code = assess(C.REGRESSION_FROM_RELEASE, [C.CONFIGURATION, C.INFRASTRUCTURE], battery)
    assert code.level == "supported"
    assert code.refutations == ()
    infra = assess(C.INFRASTRUCTURE, [C.REGRESSION_FROM_RELEASE], battery)
    assert infra.level == "refuted"
    assert any("release_correlated" in r for r in infra.refutations)


def test_outage_and_config_batteries() -> None:
    outage = evaluate(facts(deploys=[T0 - timedelta(days=2)], primary_exception="OperationalError",
                            primary_message="connection refused", primary_library_only=True,
                            top_frame_in_suspect_range=None, changed_paths=None))  # fmt: skip
    assert assess(C.INFRASTRUCTURE, [C.CODE_DEFECT], outage).level == "supported"
    assert assess(C.CODE_DEFECT, [C.INFRASTRUCTURE], outage).level == "refuted"
    config = evaluate(facts(deploys=[], config_changes=[T0 - timedelta(minutes=2)],
                            top_frame_in_suspect_range=None, changed_paths=None))  # fmt: skip
    assert assess(C.CONFIGURATION, [C.CODE_DEFECT, C.INFRASTRUCTURE], config).level == "supported"
    assert assess(C.EXTERNAL_DEPENDENCY, [C.CONFIGURATION], config).level == "refuted"


def test_without_rivals_nothing_discriminates() -> None:
    assert assess(C.REGRESSION_FROM_RELEASE, [], evaluate(facts())).level == "hypothesis"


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
    assert expectation("in_suspect_range(top_in_app_frame)", C.CODE_DEFECT) == "T"
    assert expectation("in_suspect_range(top_in_app_frame)", C.CONFIGURATION) == "F"
    assert expectation("dependency_diff_nonempty", C.UNKNOWN) == "."
    text = render(evaluate(facts()))
    assert "battery_version 1" in text
    assert "release_correlated(primary_fp): true" in text
