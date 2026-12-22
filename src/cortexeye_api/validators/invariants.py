"""Invariant checks for KPI data responses."""

from __future__ import annotations

import math
from typing import Any

from ..results import CheckResult
from .contract import is_finite_number

EXACT_TOLERANCE = 1e-9
CONSISTENCY_REL_TOL = 1e-6
CONSISTENCY_ABS_TOL = 1e-6
CHART_REFERENCE_ABS_TOL = 0.06


def numbers_match(left: Any, right: Any, *, rel_tol: float, abs_tol: float) -> bool:
    """Compare two KPI values: finite numbers by tolerance, anything else by equality."""
    if is_finite_number(left) and is_finite_number(right):
        return math.isclose(float(left), float(right), rel_tol=rel_tol, abs_tol=abs_tol)
    return left == right


def mappings_match(left: dict[str, Any], right: dict[str, Any], *, rel_tol: float = EXACT_TOLERANCE) -> bool:
    if set(left) != set(right):
        return False
    return all(
        numbers_match(value, right.get(key), rel_tol=rel_tol, abs_tol=EXACT_TOLERANCE)
        for key, value in left.items()
    )


def _compare_period_check(
    period: str,
    period_values: Any,
    timeline_keys: list[str],
    nullable: set[str],
) -> CheckResult:
    if not isinstance(period_values, dict) or not period_values:
        return CheckResult(f"compare_period[{period}]", "fail", "period values missing or empty")
    if sorted(period_values) != timeline_keys:
        missing_keys = [key for key in timeline_keys if key not in period_values]
        extra_keys = [key for key in period_values if key not in timeline_keys]
        return CheckResult(
            f"compare_period[{period}]",
            "fail",
            f"KPI set mismatch missing={missing_keys[:5]} extra={extra_keys[:5]}",
        )
    invalid = [
        f"{key}={period_values[key]!r}"
        for key in timeline_keys
        if period_values[key] is not None and not is_finite_number(period_values[key])
    ]
    if invalid:
        return CheckResult(
            f"compare_period[{period}]_numeric",
            "fail",
            f"non-numeric/non-finite: {', '.join(invalid[:10])}",
        )
    null_count = sum(1 for key in timeline_keys if period_values[key] is None)
    if null_count and period not in nullable:
        return CheckResult(
            f"compare_period[{period}]_numeric",
            "warn",
            f"{len(timeline_keys) - null_count} numeric, {null_count} null (sparse data)",
        )
    detail = (
        f"{len(timeline_keys) - null_count} numeric, {null_count} null"
        if null_count
        else f"{len(timeline_keys)} finite numeric values"
    )
    return CheckResult(f"compare_period[{period}]_numeric", "pass", detail)


def _compare_timeline_check(
    row: dict[str, Any],
    compare_periods: list[str],
    compare_timelines: dict[str, Any],
) -> CheckResult:
    compare_timeline = row.get("compare_timeline")
    if not isinstance(compare_timeline, dict):
        return CheckResult("compare_timeline_matches_period", "fail", "compare_timeline missing")
    matched_period = next(
        (
            period
            for period in compare_periods
            if isinstance(compare_timelines.get(period), dict)
            and mappings_match(compare_timeline, compare_timelines[period])
        ),
        None,
    )
    if matched_period is None:
        return CheckResult(
            "compare_timeline_matches_period",
            "fail",
            "compare_timeline differs from every compare_timelines period",
        )
    return CheckResult(
        "compare_timeline_matches_period",
        "pass",
        f"matches compare_timelines.{matched_period}",
    )


def check_compare_periods(
    row: dict[str, Any],
    compare_periods: list[str],
    *,
    nullable_periods: set[str] | None = None,
) -> list[CheckResult]:
    nullable = nullable_periods or set()
    if not compare_periods:
        return [CheckResult("compare_periods_present", "pass", "no compare periods configured")]
    compare_timelines = row.get("compare_timelines")
    if not isinstance(compare_timelines, dict):
        return [CheckResult("compare_periods_present", "fail", "compare_timelines missing")]

    timeline = row.get("timeline") if isinstance(row.get("timeline"), dict) else {}
    timeline_keys = sorted(timeline)
    missing = [period for period in compare_periods if period not in compare_timelines]
    checks = [
        CheckResult(
            "compare_periods_present",
            "fail" if missing else "pass",
            f"missing periods: {', '.join(missing)}"
            if missing
            else f"periods={','.join(compare_periods)}",
        )
    ]
    for period in compare_periods:
        if period in compare_timelines:
            checks.append(
                _compare_period_check(period, compare_timelines[period], timeline_keys, nullable)
            )
    checks.append(_compare_timeline_check(row, compare_periods, compare_timelines))
    return checks


def check_value_consistency(
    label: str,
    expected_value: Any,
    actual_value: Any,
    *,
    kpi: str,
    rel_tol: float = CONSISTENCY_REL_TOL,
) -> CheckResult:
    if expected_value is None and actual_value is None:
        return CheckResult(label, "pass", f"{kpi}: both values null")
    if not (is_finite_number(expected_value) and is_finite_number(actual_value)):
        return CheckResult(
            label,
            "fail",
            f"{kpi}: expected={expected_value!r} actual={actual_value!r}",
        )
    if numbers_match(
        expected_value, actual_value, rel_tol=rel_tol, abs_tol=CONSISTENCY_ABS_TOL
    ):
        return CheckResult(label, "pass", f"{kpi}: {expected_value} == {actual_value}")
    return CheckResult(
        label,
        "fail",
        f"{kpi}: expected={expected_value} actual={actual_value}",
    )


def check_filter_effect(
    baseline_value: Any,
    filtered_value: Any,
    *,
    kpi: str,
) -> list[CheckResult]:
    if not (is_finite_number(baseline_value) and is_finite_number(filtered_value)):
        return [
            CheckResult(
                "filter_effect",
                "fail",
                f"cannot compare values baseline={baseline_value!r} filtered={filtered_value!r}",
            )
        ]
    changed = not numbers_match(
        baseline_value, filtered_value, rel_tol=EXACT_TOLERANCE, abs_tol=EXACT_TOLERANCE
    )
    checks = [
        CheckResult(
            "filter_changes_value",
            "pass" if changed else "fail",
            f"{kpi}: baseline={baseline_value} filtered={filtered_value}",
        )
    ]
    if not changed:
        return checks
    if float(filtered_value) <= float(baseline_value):
        checks.append(
            CheckResult("filter_narrows_value", "pass", f"filtered <= baseline for {kpi}")
        )
    else:
        checks.append(
            CheckResult(
                "filter_narrows_value",
                "warn",
                f"filtered > baseline for {kpi}; valid for ratio KPIs, check if additive",
            )
        )
    return checks
