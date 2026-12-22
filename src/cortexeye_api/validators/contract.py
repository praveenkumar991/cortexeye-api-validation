"""Contract checks shared across components."""

from __future__ import annotations

import math
from typing import Any

from ..api_client import ApiResponse
from ..results import CheckResult, Status


def is_finite_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


ERROR_SNIPPET_CHARS = 240


def check_http_status(response: ApiResponse, name: str = "http_status") -> CheckResult:
    if response.ok:
        return CheckResult(name, "pass", f"HTTP {response.status_code}")
    snippet = response.text[:ERROR_SNIPPET_CHARS].replace("\n", " ")
    return CheckResult(name, "fail", f"HTTP {response.status_code}: {snippet}")


def find_data_rows(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    rows = payload.get("data")
    if not isinstance(rows, list):
        return []
    return [
        row
        for row in rows
        if isinstance(row, dict) and isinstance(row.get("timeline"), dict) and row["timeline"]
    ]


def find_data_row(payload: Any) -> dict[str, Any] | None:
    rows = find_data_rows(payload)
    return rows[0] if rows else None


def check_response_shape(payload: Any) -> tuple[list[CheckResult], dict[str, Any] | None]:
    checks: list[CheckResult] = []
    if not isinstance(payload, dict):
        checks.append(CheckResult("response_shape", "fail", "response body is not a JSON object"))
        return checks, None
    rows = payload.get("data")
    if not isinstance(rows, list) or not rows:
        checks.append(CheckResult("response_shape", "fail", "data list missing or empty"))
        return checks, None
    row = find_data_row(payload)
    if row is None:
        checks.append(CheckResult("response_shape", "fail", "no row with non-empty timeline"))
        return checks, None
    total_count = payload.get("total_count")
    detail = f"rows={len(rows)} primary_rows={len(find_data_rows(payload))} total_count={total_count}"
    checks.append(CheckResult("response_shape", "pass", detail))
    return checks, row


def is_count(value: Any) -> bool:
    """Return True for a real integer count (``bool`` is not accepted)."""
    return isinstance(value, int) and not isinstance(value, bool)


def check_total_count(payload: Any) -> CheckResult:
    rows = find_data_rows(payload)
    total_count = payload.get("total_count") if isinstance(payload, dict) else None
    if is_count(total_count) and total_count == len(rows):
        return CheckResult("total_count_consistent", "pass", f"total_count={total_count}")
    return CheckResult(
        "total_count_consistent",
        "fail",
        f"total_count={total_count!r} but found {len(rows)} primary row(s)",
    )


def _invalid_formula_entries(descriptions: dict[str, Any], returned_kpis: list[str]) -> list[str]:
    invalid: list[str] = []
    for key in returned_kpis:
        entry = descriptions.get(key)
        if key not in descriptions:
            continue
        texts = (entry.get("description"), entry.get("formula")) if isinstance(entry, dict) else (None,)
        if not all(isinstance(text, str) and text.strip() for text in texts):
            invalid.append(key)
    return invalid


def check_formula_descriptions(payload: Any, returned_kpis: list[str]) -> CheckResult:
    rows = payload.get("data") if isinstance(payload, dict) else None
    metadata_row = None
    for row in rows or []:
        if isinstance(row, dict) and isinstance(row.get("kpi_formula_description"), dict):
            metadata_row = row
            break
    if metadata_row is None:
        return CheckResult(
            "formula_descriptions",
            "warn",
            "no row with kpi_formula_description metadata",
        )
    descriptions = metadata_row["kpi_formula_description"]
    missing = [key for key in returned_kpis if key not in descriptions]
    invalid = _invalid_formula_entries(descriptions, returned_kpis)
    if missing or invalid:
        return CheckResult(
            "formula_descriptions",
            "fail",
            f"missing={missing[:5]} invalid={invalid[:5]}",
        )
    return CheckResult(
        "formula_descriptions",
        "pass",
        f"metadata covers {len(returned_kpis)} returned KPI(s)",
    )


def check_kpi_echo(
    timeline: dict[str, Any],
    expected_kpis: list[str],
    *,
    required_kpis: list[str] | None = None,
    missing_expected_status: Status = "fail",
) -> list[CheckResult]:
    checks: list[CheckResult] = []
    returned = set(timeline)
    missing_expected = [key for key in expected_kpis if key not in returned]
    if missing_expected:
        checks.append(
            CheckResult(
                "requested_kpis_echoed",
                missing_expected_status,
                f"missing {len(missing_expected)}/{len(expected_kpis)}: {', '.join(missing_expected[:10])}",
            )
        )
    else:
        checks.append(
            CheckResult(
                "requested_kpis_echoed",
                "pass",
                f"all {len(expected_kpis)} requested KPIs present",
            )
        )
    expected_set = set(expected_kpis)
    unexpected = [key for key in timeline if key not in expected_set]
    if unexpected:
        checks.append(
            CheckResult(
                "no_unexpected_kpis",
                "fail",
                f"not requested: {', '.join(unexpected[:10])}",
            )
        )
    else:
        checks.append(
            CheckResult(
                "no_unexpected_kpis",
                "pass",
                "returned KPI set is subset of requested",
            )
        )
    if required_kpis is not None:
        missing_required = [key for key in required_kpis if key not in returned]
        if missing_required:
            checks.append(
                CheckResult(
                    "required_kpis_present",
                    "fail",
                    f"missing: {', '.join(missing_required)}",
                )
            )
        else:
            checks.append(
                CheckResult(
                    "required_kpis_present",
                    "pass",
                    f"{len(required_kpis)} required KPI(s) present",
                )
            )
    return checks


def check_numeric_values(
    label: str,
    values: dict[str, Any],
    keys: list[str] | None = None,
    *,
    allow_none: bool = False,
) -> CheckResult:
    target_keys = keys if keys is not None else list(values)
    bad: list[str] = []
    nulls = 0
    for key in target_keys:
        value = values.get(key)
        if value is None and allow_none:
            nulls += 1
            continue
        if not is_finite_number(value):
            bad.append(f"{key}={value!r}")
    if bad:
        return CheckResult(label, "fail", f"non-numeric/non-finite: {', '.join(bad[:10])}")
    if nulls:
        return CheckResult(label, "pass", f"{len(target_keys) - nulls} numeric, {nulls} null")
    return CheckResult(label, "pass", f"{len(target_keys)} finite numeric values")
