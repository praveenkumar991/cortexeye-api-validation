"""Grid (pivot table) component with dynamic client-aware rows/columns/filters."""

from __future__ import annotations

import copy
import math
import random
import time
from dataclasses import dataclass, field
from typing import Any

from ..api_client import ApiResponse, CortexEyeClient
from ..discovery import Discovery, DiscoveryError
from ..results import CheckResult, ScenarioResult, Status
from ..validators import check_http_status, is_count, is_finite_number
from .kpi_data import KpiDataComponent

DEFAULT_CALCULATION_TYPES = (
    "absolute",
    "absolute_deviations",
    "percentage_deviations",
    "percentage_contributions",
)
CALCULATION_FIELDS = (
    "absolute_deviations",
    "percentage_deviations",
    "percentage_contributions",
)
MAX_ROW_FIELDS = 4
MAX_COLUMN_FIELDS = 3
MAX_MISMATCHES_SHOWN = 6
TOLERANCE_REL = 1e-5
TOLERANCE_ABS = 0.05

TIME_HIERARCHY_FIELDS = (
    ("Season", "cortex_fiscal_season"),
    ("Quarter", "cortex_fiscal_quarter"),
    ("Month", "cortex_fiscal_month"),
    ("Fiscal Week", "cortex_fiscal_week"),
    ("Fiscal Date", "cortex_date"),
)


@dataclass(frozen=True)
class GridField:
    name: str
    label: str
    dimension: str
    kind: str
    display_order: int


@dataclass(frozen=True)
class GridConfig:
    rows: tuple[str, ...]
    columns: tuple[str, ...]
    kpis: tuple[str, ...]
    selected_filters: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    calculation_types: tuple[str, ...] = DEFAULT_CALCULATION_TYPES


@dataclass(frozen=True)
class _GridExecution:
    config: GridConfig
    payload: dict[str, Any]
    response: ApiResponse
    checks: list[CheckResult]
    rows: list[dict[str, Any]] | None

    @property
    def status(self) -> Status:
        statuses = {check.status for check in self.checks}
        if "fail" in statuses:
            return "fail"
        if "warn" in statuses:
            return "warn"
        return "pass"


class GridComponent(KpiDataComponent):
    """Pivot table sanity / coverage validation."""

    name = "grid"
    component = "grid"
    mode = ("date_id",)
    check_single_kpi_consistency = False
    query_params: dict[str, Any] = {
        "x_limit": 30,
        "y_limit": 100,
        "x_offset": 0,
        "y_offset": 0,
    }
    SCENARIOS = (
        "baseline",
        "all-kpis",
        "filtered",
        "all-filters",
        "grid-random",
        "grid-sweep",
    )
    ALWAYS_SCENARIOS = ("grid-random",)

    def __init__(self, client: CortexEyeClient, discovery: Discovery) -> None:
        super().__init__(client, discovery)
        self._active_fields: tuple[str, ...] = ()
        self._active_column_aggs: tuple[str, ...] = ()
        self._active_filters_selected = False
        self._baseline_execution: _GridExecution | None = None

    def _query_params(self) -> dict[str, Any]:
        return dict(self.query_params)

    def _kpi_names(self) -> list[str]:
        return self.discovery.kpis().keys_for_component(self.component)

    def _is_percentage_kpi(self, kpi: str) -> bool:
        info = self.discovery.kpis().by_key.get(kpi)
        if info is None:
            return False
        metadata = info.metadata
        return str(metadata.get("kpi_type", "")).lower() == "percentage" or "%" in str(
            metadata.get("format", "")
        )

    def _all_known_kpis(self) -> set[str]:
        return set(self.discovery.kpis().all_keys)

    def _fields(self) -> list[GridField]:
        catalog = self.discovery.filters()
        fields: list[GridField] = []
        for row in catalog.rows:
            if row.is_disabled or row.extra.get("type") or not row.dimension:
                continue
            kind = "hierarchy" if row.category == row.dimension else "custom"
            fields.append(
                GridField(
                    name=row.column_name,
                    label=row.label,
                    dimension=row.dimension,
                    kind=kind,
                    display_order=row.display_order,
                )
            )
        fields.sort(key=lambda item: (item.display_order, item.name))
        for index, (label, column) in enumerate(TIME_HIERARCHY_FIELDS):
            fields.append(
                GridField(
                    name=column,
                    label=label,
                    dimension="product",
                    kind="time",
                    display_order=1000 + index,
                )
            )
        return fields

    def _field_map(self) -> dict[str, GridField]:
        return {item.name: item for item in self._fields()}

    def _validate_config(self, config: GridConfig) -> dict[str, Any]:
        if not 1 <= len(config.rows) <= MAX_ROW_FIELDS:
            raise ValueError(
                f"grid requires 1..{MAX_ROW_FIELDS} row fields, got {len(config.rows)}"
            )
        if not 1 <= len(config.columns) <= MAX_COLUMN_FIELDS:
            raise ValueError(
                f"grid requires 1..{MAX_COLUMN_FIELDS} column fields, got {len(config.columns)}"
            )
        if not config.kpis:
            raise ValueError("grid requires at least one KPI in values")
        all_kpis = self._all_known_kpis()
        applicable = set(self._kpi_names())
        field_map = self._field_map()
        rows = list(config.rows)
        columns = list(config.columns)
        all_axis = rows + columns
        if len(all_axis) != len(set(all_axis)):
            raise ValueError("grid rows/columns contain duplicate fields")
        axis_kpis = [name for name in all_axis if name in all_kpis]
        if axis_kpis:
            raise ValueError(f"KPIs cannot be used as rows/columns: {', '.join(axis_kpis)}")
        unknown_axis = [name for name in all_axis if name not in field_map]
        if unknown_axis:
            raise ValueError(f"Unknown grid fields: {', '.join(unknown_axis)}")
        bad_kpis = [kpi for kpi in config.kpis if kpi not in applicable]
        if bad_kpis:
            raise ValueError(f"Unsupported/unavailable KPIs for values: {', '.join(bad_kpis)}")
        duplicate_kpis = [kpi for kpi in config.kpis if list(config.kpis).count(kpi) > 1]
        if duplicate_kpis:
            raise ValueError(f"Duplicate KPIs in values: {', '.join(sorted(set(duplicate_kpis)))}")
        selected_kpis = [name for name in config.selected_filters if name in all_kpis]
        if selected_kpis:
            raise ValueError(f"KPIs cannot be used as filters: {', '.join(selected_kpis)}")
        unknown_filters = [
            name for name in config.selected_filters if name not in field_map
        ]
        if unknown_filters:
            raise ValueError(f"Unknown grid filter fields: {', '.join(unknown_filters)}")
        overlap = [
            name
            for name in config.selected_filters
            if name in all_axis
        ]
        if overlap:
            raise ValueError(
                f"Fields cannot be both axis and filter: {', '.join(overlap)}"
            )
        unknown_calc = [
            item for item in config.calculation_types if item not in DEFAULT_CALCULATION_TYPES
        ]
        if unknown_calc:
            raise ValueError(f"Unsupported calculation types: {', '.join(unknown_calc)}")
        product_hierarchy = [
            name for name in all_axis if field_map[name].dimension == "product"
        ]
        store_hierarchy = [
            name for name in all_axis if field_map[name].dimension == "store"
        ]
        time_selected = {
            name: list(values)
            for name, values in config.selected_filters.items()
            if field_map[name].kind == "time"
        }
        regular_selected = {
            name: list(values)
            for name, values in config.selected_filters.items()
            if field_map[name].kind != "time"
        }
        timeline, compares = self.discovery.timeline()
        payload: dict[str, Any] = {
            "component": self.component,
            "aggregation_levels": {
                "product_hierarchy": product_hierarchy,
                "store_hierarchy": store_hierarchy,
                "timeline": "",
            },
            "kpis": list(config.kpis),
            "kpi_filters": {},
            "display_metadata": {
                "row_aggregations": rows,
                "column_aggregations": columns,
                "calculation_types": list(config.calculation_types),
                "row_grandtotal_aggregation": True,
                "row_subtotal_aggregation": True,
                "row_aggregation": True,
            },
            "filters": {
                "timeline": timeline,
                "compare_timelines": compares,
            },
            "currency_code": self.discovery.application_config().currency_code,
            "cross_filters": self.discovery.cross_filters(regular_selected),
            "mode": list(self.mode),
        }
        if time_selected:
            payload["filters"]["timeline_hierarchy"] = time_selected
        self._active_fields = tuple(all_axis)
        self._active_column_aggs = tuple(columns)
        self._active_filters_selected = bool(config.selected_filters)
        return payload

    def build_payload(
        self,
        kpis: list[str],
        *,
        selected_filters: dict[str, list[Any]] | None = None,
    ) -> dict[str, Any]:
        fields = self._fields()
        product_fields = [
            item.name
            for item in fields
            if item.kind == "hierarchy" and item.dimension == "product"
        ]
        store_fields = [
            item.name
            for item in fields
            if item.kind == "hierarchy" and item.dimension == "store"
        ]
        rows = tuple(product_fields[:2] or [item.name for item in fields[:1]])
        columns = tuple(store_fields[:1] or [
            item.name for item in fields if item.name not in rows
        ][:1])
        if not columns:
            raise DiscoveryError("grid requires at least two distinct fields for rows/columns")
        config = GridConfig(
            rows=rows,
            columns=columns,
            kpis=tuple(kpis),
            selected_filters={
                name: tuple(values)
                for name, values in (selected_filters or {}).items()
            },
        )
        return self._validate_config(config)

    def _request(self, payload: dict[str, Any]) -> ApiResponse:
        return self.client.post(
            self.ENDPOINT,
            payload,
            params=self._query_params(),
            timeout=self.REQUEST_TIMEOUT_SECONDS,
        )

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
        payload = response.payload
        if not isinstance(payload, dict):
            checks.append(CheckResult("response_shape", "fail", "response body is not a JSON object"))
            return checks, None
        data = payload.get("data")
        if not isinstance(data, list):
            checks.append(CheckResult("response_shape", "fail", "data list missing"))
            return checks, None
        rows = [
            row
            for row in data
            if isinstance(row, dict) and not isinstance(row.get("kpi_formula_description"), dict)
        ]
        if not rows:
            status: Status = "warn" if self._active_filters_selected else "fail"
            checks.append(CheckResult("response_shape", status, "grid returned no rows"))
            checks.append(self._check_compare_periods(set(), compare_periods))
            return checks, []
        checks.append(CheckResult("response_shape", "pass", f"rows={len(rows)}"))
        grid_metadata = payload.get("grid_metadata")
        if isinstance(grid_metadata, dict) and all(
            is_count(grid_metadata.get(key)) and grid_metadata.get(key) >= 0
            for key in ("total_rows", "total_columns")
        ):
            checks.append(
                CheckResult(
                    "grid_metadata",
                    "pass",
                    f"rows={grid_metadata['total_rows']} columns={grid_metadata['total_columns']}",
                )
            )
        else:
            checks.append(CheckResult("grid_metadata", "fail", f"invalid grid_metadata={grid_metadata!r}"))

        agg_fields = self._active_fields
        detail_rows = [row for row in rows if row.get("_row_type", "detail") == "detail"]
        missing_keys = [
            f"row{index}:{','.join(name for name in agg_fields if row.get(name) is None)}"
            for index, row in enumerate(detail_rows)
            if any(row.get(name) is None for name in agg_fields)
        ]
        checks.append(
            CheckResult(
                "aggregation_keys",
                "pass" if not missing_keys else "fail",
                f"attrs={','.join(agg_fields)}"
                if not missing_keys
                else f"missing: {', '.join(missing_keys[:5])}",
            )
        )

        requested = set(expected_kpis)
        present: set[str] = set()
        unexpected: set[str] = set()
        invalid: list[str] = []
        nulls = 0
        periods_seen: set[str] = set()
        calc_seen: set[str] = set()
        for row_index, row in enumerate(rows):
            is_detail = row.get("_row_type", "detail") == "detail"
            timeline = row.get("timeline")
            if timeline is not None and not isinstance(timeline, dict):
                invalid.append(f"row{row_index}.timeline")
                timeline = {}
            for kpi, value in (timeline or {}).items():
                if kpi not in requested:
                    unexpected.add(kpi)
                    continue
                present.add(kpi)
                if value is None:
                    nulls += 1
                elif not is_finite_number(value):
                    invalid.append(f"row{row_index}.{kpi}={value!r}")
            compares = row.get("compare_timelines")
            if compares is not None and not isinstance(compares, dict):
                invalid.append(f"row{row_index}.compare_timelines")
                compares = {}
            for period, values in (compares or {}).items():
                if is_detail:
                    periods_seen.add(period)
                if not isinstance(values, dict):
                    invalid.append(f"row{row_index}.{period}")
                    continue
                for kpi, value in values.items():
                    if kpi not in requested:
                        unexpected.add(kpi)
                        continue
                    present.add(kpi)
                    if value is None:
                        nulls += 1
                    elif not is_finite_number(value):
                        invalid.append(f"row{row_index}.{period}.{kpi}={value!r}")
            for calc_field in CALCULATION_FIELDS:
                mapping = row.get(calc_field)
                if mapping is None:
                    continue
                if not isinstance(mapping, dict):
                    invalid.append(f"row{row_index}.{calc_field}")
                    continue
                if mapping:
                    calc_seen.add(calc_field)
                for period, values in mapping.items():
                    if not isinstance(values, dict):
                        invalid.append(f"row{row_index}.{calc_field}.{period}")
                        continue
                    for kpi, value in values.items():
                        if kpi not in requested:
                            unexpected.add(kpi)
                            continue
                        present.add(kpi)
                        if value is None:
                            nulls += 1
                        elif not is_finite_number(value):
                            invalid.append(f"row{row_index}.{calc_field}.{period}.{kpi}={value!r}")

        missing_expected = [key for key in expected_kpis if key not in present]
        checks.append(
            CheckResult(
                "requested_kpis_echoed",
                missing_expected_status if missing_expected else "pass",
                f"missing {len(missing_expected)}/{len(expected_kpis)}: {', '.join(missing_expected[:10])}"
                if missing_expected
                else f"all {len(expected_kpis)} requested KPIs present",
            )
        )
        if required_kpis:
            missing_required = [key for key in required_kpis if key not in present]
            checks.append(
                CheckResult(
                    "required_kpis_present",
                    "pass" if not missing_required else "fail",
                    "all required KPIs present"
                    if not missing_required
                    else f"missing: {', '.join(missing_required)}",
                )
            )
        checks.append(
            CheckResult(
                "no_unexpected_kpis",
                "pass" if not unexpected else "fail",
                "returned KPI set is subset of requested"
                if not unexpected
                else f"unexpected: {', '.join(sorted(unexpected)[:10])}",
            )
        )
        if invalid:
            checks.append(
                CheckResult(
                    "values_numeric",
                    "fail",
                    f"non-numeric/non-finite: {', '.join(invalid[:10])}",
                )
            )
        elif nulls:
            checks.append(
                CheckResult(
                    "values_numeric",
                    "warn",
                    f"{nulls} null cell(s) across {len(rows)} row(s)",
                )
            )
        else:
            checks.append(CheckResult("values_numeric", "pass", f"{len(rows)} row(s) numeric"))
        checks.append(self._check_compare_periods(periods_seen, compare_periods))
        required_calcs = [
            item
            for item in (
                payload.get("display_metadata") or {}
            ).get("calculation_types", [])
            if item in CALCULATION_FIELDS
        ]
        missing_calcs = [item for item in required_calcs if item not in calc_seen]
        if missing_calcs:
            calc_status: Status = "warn"
            calc_detail = f"missing calculation fields: {', '.join(missing_calcs)}"
        else:
            calc_status = "pass"
            calc_detail = f"seen={','.join(sorted(calc_seen)) or 'none'}"
        checks.append(CheckResult("calculation_fields", calc_status, calc_detail))
        checks.extend(self._validate_calculations(rows, detail_rows, expected_kpis, compare_periods))
        checks.extend(
            self._validate_percentage_contributions(
                rows, detail_rows, payload, expected_kpis, compare_periods
            )
        )
        return checks, detail_rows

    def _check_compare_periods(
        self, periods_seen: set[str], compare_periods: list[str]
    ) -> CheckResult:
        if not compare_periods:
            return CheckResult("compare_timelines_seen", "pass", "no compare periods configured")
        nullable = self._nullable_periods()
        missing = [period for period in compare_periods if period not in periods_seen]
        required_missing = [period for period in missing if period not in nullable]
        optional_missing = [period for period in missing if period in nullable]
        seen = ",".join(sorted(periods_seen)) or "none"
        if required_missing:
            status: Status = "warn" if self._active_filters_selected else "fail"
            detail = f"missing periods: {', '.join(required_missing)}"
            if optional_missing:
                detail += f"; optional omitted: {', '.join(optional_missing)}"
            return CheckResult("compare_timelines_seen", status, detail)
        if optional_missing:
            return CheckResult(
                "compare_timelines_seen",
                "pass",
                f"periods={seen}; optional omitted: {','.join(optional_missing)}",
            )
        return CheckResult("compare_timelines_seen", "pass", f"periods={seen}")

    def _validate_calculations(
        self,
        rows: list[dict[str, Any]],
        detail_rows: list[dict[str, Any]],
        expected_kpis: list[str],
        compare_periods: list[str],
    ) -> list[CheckResult]:
        checks: list[CheckResult] = []
        mismatches: list[str] = []
        for row_index, row in enumerate(detail_rows):
            timeline = row.get("timeline") if isinstance(row.get("timeline"), dict) else {}
            compares = row.get("compare_timelines") if isinstance(row.get("compare_timelines"), dict) else {}
            abs_devs = row.get("absolute_deviations") if isinstance(row.get("absolute_deviations"), dict) else {}
            pct_devs = row.get("percentage_deviations") if isinstance(row.get("percentage_deviations"), dict) else {}
            for period in compare_periods:
                period_compares = compares.get(period) if isinstance(compares.get(period), dict) else {}
                period_abs = abs_devs.get(period) if isinstance(abs_devs.get(period), dict) else {}
                period_pct = pct_devs.get(period) if isinstance(pct_devs.get(period), dict) else {}
                for kpi in expected_kpis:
                    actual = timeline.get(kpi)
                    compare = period_compares.get(kpi)
                    if is_finite_number(actual) and is_finite_number(compare):
                        abs_val = period_abs.get(kpi)
                        if is_finite_number(abs_val):
                            expected_abs = float(actual) - float(compare)
                            if not math.isclose(
                                float(abs_val),
                                expected_abs,
                                rel_tol=TOLERANCE_REL,
                                abs_tol=TOLERANCE_ABS,
                            ):
                                if len(mismatches) < MAX_MISMATCHES_SHOWN:
                                    mismatches.append(
                                        f"row{row_index}.{period}.{kpi} abs_dev={abs_val} expected={expected_abs}"
                                    )
                        if float(compare) != 0.0:
                            pct_val = period_pct.get(kpi)
                            if is_finite_number(pct_val):
                                expected_pct = (
                                    (float(actual) - float(compare)) / float(compare) * 100.0
                                )
                                candidates = [expected_pct]
                                if self._is_percentage_kpi(kpi):
                                    candidates.append(float(actual) - float(compare))
                                matched = any(
                                    math.isclose(
                                        float(pct_val),
                                        candidate,
                                        rel_tol=TOLERANCE_REL,
                                        abs_tol=TOLERANCE_ABS,
                                    )
                                    for candidate in candidates
                                )
                                if not matched:
                                    if len(mismatches) < MAX_MISMATCHES_SHOWN:
                                        mismatches.append(
                                            f"row{row_index}.{period}.{kpi} pct_dev={pct_val} expected={expected_pct}"
                                        )
        if mismatches:
            checks.append(
                CheckResult(
                    "calculation_math",
                    "fail",
                    f"checked_rows={len(detail_rows)}; " + "; ".join(mismatches[:MAX_MISMATCHES_SHOWN]),
                )
            )
        else:
            checks.append(
                CheckResult(
                    "calculation_math",
                    "pass",
                    f"rows={len(rows)} checked_rows={len(detail_rows)}",
                )
            )
        return checks

    @staticmethod
    def _period_value(row: dict[str, Any], period: str, kpi: str) -> Any:
        if period == "ty":
            mapping = row.get("timeline")
            return mapping.get(kpi) if isinstance(mapping, dict) else None
        compares = row.get("compare_timelines")
        if not isinstance(compares, dict):
            return None
        mapping = compares.get(period)
        return mapping.get(kpi) if isinstance(mapping, dict) else None

    @staticmethod
    def _contribution_value(row: dict[str, Any], period: str, kpi: str) -> Any:
        contributions = row.get("percentage_contributions")
        if not isinstance(contributions, dict):
            return None
        values = contributions.get(period)
        return values.get(kpi) if isinstance(values, dict) else None

    def _validate_percentage_contributions(
        self,
        rows: list[dict[str, Any]],
        detail_rows: list[dict[str, Any]],
        payload: dict[str, Any],
        expected_kpis: list[str],
        compare_periods: list[str],
    ) -> list[CheckResult]:
        catalog = self.discovery.kpis()
        eligible_kpis = [
            kpi
            for kpi in expected_kpis
            if (info := catalog.by_key.get(kpi)) is not None
            and info.perc_contribution_flag is True
        ]
        if not eligible_kpis:
            return [
                CheckResult(
                    "percentage_contributions",
                    "pass",
                    "no requested KPIs with perc_contribution_flag=true",
                )
            ]
        periods = ["ty", *compare_periods]
        contribution_data = any(
            is_finite_number(self._contribution_value(row, period, kpi))
            for row in rows
            for period in periods
            for kpi in eligible_kpis
        )
        if not contribution_data:
            return [
                CheckResult(
                    "percentage_contributions",
                    "pass",
                    "no contribution data returned; checked=0 unchecked=0",
                )
            ]
        periods_per_row = len(eligible_kpis) * len(periods)
        unchecked = {
            "null value": 0,
            "missing contribution": 0,
            "zero total": 0,
            "incomplete grid": 0,
            "subtotal/grand total row": 0,
        }
        non_detail_rows = [
            row for row in rows if row.get("_row_type", "detail") != "detail"
        ]
        unchecked["subtotal/grand total row"] = len(non_detail_rows) * periods_per_row
        grid_meta = payload.get("grid_metadata") if isinstance(payload.get("grid_metadata"), dict) else {}
        total_rows = grid_meta.get("total_rows")
        total_columns = grid_meta.get("total_columns")
        column_aggs = self._active_column_aggs
        complete = (
            is_count(total_rows)
            and is_count(total_columns)
            and total_rows * total_columns == len(detail_rows)
            and bool(column_aggs)
        )
        checked = 0
        mismatch_count = 0
        mismatches: list[str] = []
        if not complete:
            unchecked["incomplete grid"] = len(detail_rows) * periods_per_row
        else:
            totals: dict[tuple[tuple[Any, ...], str, str], float] = {}
            for row in detail_rows:
                group = tuple(row.get(attr) for attr in column_aggs)
                for kpi in eligible_kpis:
                    for period in periods:
                        value = self._period_value(row, period, kpi)
                        if is_finite_number(value):
                            key = (group, period, kpi)
                            totals[key] = totals.get(key, 0.0) + float(value)
            for row_index, row in enumerate(detail_rows):
                group = tuple(row.get(attr) for attr in column_aggs)
                for kpi in eligible_kpis:
                    for period in periods:
                        contribution = self._contribution_value(row, period, kpi)
                        if not is_finite_number(contribution):
                            unchecked["missing contribution"] += 1
                            continue
                        actual = self._period_value(row, period, kpi)
                        if not is_finite_number(actual):
                            unchecked["null value"] += 1
                            continue
                        total = totals.get((group, period, kpi), 0.0)
                        if not math.isfinite(total) or total == 0.0:
                            unchecked["zero total"] += 1
                            continue
                        expected = float(actual) / total * 100.0
                        checked += 1
                        if not math.isclose(
                            float(contribution),
                            expected,
                            rel_tol=TOLERANCE_REL,
                            abs_tol=TOLERANCE_ABS,
                        ):
                            mismatch_count += 1
                            if len(mismatches) < MAX_MISMATCHES_SHOWN:
                                mismatches.append(
                                    f"row{row_index}.{period}.{kpi} "
                                    f"contribution={contribution} expected={expected}"
                                )
        reasons = ", ".join(f"{reason}={count}" for reason, count in unchecked.items())
        detail = (
            f"eligible_kpis={','.join(eligible_kpis)} checked={checked} "
            f"mismatches={mismatch_count} unchecked={sum(unchecked.values())} ({reasons})"
        )
        if not complete:
            detail += (
                f"; grid incomplete: total_rows={total_rows} total_columns={total_columns} "
                f"detail_rows={len(detail_rows)} column_fields={len(column_aggs)}"
            )
        if mismatches:
            detail += "; " + "; ".join(mismatches)
        if mismatch_count:
            status: Status = "fail"
        elif not complete:
            status = "warn"
        else:
            status = "pass"
        return [CheckResult("percentage_contributions", status, detail)]

    def _reference_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        display = copy.deepcopy(payload.get("display_metadata") or {})
        for key in (
            "row_aggregation",
            "row_grandtotal_aggregation",
            "row_subtotal_aggregation",
        ):
            display.pop(key, None)
        reference: dict[str, Any] = {
            "component": "tiles",
            "filters": copy.deepcopy(payload["filters"]),
            "aggregation_levels": copy.deepcopy(payload["aggregation_levels"]),
            "kpis": list(payload["kpis"]),
            "kpi_filters": copy.deepcopy(payload.get("kpi_filters") or {}),
            "display_metadata": display,
            "cross_filters": copy.deepcopy(payload["cross_filters"]),
            "mode": list(payload["mode"]),
        }
        if "currency_code" in payload:
            reference["currency_code"] = payload["currency_code"]
        return reference

    @staticmethod
    def _row_map_key(row: dict[str, Any], attrs: tuple[str, ...]) -> tuple[Any, ...]:
        return tuple(row.get(attr) for attr in attrs)

    @staticmethod
    def _mapping(row: dict[str, Any], field_name: str, period: str | None = None) -> dict[str, Any]:
        value = row.get(field_name)
        if period is not None:
            value = value.get(period) if isinstance(value, dict) else None
        return value if isinstance(value, dict) else {}

    def _reference_compare(
        self,
        payload: dict[str, Any],
        grid_rows: list[dict[str, Any]] | None,
    ) -> list[CheckResult]:
        if grid_rows is None:
            return [CheckResult("grid_vs_tiles", "fail", "grid rows unavailable")]
        response = self.client.post(
            self.ENDPOINT,
            self._reference_payload(payload),
            params=self._query_params(),
            timeout=self.REQUEST_TIMEOUT_SECONDS,
        )
        if not response.ok:
            return [
                CheckResult(
                    "grid_vs_tiles",
                    "fail",
                    f"tiles reference request failed (HTTP {response.status_code})",
                )
            ]
        ref_payload = response.payload if isinstance(response.payload, dict) else {}
        raw_data = ref_payload.get("data")
        if not isinstance(raw_data, list):
            return [
                CheckResult(
                    "grid_vs_tiles",
                    "fail",
                    "tiles reference returned invalid data (expected list)",
                )
            ]
        ref_rows = [
            row
            for row in raw_data
            if isinstance(row, dict)
            and not isinstance(row.get("kpi_formula_description"), dict)
            and row.get("_row_type", "detail") == "detail"
        ]
        attrs = tuple(self._active_fields)
        grid_detail = [row for row in grid_rows if row.get("_row_type", "detail") == "detail"]
        if not grid_detail and not ref_rows:
            status: Status = "warn" if self._active_filters_selected else "fail"
            return [
                CheckResult(
                    "grid_vs_tiles",
                    status,
                    "grid and tiles both returned no rows",
                )
            ]
        if not grid_detail:
            return [
                CheckResult(
                    "grid_vs_tiles",
                    "fail",
                    f"grid returned no rows; tiles returned {len(ref_rows)} row(s)",
                )
            ]
        if not ref_rows:
            return [
                CheckResult(
                    "grid_vs_tiles",
                    "fail",
                    f"tiles returned no rows; grid returned {len(grid_detail)} row(s)",
                )
            ]
        grid_map = {self._row_map_key(row, attrs): row for row in grid_detail}
        ref_map = {self._row_map_key(row, attrs): row for row in ref_rows}
        keys = list(dict.fromkeys([*grid_map, *ref_map]))
        mismatches: list[str] = []
        reference_calc_fields = ("absolute_deviations", "percentage_deviations")
        for key in keys:
            left = grid_map.get(key, {})
            right = ref_map.get(key, {})
            for field_name in ("timeline", "compare_timelines", *reference_calc_fields):
                if field_name == "timeline":
                    left_values = self._mapping(left, "timeline")
                    right_values = self._mapping(right, "timeline")
                    for kpi in payload["kpis"]:
                        lv = left_values.get(kpi)
                        rv = right_values.get(kpi)
                        if lv is None and rv is None:
                            continue
                        if is_finite_number(lv) and is_finite_number(rv):
                            if math.isclose(
                                float(lv), float(rv), rel_tol=TOLERANCE_REL, abs_tol=TOLERANCE_ABS
                            ):
                                continue
                        if len(mismatches) < MAX_MISMATCHES_SHOWN:
                            mismatches.append(
                                f"{key} timeline.{kpi}: grid={lv} tiles={rv}"
                            )
                    continue
                left_map = self._mapping(left, field_name)
                right_map = self._mapping(right, field_name)
                if field_name in reference_calc_fields and not left_map and not right_map:
                    continue
                for period in dict.fromkeys([*left_map, *right_map]):
                    left_values = self._mapping(left, field_name, period)
                    right_values = self._mapping(right, field_name, period)
                    for kpi in payload["kpis"]:
                        lv = left_values.get(kpi)
                        rv = right_values.get(kpi)
                        if lv is None and rv is None:
                            continue
                        if is_finite_number(lv) and is_finite_number(rv):
                            if math.isclose(
                                float(lv), float(rv), rel_tol=TOLERANCE_REL, abs_tol=TOLERANCE_ABS
                            ):
                                continue
                        if len(mismatches) < MAX_MISMATCHES_SHOWN:
                            mismatches.append(
                                f"{key} {field_name}.{period}.{kpi}: grid={lv} tiles={rv}"
                            )
        if mismatches:
            return [CheckResult("grid_vs_tiles", "fail", "; ".join(mismatches[:MAX_MISMATCHES_SHOWN]))]
        return [
            CheckResult(
                "grid_vs_tiles",
                "pass",
                f"{len(keys)} rows x {len(payload['kpis'])} KPIs match tiles",
            )
        ]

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
        if isinstance(response.payload, dict):
            for key in ("total_count", "grid_metadata"):
                if key in response.payload:
                    summary[key] = response.payload[key]
        return summary

    def _execute(self, config: GridConfig, *, lenient: bool = False) -> _GridExecution:
        payload = self._validate_config(config)
        response = self._request(payload)
        checks, rows = self.validate(
            response,
            expected_kpis=list(config.kpis),
            compare_periods=self._compare_periods(payload),
            required_kpis=list(config.kpis),
            timeline_payload=payload["filters"]["timeline"],
            lenient=lenient,
        )
        if rows is not None:
            checks.extend(self._reference_compare(payload, rows))
        return _GridExecution(config=config, payload=payload, response=response, checks=checks, rows=rows)

    def _low_level_fields(self) -> list[GridField]:
        fields = self._fields()
        hierarchy = [item for item in fields if item.kind == "hierarchy"]
        product = [item for item in hierarchy if item.dimension == "product"]
        store = [item for item in hierarchy if item.dimension == "store"]
        selected: list[GridField] = []
        pools = (
            product[:2],
            store[:2],
            [item for item in fields if item.kind == "custom"][:4],
        )
        for pool in pools:
            for item in pool:
                if item not in selected:
                    selected.append(item)
        if not selected:
            selected = fields
        return selected

    def _baseline_config(self) -> GridConfig:
        fields = self._fields()
        product = [
            item.name for item in fields if item.kind == "hierarchy" and item.dimension == "product"
        ]
        store = [
            item.name for item in fields if item.kind == "hierarchy" and item.dimension == "store"
        ]
        rows: list[str] = []
        for name in product[:2]:
            rows.append(name)
        if not rows:
            rows = [item.name for item in fields[:1]]
        columns: list[str] = []
        for name in store[:1]:
            if name not in rows:
                columns.append(name)
        if not columns:
            columns = [item.name for item in fields if item.name not in rows][:1]
        if not columns:
            raise DiscoveryError("grid requires at least two distinct fields")
        return GridConfig(
            rows=tuple(rows),
            columns=tuple(columns),
            kpis=(self._kpi_names()[0],),
        )

    def _summary_checks(self, checks: list[CheckResult], label: str) -> CheckResult:
        failed = [check for check in checks if check.status == "fail"]
        warned = [check for check in checks if check.status == "warn"]
        if failed:
            return CheckResult(label, "fail", f"failed={len(failed)}: {failed[0].name}: {failed[0].detail[:120]}")
        if warned:
            return CheckResult(label, "warn", f"warned={len(warned)}")
        return CheckResult(label, "pass", "all checks passed")

    @staticmethod
    def _scenario_result(
        name: str,
        execution: _GridExecution,
        started: float,
        component: GridComponent,
    ) -> ScenarioResult:
        return ScenarioResult(
            name=name,
            checks=execution.checks,
            duration_ms=(time.perf_counter() - started) * 1000,
            request=component._request_summary(execution.payload),
            response=component._response_summary(execution.response, execution.rows or []),
            details=[
                {
                    "rows": list(execution.config.rows),
                    "columns": list(execution.config.columns),
                    "kpis": list(execution.config.kpis),
                    "filters": {
                        key: list(values)
                        for key, values in execution.config.selected_filters.items()
                    },
                    "status": execution.status,
                }
            ],
        )

    def run_baseline(self) -> ScenarioResult:
        started = time.perf_counter()
        execution = self._execute(self._baseline_config())
        self._baseline_execution = execution
        return self._scenario_result("baseline", execution, started, self)

    def run_all_kpis(self) -> ScenarioResult:
        started = time.perf_counter()
        config = self._baseline_config()
        all_kpis = self._kpi_names()
        config = GridConfig(
            rows=config.rows,
            columns=config.columns,
            kpis=tuple(all_kpis),
        )
        execution = self._execute(config)
        return self._scenario_result("all-kpis", execution, started, self)

    def _filter_candidates(self) -> list[GridField]:
        catalog = self.discovery.filters()
        fields = self._field_map()
        candidates: list[GridField] = []
        for dimension in catalog.dimensions():
            for name in catalog.cascaded_attributes(dimension)[:2]:
                if name in fields:
                    candidates.append(fields[name])
        for row in catalog.non_cascaded_rows():
            if row.column_name in fields:
                candidates.append(fields[row.column_name])
        return candidates or [item for item in self._fields() if item.kind != "time"]

    def _options_for_field(self, field: GridField) -> list[Any]:
        if field.kind == "hierarchy":
            return list(self.discovery.cross_filter_options(field.dimension, field.name))
        custom = self.discovery.custom_filter_options()
        return list(custom.get(field.name, []))

    def _random_filters(self, exclude: set[str] | None = None) -> dict[str, tuple[Any, ...]]:
        excluded = exclude or set()
        candidates = [
            item for item in self._filter_candidates() if item.name not in excluded
        ]
        if not candidates:
            return {}
        count = random.randint(1, min(2, len(candidates)))
        selected: dict[str, tuple[Any, ...]] = {}
        for candidate in random.sample(candidates, count):
            try:
                values = self._options_for_field(candidate)
            except Exception:
                continue
            cleaned = [
                value
                for value in values
                if value is not None
                and (
                    not isinstance(value, str)
                    or (value.strip() and value.strip().upper() != "NA")
                )
            ]
            if cleaned:
                selected[candidate.name] = (random.choice(cleaned),)
        return selected

    def _chart_signature(self, rows: list[dict[str, Any]] | None, config: GridConfig) -> list[tuple[Any, ...]]:
        if not rows:
            return []
        attrs = tuple([*config.rows, *config.columns])
        signature: list[tuple[Any, ...]] = []
        for row in rows:
            if row.get("_row_type", "detail") != "detail":
                continue
            timeline = row.get("timeline") if isinstance(row.get("timeline"), dict) else {}
            signature.append(
                (
                    tuple(row.get(attr) for attr in attrs),
                    *[timeline.get(kpi) for kpi in config.kpis],
                )
            )
        return sorted(signature, key=lambda item: str(item[0]))

    def run_filtered(self) -> ScenarioResult:
        started = time.perf_counter()
        baseline = self._baseline_execution or self._execute(self._baseline_config())
        self._baseline_execution = baseline
        selected = self._random_filters(set(baseline.config.rows) | set(baseline.config.columns))
        if not selected:
            return ScenarioResult(
                name="filtered",
                checks=[CheckResult("filter_selected", "fail", "no filter option available")],
                duration_ms=(time.perf_counter() - started) * 1000,
            )
        config = GridConfig(
            rows=baseline.config.rows,
            columns=baseline.config.columns,
            kpis=baseline.config.kpis,
            selected_filters=selected,
        )
        execution = self._execute(config, lenient=True)
        checks = list(execution.checks)
        checks.append(
            CheckResult(
                "filter_selected",
                "pass",
                "; ".join(f"{name}={list(values)!r}" for name, values in selected.items()),
            )
        )
        if baseline.rows is not None and execution.rows is not None:
            same = self._chart_signature(baseline.rows, baseline.config) == self._chart_signature(
                execution.rows, execution.config
            )
            checks.append(
                CheckResult(
                    "filter_changes_values",
                    "warn" if same else "pass",
                    "grid values identical to baseline" if same else "grid values changed vs baseline",
                )
            )
        execution = _GridExecution(
            config=execution.config,
            payload=execution.payload,
            response=execution.response,
            checks=checks,
            rows=execution.rows,
        )
        result = self._scenario_result("filtered", execution, started, self)
        result.details[0]["filters"] = {name: list(values) for name, values in selected.items()}
        return result

    def run_all_filters(self) -> ScenarioResult:
        started = time.perf_counter()
        config = self._baseline_config()
        execution = self._execute(config)
        completeness = self._payload_completeness_checks(execution.payload, list(config.kpis))
        checks = [*completeness, *execution.checks]
        execution = _GridExecution(
            config=execution.config,
            payload=execution.payload,
            response=execution.response,
            checks=checks,
            rows=execution.rows,
        )
        return self._scenario_result("all-filters", execution, started, self)

    def run_grid_random(self) -> ScenarioResult:
        started = time.perf_counter()
        fields = self._low_level_fields()
        kpis = self._kpi_names()
        details: list[dict[str, Any]] = []
        aggregate_checks: list[CheckResult] = []
        runs = 3
        for index in range(runs):
            if len(fields) < 2:
                aggregate_checks.append(
                    CheckResult(f"grid_random[{index}]", "fail", "not enough fields for grid")
                )
                continue
            choose_count = random.randint(2, min(6, len(fields)))
            chosen = random.sample(fields, choose_count)
            row_count = random.randint(1, min(MAX_ROW_FIELDS, len(chosen) - 1))
            rows = tuple(item.name for item in chosen[:row_count])
            remaining = [item for item in chosen if item.name not in rows]
            col_count = random.randint(1, min(MAX_COLUMN_FIELDS, len(remaining)))
            columns = tuple(item.name for item in remaining[:col_count])
            kpi_count = random.randint(1, min(4, len(kpis)))
            selected_kpis = tuple(random.sample(kpis, kpi_count))
            selected_filters = self._random_filters(set(rows) | set(columns))
            config = GridConfig(
                rows=rows,
                columns=columns,
                kpis=selected_kpis,
                selected_filters=selected_filters,
            )
            try:
                execution = self._execute(config, lenient=True)
            except (ValueError, DiscoveryError) as exc:
                aggregate_checks.append(CheckResult(f"grid_random[{index}]", "fail", str(exc)))
                details.append(
                    {
                        "rows": list(rows),
                        "columns": list(columns),
                        "kpis": list(selected_kpis),
                        "status": "fail",
                        "detail": str(exc),
                    }
                )
                continue
            status = execution.status
            aggregate_checks.append(self._summary_checks(execution.checks, f"grid_random[{index}]"))
            details.append(
                {
                    "rows": list(rows),
                    "columns": list(columns),
                    "kpis": list(selected_kpis),
                    "filters": {name: list(values) for name, values in selected_filters.items()},
                    "status": status,
                    "detail": "; ".join(
                        f"{check.name}: {check.detail[:100]}"
                        for check in execution.checks
                        if check.status != "pass"
                    )[:300],
                }
            )
        result_status = "fail" if any(c.status == "fail" for c in aggregate_checks) else (
            "warn" if any(c.status == "warn" for c in aggregate_checks) else "pass"
        )
        failed_count = sum(1 for check in aggregate_checks if check.status == "fail")
        return ScenarioResult(
            name="grid-random",
            checks=[
                CheckResult(
                    "grid_random_configs",
                    result_status,
                    f"{runs} random grid configurations executed; failed={failed_count}",
                ),
                *aggregate_checks,
            ],
            duration_ms=(time.perf_counter() - started) * 1000,
            request={"endpoint": self.ENDPOINT, "component": self.component, "runs": runs},
            response={"runs": runs},
            details=details,
        )

    def run_grid_sweep(self) -> ScenarioResult:
        started = time.perf_counter()
        fields = self._fields()
        hierarchy_fields = [item for item in fields if item.kind == "hierarchy"]
        product_anchor = next(
            (item.name for item in hierarchy_fields if item.dimension == "product"),
            fields[0].name if fields else None,
        )
        store_anchor = next(
            (item.name for item in hierarchy_fields if item.dimension == "store"),
            product_anchor,
        )
        if not product_anchor:
            raise DiscoveryError("grid sweep requires at least one field")
        kpi = self._kpi_names()[0]
        details: list[dict[str, Any]] = []
        failures: list[str] = []
        covered_rows: set[str] = set()
        covered_columns: set[str] = set()
        covered_filters: set[str] = set()
        for field_item in fields:
            name = field_item.name
            row_status = "skipped"
            col_status = "skipped"
            filter_status = "skipped"
            filter_option: Any = None
            # as row
            row_config = None
            try:
                column_anchor = store_anchor if store_anchor != name else product_anchor
                rows = [name]
                columns = [column_anchor] if column_anchor and column_anchor != name else []
                if not columns:
                    other = next((item.name for item in fields if item.name != name), None)
                    columns = [other] if other else []
                if columns:
                    row_config = GridConfig(rows=tuple(rows), columns=tuple(columns), kpis=(kpi,))
                    exec_row = self._execute(row_config, lenient=True)
                    row_status = exec_row.status
                    covered_rows.add(name)
                    if exec_row.status == "fail":
                        failures.append(f"{name} as row")
                else:
                    row_status = "warn"
            except Exception as exc:
                row_status = "fail"
                failures.append(f"{name} as row: {exc}")
            # as column
            try:
                excluding = [item.name for item in fields if item.name != name]
                row_anchor = product_anchor if product_anchor != name else (excluding[0] if excluding else None)
                if row_anchor:
                    col_config = GridConfig(rows=(row_anchor,), columns=(name,), kpis=(kpi,))
                    exec_col = self._execute(col_config, lenient=True)
                    col_status = exec_col.status
                    covered_columns.add(name)
                    if exec_col.status == "fail":
                        failures.append(f"{name} as column")
                else:
                    col_status = "warn"
            except Exception as exc:
                col_status = "fail"
                failures.append(f"{name} as column: {exc}")
            # as filter (non-time fields only)
            if field_item.kind != "time":
                try:
                    values = self._options_for_field(field_item)
                    cleaned = [
                        value
                        for value in values
                        if value is not None
                        and (
                            not isinstance(value, str)
                            or (value.strip() and value.strip().upper() != "NA")
                        )
                    ]
                    if cleaned:
                        filter_option = random.choice(cleaned)
                        anchor_col = store_anchor if store_anchor != name else product_anchor
                        if anchor_col == name:
                            anchor_col = next((item.name for item in fields if item.name != name), anchor_col)
                        if anchor_col != name:
                            filt_config = GridConfig(
                                rows=(product_anchor if product_anchor != name else anchor_col,),
                                columns=(anchor_col,),
                                kpis=(kpi,),
                                selected_filters={name: (filter_option,)},
                            )
                            exec_filter = self._execute(filt_config, lenient=True)
                            filter_status = exec_filter.status
                            covered_filters.add(name)
                            if exec_filter.status == "fail":
                                failures.append(f"{name} as filter")
                    else:
                        filter_status = "warn"
                except Exception:
                    filter_status = "warn"
            details.append(
                {
                    "field": name,
                    "label": field_item.label,
                    "dimension": field_item.dimension,
                    "kind": field_item.kind,
                    "as_row": row_status,
                    "as_column": col_status,
                    "as_filter": filter_status,
                    "filter_option": filter_option,
                    "status": "fail" if "fail" in (row_status, col_status, filter_status) else (
                        "warn" if "warn" in (row_status, col_status, filter_status) else "pass"
                    ),
                }
            )
        filterable = {item.name for item in fields if item.kind != "time"}
        missing_rows = sorted(item.name for item in fields if item.name not in covered_rows)
        missing_columns = sorted(item.name for item in fields if item.name not in covered_columns)
        missing_filters = sorted(filterable - covered_filters)
        coverage_status: Status = "pass"
        if failures:
            coverage_status = "fail"
        elif missing_rows or missing_columns or missing_filters:
            coverage_status = "warn"
        return ScenarioResult(
            name="grid-sweep",
            checks=[
                CheckResult(
                    "field_coverage",
                    coverage_status,
                    f"fields={len(fields)} row={len(covered_rows)}/{len(fields)} "
                    f"column={len(covered_columns)}/{len(fields)} "
                    f"filter={len(covered_filters)}/{len(filterable)}"
                    + (f" failures={failures[:3]}" if failures else ""),
                )
            ],
            duration_ms=(time.perf_counter() - started) * 1000,
            request={"endpoint": self.ENDPOINT, "component": self.component, "fields": len(fields)},
            response={"fields": len(fields), "failures": len(failures)},
            details=details,
        )

    def run_scenario(self, scenario: str) -> ScenarioResult:
        if scenario == "grid-random":
            return self.run_grid_random()
        if scenario == "grid-sweep":
            return self.run_grid_sweep()
        return super().run_scenario(scenario)
