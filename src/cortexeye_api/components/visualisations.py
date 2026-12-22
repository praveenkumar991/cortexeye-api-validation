"""Visualization components: bar, combo, heat-map and split-stack charts."""

from __future__ import annotations

import copy
import random
import time
from dataclasses import dataclass
from typing import Any, NamedTuple

from ..api_client import ApiResponse, CortexEyeClient
from ..discovery import Discovery, DiscoveryError
from ..results import CheckResult, ScenarioResult, Status
from ..validators import (
    CHART_REFERENCE_ABS_TOL,
    CONSISTENCY_REL_TOL,
    check_http_status,
    is_count,
    is_finite_number,
    mappings_match,
    numbers_match,
)
from .kpi_data import KpiDataComponent

EMPTY_SLICE_ATTEMPTS = 3
_MAX_MISMATCHES_SHOWN = 8


def _aggregation_attr_names(aggregation_levels: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for key in ("product_hierarchy", "store_hierarchy", "dimension_attribute"):
        values = aggregation_levels.get(key)
        if isinstance(values, list):
            for value in values:
                if isinstance(value, str) and value not in names:
                    names.append(value)
    return names


def _data_rows(data: Any) -> list[dict[str, Any]]:
    """Return chart rows, ignoring metadata rows such as kpi_formula_description."""
    if not isinstance(data, list):
        return []
    return [
        row
        for row in data
        if isinstance(row, dict) and not isinstance(row.get("kpi_formula_description"), dict)
    ]


def _reference_rows(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    if isinstance(data, dict):
        data = data.get("graph_data")
    return _data_rows(data)


def _row_key(row: dict[str, Any], attrs: list[str]) -> tuple[Any, ...]:
    return tuple(row.get(attr) for attr in attrs)


def _mapping_value(row: dict[str, Any], field: str, period: str | None = None) -> dict[str, Any]:
    value = row.get(field)
    if period is not None:
        value = value.get(period) if isinstance(value, dict) else None
    return value if isinstance(value, dict) else {}


def _index_rows(rows: list[dict[str, Any]], attrs: list[str]) -> dict[tuple[Any, ...], dict[str, Any]]:
    return {_row_key(row, attrs): row for row in rows if all(attr in row for attr in attrs)}


def _total_count_check(payload: dict[str, Any], rows: list[dict[str, Any]]) -> CheckResult | None:
    if "total_count" not in payload:
        return None
    total_count = payload["total_count"]
    if is_count(total_count) and total_count == len(rows):
        return CheckResult("total_count_consistent", "pass", f"total_count={total_count}")
    return CheckResult(
        "total_count_consistent", "fail", f"total_count={total_count!r} rows={len(rows)}"
    )


def _grid_metadata_check(grid: Any) -> CheckResult:
    valid = isinstance(grid, dict) and all(
        is_count(grid.get(key)) and grid.get(key) > 0 for key in ("total_rows", "total_columns")
    )
    if not valid:
        return CheckResult("grid_metadata", "fail", f"invalid grid_metadata={grid!r}")
    return CheckResult("grid_metadata", "pass", f"rows={grid['total_rows']} columns={grid['total_columns']}")


class _CellScan(NamedTuple):
    present: set[str]
    unexpected: set[str]
    invalid: list[str]
    nulls: int
    periods_seen: set[str]


def _scan_cells(rows: list[dict[str, Any]], requested: set[str]) -> _CellScan:
    present: set[str] = set()
    unexpected: set[str] = set()
    invalid: list[str] = []
    nulls = 0
    periods_seen: set[str] = set()

    def record(kpi: str, value: Any, label: str) -> None:
        nonlocal nulls
        if kpi not in requested:
            unexpected.add(kpi)
        elif value is None:
            present.add(kpi)
            nulls += 1
        elif is_finite_number(value):
            present.add(kpi)
        else:
            present.add(kpi)
            invalid.append(f"{label}={value!r}")

    for row_index, row in enumerate(rows):
        timeline = row.get("timeline")
        if not isinstance(timeline, dict):
            invalid.append(f"row{row_index}.timeline")
            timeline = {}
        for kpi, value in timeline.items():
            record(kpi, value, f"row{row_index}.{kpi}")
        compares = row.get("compare_timelines")
        if compares is not None and not isinstance(compares, dict):
            invalid.append(f"row{row_index}.compare_timelines")
            compares = None
        for period, values in (compares or {}).items():
            periods_seen.add(period)
            if not isinstance(values, dict):
                invalid.append(f"row{row_index}.{period}")
                continue
            for kpi, value in values.items():
                record(kpi, value, f"row{row_index}.{period}.{kpi}")
    return _CellScan(present, unexpected, invalid, nulls, periods_seen)


def _compare_timeline_matches(row: dict[str, Any]) -> bool:
    compares = row.get("compare_timelines")
    return isinstance(compares, dict) and any(
        isinstance(values, dict) and mappings_match(row["compare_timeline"], values)
        for values in compares.values()
    )


@dataclass(frozen=True)
class _FilterAttempt:
    """One filtered chart request together with the filter that produced it."""

    dimension: str
    attribute: str
    value: Any
    option_count: int
    selected: dict[str, list[Any]]
    payload: dict[str, Any]
    response: ApiResponse


class VisualisationComponent(KpiDataComponent):
    """Base for kpi-data chart components validated against tiles."""

    product_level_index = 0
    store_level_index: int | None = None
    default_kpi_count = 1
    response_mode = "rows"
    include_currency = True
    check_single_kpi_consistency = False
    query_params: dict[str, Any] = {}

    def __init__(self, client: CortexEyeClient, discovery: Discovery) -> None:
        super().__init__(client, discovery)
        self._active_aggregation_levels: dict[str, Any] = {}

    def _aggregation_levels(self) -> dict[str, Any]:
        levels: dict[str, Any] = {}
        product = self._hierarchy_level("product", self.product_level_index)
        if product:
            levels["product_hierarchy"] = product
        store = self._hierarchy_level("store", self.store_level_index)
        if store:
            levels["store_hierarchy"] = store
        if not levels:
            dimensions = ", ".join(
                f"{hierarchy}={self.discovery.hierarchy_dimension(hierarchy)!r}"
                for hierarchy in ("product", "store")
            )
            raise DiscoveryError(f"No cascaded filter attributes found for {self.name} ({dimensions})")
        return levels

    def _hierarchy_level(self, hierarchy: str, level_index: int | None) -> list[str]:
        if level_index is None:
            return []
        dimension = self.discovery.hierarchy_dimension(hierarchy)
        attributes = self.discovery.filters().cascaded_attributes(dimension)
        if not attributes:
            return []
        return [attributes[min(level_index, len(attributes) - 1)]]

    def _query_params(self) -> dict[str, Any]:
        return dict(self.query_params)

    def build_payload(
        self,
        kpis: list[str],
        *,
        selected_filters: dict[str, list[Any]] | None = None,
    ) -> dict[str, Any]:
        payload = super().build_payload(kpis, selected_filters=selected_filters)
        self._active_aggregation_levels = copy.deepcopy(payload["aggregation_levels"])
        return payload

    def _baseline_kpi_keys(self) -> list[str]:
        keys = self.discovery.kpis().keys_for_component(self.component)
        if not keys:
            raise DiscoveryError(f"kpi-list returned no applicable KPIs for {self.name}")
        return keys[: min(self.default_kpi_count, len(keys))]

    def _all_filters_kpis(self) -> list[str]:
        return self._baseline_kpi_keys()

    def _returned_kpi_keys(self, data: Any) -> list[str]:
        keys: list[str] = []
        for row in data if isinstance(data, list) else []:
            if not isinstance(row, dict):
                continue
            mappings: list[dict[str, Any]] = []
            timeline = row.get("timeline")
            if isinstance(timeline, dict):
                mappings.append(timeline)
            compares = row.get("compare_timelines")
            if isinstance(compares, dict):
                mappings.extend(values for values in compares.values() if isinstance(values, dict))
            for mapping in mappings:
                keys.extend(key for key in mapping if key not in keys)
        return keys

    def _response_summary(
        self,
        response: ApiResponse,
        data: Any,
        *,
        kpis: list[str] | None = None,
        returned_kpi_keys: list[str] | None = None,
    ) -> dict[str, Any]:
        summary: dict[str, Any] = {
            "status_code": response.status_code,
            "elapsed_ms": round(response.elapsed_ms, 1),
        }
        rows = data if isinstance(data, list) else []
        summary["rows"] = len(rows)
        summary["returned_kpis"] = len(returned_kpi_keys or self._returned_kpi_keys(rows))
        if isinstance(response.payload, dict):
            for key in ("total_count", "grid_metadata"):
                if key in response.payload:
                    summary[key] = response.payload[key]
        return summary

    def validate(
        self,
        response: ApiResponse,
        *,
        expected_kpis: list[str],
        compare_periods: list[str],
        required_kpis: list[str] | None = None,
        missing_expected_status: Status = "fail",
        timeline_payload: dict[str, Any] | None = None,
        lenient: bool = False,
    ) -> tuple[list[CheckResult], Any]:
        checks = [check_http_status(response)]
        if not response.ok:
            return checks, None
        shape_checks, rows = self._check_shape(response.payload)
        checks.extend(shape_checks)
        if not rows:
            return checks, None
        checks.append(self._check_aggregation_keys(rows))
        scan = _scan_cells(rows, set(expected_kpis))
        checks.extend(self._check_kpi_cells(rows, scan, expected_kpis, required_kpis, missing_expected_status))
        checks.append(self._check_compare_periods(scan.periods_seen, compare_periods))
        checks.extend(self._check_compare_timelines(rows))
        return checks, rows

    def _check_shape(self, payload: Any) -> tuple[list[CheckResult], list[dict[str, Any]]]:
        if not isinstance(payload, dict):
            return [CheckResult("response_shape", "fail", "response body is not a JSON object")], []
        data = payload.get("data")
        if self.response_mode == "split":
            return self._check_split_shape(data)
        return self._check_rows_shape(payload)

    @staticmethod
    def _check_split_shape(data: Any) -> tuple[list[CheckResult], list[dict[str, Any]]]:
        if not isinstance(data, dict) or not isinstance(data.get("graph_data"), list):
            return [CheckResult("response_shape", "fail", "data.graph_data list missing")], []
        rows = [row for row in data["graph_data"] if isinstance(row, dict)]
        if not rows:
            return [CheckResult("response_shape", "fail", "graph_data is empty")], []
        labels = data.get("label_order")
        detail = f"graph_data rows={len(rows)} labels={len(labels) if isinstance(labels, list) else 0}"
        return [CheckResult("response_shape", "pass", detail)], rows

    def _check_rows_shape(self, payload: dict[str, Any]) -> tuple[list[CheckResult], list[dict[str, Any]]]:
        data = payload.get("data")
        if not isinstance(data, list) or not data:
            return [CheckResult("response_shape", "fail", "data list missing or empty")], []
        rows = _data_rows(data)
        if not rows:
            return [CheckResult("response_shape", "fail", "no chart rows found")], []
        checks: list[CheckResult] = []
        total_count_check = _total_count_check(payload, rows)
        if total_count_check is not None:
            checks.append(total_count_check)
        if self.response_mode == "heatmap":
            checks.append(_grid_metadata_check(payload.get("grid_metadata")))
        return checks, rows

    def _check_aggregation_keys(self, rows: list[dict[str, Any]]) -> CheckResult:
        agg_attrs = _aggregation_attr_names(self._active_aggregation_levels)
        missing = [
            f"row{index}:{','.join(attr for attr in agg_attrs if row.get(attr) is None)}"
            for index, row in enumerate(rows)
            if any(row.get(attr) is None for attr in agg_attrs)
        ]
        detail = f"attrs={','.join(agg_attrs)}" if not missing else f"missing: {', '.join(missing[:10])}"
        return CheckResult("aggregation_keys", "pass" if not missing else "fail", detail)

    def _check_kpi_cells(
        self,
        rows: list[dict[str, Any]],
        scan: _CellScan,
        expected_kpis: list[str],
        required_kpis: list[str] | None,
        missing_expected_status: Status,
    ) -> list[CheckResult]:
        missing_expected = [key for key in expected_kpis if key not in scan.present]
        checks = [
            CheckResult(
                "requested_kpis_echoed",
                missing_expected_status if missing_expected else "pass",
                f"missing {len(missing_expected)}/{len(expected_kpis)}: {', '.join(missing_expected[:10])}"
                if missing_expected
                else f"all {len(expected_kpis)} requested KPIs present",
            )
        ]
        if required_kpis:
            missing_required = [key for key in required_kpis if key not in scan.present]
            checks.append(
                CheckResult(
                    "required_kpis_present",
                    "pass" if not missing_required else "fail",
                    "all required KPIs present" if not missing_required else f"missing: {', '.join(missing_required)}",
                )
            )
        checks.append(
            CheckResult(
                "no_unexpected_kpis",
                "pass" if not scan.unexpected else "fail",
                "returned KPI set is subset of requested"
                if not scan.unexpected
                else f"unexpected: {', '.join(sorted(scan.unexpected)[:10])}",
            )
        )
        if scan.invalid:
            checks.append(
                CheckResult(
                    "timeline_values_numeric",
                    "fail",
                    f"non-numeric/non-finite: {', '.join(scan.invalid[:10])}",
                )
            )
        elif scan.nulls:
            checks.append(
                CheckResult(
                    "timeline_values_numeric",
                    "warn",
                    f"{scan.nulls} null cell(s) across {len(rows)} row(s)",
                )
            )
        else:
            checks.append(CheckResult("timeline_values_numeric", "pass", f"{len(rows)} row(s) numeric"))
        return checks

    def _check_compare_periods(self, periods_seen: set[str], compare_periods: list[str]) -> CheckResult:
        missing = [period for period in compare_periods if period not in periods_seen]
        nullable = self._nullable_periods()
        required_missing = [period for period in missing if period not in nullable]
        seen = ",".join(sorted(periods_seen))
        if required_missing:
            return CheckResult("compare_timelines_seen", "warn", f"missing periods: {', '.join(required_missing)}")
        if missing:
            optional = ",".join(missing)
            return CheckResult("compare_timelines_seen", "pass", f"periods={seen}; optional omitted: {optional}")
        return CheckResult("compare_timelines_seen", "pass", f"periods={seen}")

    @staticmethod
    def _check_compare_timelines(rows: list[dict[str, Any]]) -> list[CheckResult]:
        rows_with_timeline = [row for row in rows if isinstance(row.get("compare_timeline"), dict)]
        if not rows_with_timeline:
            return []
        mismatched = sum(1 for row in rows_with_timeline if not _compare_timeline_matches(row))
        return [
            CheckResult(
                "compare_timeline_consistency",
                "pass" if mismatched == 0 else "fail",
                f"rows with compare_timeline mismatch={mismatched}",
            )
        ]

    def _reference_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        reference: dict[str, Any] = {
            "component": "tiles",
            "filters": copy.deepcopy(payload["filters"]),
            "aggregation_levels": copy.deepcopy(payload["aggregation_levels"]),
            "kpis": list(payload["kpis"]),
            "cross_filters": copy.deepcopy(payload["cross_filters"]),
            "mode": list(payload["mode"]),
        }
        for key in ("display_metadata", "currency_code"):
            if key in payload:
                reference[key] = copy.deepcopy(payload[key])
        return reference

    def _reference_compare(
        self,
        payload: dict[str, Any],
        chart_rows: list[dict[str, Any]] | None,
    ) -> list[CheckResult]:
        if chart_rows is None:
            return [CheckResult("chart_vs_tiles", "fail", "chart rows unavailable")]
        response = self.client.post(
            self.ENDPOINT,
            self._reference_payload(payload),
            params=self._query_params(),
            timeout=self.REQUEST_TIMEOUT_SECONDS,
        )
        if not response.ok:
            return [
                CheckResult(
                    "chart_vs_tiles",
                    "fail",
                    f"tiles reference request failed (HTTP {response.status_code})",
                )
            ]
        tiles_rows = _reference_rows(response.payload)
        if not tiles_rows:
            return [CheckResult("chart_vs_tiles", "fail", "tiles reference returned no rows")]

        agg_attrs = _aggregation_attr_names(payload["aggregation_levels"])
        chart_map = _index_rows(chart_rows, agg_attrs)
        tiles_map = _index_rows(tiles_rows, agg_attrs)
        keys = list(dict.fromkeys([*chart_map, *tiles_map]))
        mismatches = [
            mismatch
            for key in keys
            for mismatch in _row_mismatches(key, chart_map.get(key, {}), tiles_map.get(key, {}), payload["kpis"])
        ]
        if not mismatches:
            return [
                CheckResult(
                    "chart_vs_tiles",
                    "pass",
                    f"{len(keys)} aggregation rows x {len(payload['kpis'])} KPIs match tiles",
                )
            ]
        detail = "; ".join(mismatches[:_MAX_MISMATCHES_SHOWN])
        if len(mismatches) > _MAX_MISMATCHES_SHOWN:
            detail += f" (+{len(mismatches) - _MAX_MISMATCHES_SHOWN} more)"
        return [CheckResult("chart_vs_tiles", "fail", detail)]

    def _reference_checks(self, payload: dict[str, Any], data: Any) -> list[CheckResult]:
        return self._reference_compare(payload, data if isinstance(data, list) else None)

    def _reference_filter_checks(self, payload: dict[str, Any], data: Any) -> list[CheckResult]:
        return self._reference_checks(payload, data)

    def _baseline_rows(self) -> list[dict[str, Any]] | None:
        data = self._load_baseline().data
        return data if isinstance(data, list) else None

    def run_baseline(self) -> ScenarioResult:
        started = time.perf_counter()
        baseline = self._load_baseline()
        rows = baseline.data if isinstance(baseline.data, list) else None
        checks = [*baseline.checks, *self._reference_compare(baseline.payload, rows)]
        return ScenarioResult(
            name="baseline",
            checks=checks,
            duration_ms=(time.perf_counter() - started) * 1000,
            request=self._request_summary(baseline.payload),
            response=self._response_summary(
                baseline.response,
                rows or [],
                kpis=baseline.payload.get("kpis"),
                returned_kpi_keys=self._returned_kpi_keys(rows or []),
            ),
        )

    def _is_empty_slice(self, response: ApiResponse) -> bool:
        if not response.ok or not isinstance(response.payload, dict):
            return False
        data = response.payload.get("data")
        if self.response_mode == "split":
            return (
                isinstance(data, dict)
                and isinstance(data.get("graph_data"), list)
                and not data["graph_data"]
            )
        return isinstance(data, list) and not _data_rows(data)

    def run_filtered(self) -> ScenarioResult:
        started = time.perf_counter()
        baseline_rows = self._baseline_rows()
        kpis = self._baseline_kpi_keys()
        for attempt_number in range(1, EMPTY_SLICE_ATTEMPTS + 1):
            dimension, attribute, value, option_count = self._pick_filter()
            selected = {attribute: [value]}
            payload = self.build_payload(kpis, selected_filters=selected)
            response = self._request(payload)
            attempt = _FilterAttempt(
                dimension, attribute, value, option_count, selected, payload, response
            )
            if not self._is_empty_slice(response):
                return self._filtered_result(attempt, attempt_number, kpis, baseline_rows, started)
        return self._empty_slice_result(attempt, EMPTY_SLICE_ATTEMPTS, kpis, started)

    def _filtered_result(
        self,
        attempt: _FilterAttempt,
        attempt_number: int,
        kpis: list[str],
        baseline_rows: list[dict[str, Any]] | None,
        started: float,
    ) -> ScenarioResult:
        response = attempt.response
        checks, data = self.validate(
            response,
            expected_kpis=kpis,
            compare_periods=self._compare_periods(attempt.payload),
            required_kpis=kpis,
            timeline_payload=attempt.payload["filters"]["timeline"],
        )
        checks.append(
            CheckResult(
                "filter_selected",
                "pass",
                f"{attempt.dimension}.{attempt.attribute}={attempt.value!r} "
                f"(from {attempt.option_count} live options; attempt {attempt_number})",
            )
        )
        rows = data if isinstance(data, list) else None
        if rows is not None and baseline_rows is not None:
            changed = self._row_signature(baseline_rows, kpis) != self._row_signature(rows, kpis)
            checks.append(
                CheckResult(
                    "filter_changes_values",
                    "pass" if changed else "warn",
                    "chart values changed vs baseline" if changed else "chart values identical to baseline",
                )
            )
        checks.extend(self._reference_compare(attempt.payload, rows))
        return ScenarioResult(
            name="filtered",
            checks=checks,
            duration_ms=(time.perf_counter() - started) * 1000,
            request=self._request_summary(
                attempt.payload,
                applied_filters=attempt.selected,
                filter_dimension=attempt.dimension,
            ),
            response=self._response_summary(
                response,
                rows or [],
                kpis=kpis,
                returned_kpi_keys=self._returned_kpi_keys(rows or []),
            ),
        )

    def _empty_slice_result(
        self,
        attempt: _FilterAttempt,
        attempts: int,
        kpis: list[str],
        started: float,
    ) -> ScenarioResult:
        selection = (
            f"{attempt.dimension}.{attempt.attribute}={attempt.value!r} "
            f"(from {attempt.option_count} live options; attempts={attempts})"
        )
        checks = [
            check_http_status(attempt.response),
            CheckResult(
                "response_shape",
                "warn",
                f"empty slice for {attempts} random filter selection(s); "
                f"last={attempt.attribute}={attempt.value!r}",
            ),
            CheckResult("filter_selected", "pass", selection),
            CheckResult(
                "chart_vs_tiles",
                "warn",
                "not compared: the chart returned no rows for any filter selection",
            ),
        ]
        return ScenarioResult(
            name="filtered",
            checks=checks,
            duration_ms=(time.perf_counter() - started) * 1000,
            request=self._request_summary(
                attempt.payload,
                applied_filters=attempt.selected,
                filter_dimension=attempt.dimension,
            ),
            response=self._response_summary(attempt.response, [], kpis=kpis),
        )

    def _row_signature(
        self,
        rows: list[dict[str, Any]],
        kpis: list[str],
    ) -> list[tuple[Any, ...]]:
        agg_attrs = _aggregation_attr_names(self._active_aggregation_levels)
        signature: list[tuple[Any, ...]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            timeline = row.get("timeline") if isinstance(row.get("timeline"), dict) else {}
            signature.append((_row_key(row, agg_attrs), *[timeline.get(kpi) for kpi in kpis]))
        return sorted(signature, key=lambda item: str(item[0]))


def _row_mismatches(
    key: tuple[Any, ...],
    chart_row: dict[str, Any],
    tiles_row: dict[str, Any],
    kpis: list[str],
) -> list[str]:
    chart_compares = _mapping_value(chart_row, "compare_timelines")
    tiles_compares = _mapping_value(tiles_row, "compare_timelines")
    periods = list(dict.fromkeys([*chart_compares, *tiles_compares]))
    fields: list[tuple[str, dict[str, Any], dict[str, Any]]] = [
        ("timeline", _mapping_value(chart_row, "timeline"), _mapping_value(tiles_row, "timeline"))
    ]
    if isinstance(chart_row.get("compare_timeline"), dict) or isinstance(
        tiles_row.get("compare_timeline"), dict
    ):
        fields.append(
            (
                "compare_timeline",
                _mapping_value(chart_row, "compare_timeline"),
                _mapping_value(tiles_row, "compare_timeline"),
            )
        )
    for period in periods:
        fields.append(
            (
                f"compare_timelines.{period}",
                _mapping_value(chart_row, "compare_timelines", period),
                _mapping_value(tiles_row, "compare_timelines", period),
            )
        )
    mismatches: list[str] = []
    for field_name, chart_values, tiles_values in fields:
        for kpi in kpis:
            chart_value = chart_values.get(kpi)
            tiles_value = tiles_values.get(kpi)
            if chart_value is None and tiles_value is None:
                continue
            both_finite = is_finite_number(chart_value) and is_finite_number(tiles_value)
            if both_finite and numbers_match(
                chart_value, tiles_value, rel_tol=CONSISTENCY_REL_TOL, abs_tol=CHART_REFERENCE_ABS_TOL
            ):
                continue
            mismatches.append(f"{key} {field_name}.{kpi}: chart={chart_value} tiles={tiles_value}")
    return mismatches


class BarChartComponent(VisualisationComponent):
    name = "bar-chart"
    component = "bar-chart"
    product_level_index = 0
    default_kpi_count = 1
    query_params: dict[str, Any] = {"limit": 100, "offset": 0}


class ComboChartComponent(BarChartComponent):
    name = "combo-chart"
    component = "bar-chart"
    default_kpi_count = 2


class HeatMapComponent(VisualisationComponent):
    name = "heat-map"
    component = "heat-map"
    product_level_index = 1
    store_level_index = 1
    default_kpi_count = 1
    response_mode = "heatmap"
    include_currency = False
    query_params: dict[str, Any] = {"x_limit": 50, "y_limit": 6, "x_offset": 0, "y_offset": 0}

    def _extra_payload_fields(self, aggregation_levels: dict[str, Any]) -> dict[str, Any]:
        columns = aggregation_levels.get("product_hierarchy") or []
        rows = aggregation_levels.get("store_hierarchy") or []
        return {
            "display_metadata": {
                "column_aggregations": list(columns),
                "row_aggregations": list(rows),
            }
        }


class SplitStackComponent(VisualisationComponent):
    name = "split-stack"
    component = "split-stack"
    product_level_index = 0
    default_kpi_count = 1
    response_mode = "split"
    query_params: dict[str, Any] = {"limit": 50, "offset": 0}

    def __init__(self, client: CortexEyeClient, discovery: Discovery) -> None:
        super().__init__(client, discovery)
        self._split_key: str | None = None

    def _aggregation_levels(self) -> dict[str, Any]:
        levels = super()._aggregation_levels()
        levels["dimension_attribute"] = [self._split_key or self._choose_split()]
        return levels

    def _choose_split(self) -> str:
        splits = self.discovery.application_config().splits
        if not splits:
            raise DiscoveryError("application_configs has no splits for split-stack")
        self._split_key = random.choice(splits).key
        return self._split_key

    def _split_supported_kpis(self) -> list[str]:
        split_key = self._split_key or self._choose_split()
        keys = self.discovery.kpis().keys_with_split_for_component(self.component, split_key)
        if not keys:
            raise DiscoveryError(
                f"kpi-list has no KPIs supporting split '{split_key}' for split-stack"
            )
        return keys

    def _baseline_kpi_keys(self) -> list[str]:
        keys = self._split_supported_kpis()
        return keys[: min(self.default_kpi_count, len(keys))]

    def _all_kpis_keys(self) -> list[str]:
        return self._split_supported_kpis()
