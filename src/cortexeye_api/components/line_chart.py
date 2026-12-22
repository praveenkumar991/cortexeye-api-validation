"""Line-chart component (daily kpi-data rows grouped by fiscal week)."""

from __future__ import annotations

import copy
import math
import time
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

from ..api_client import ApiResponse
from ..results import CheckResult, ScenarioResult, Status
from ..validators import (
    check_http_status,
    check_kpi_echo,
    is_count,
    is_finite_number,
    mappings_match,
)
from .kpi_data import KpiDataComponent
from .support import downgrade_compare_failures

_START_OF_WEEK = {
    "mo": 0,
    "mon": 0,
    "monday": 0,
    "tu": 1,
    "tue": 1,
    "tuesday": 1,
    "we": 2,
    "wed": 2,
    "wednesday": 2,
    "th": 3,
    "thu": 3,
    "thursday": 3,
    "fr": 4,
    "fri": 4,
    "friday": 4,
    "sa": 5,
    "sat": 5,
    "saturday": 5,
    "su": 6,
    "sun": 6,
    "sunday": 6,
}


class LineChartComponent(KpiDataComponent):
    """Line-chart kpi-data rows grouped by fiscal day or fiscal week."""

    name = "line-chart"
    component = "line-chart"
    aggregation_levels: dict[str, Any] = {
        "product_hierarchy": [],
        "store_hierarchy": [],
        "timeline": "date_id",
    }
    mode = ("date_id",)
    query_params: dict[str, Any] = {"limit": 100, "offset": 0}
    timeline_granularities = ("date_id", "week_id")
    ALWAYS_SCENARIOS = ("timelines",)
    check_formula_metadata = False
    non_kpi_timeline_keys = frozenset({"events"})

    def __init__(self, client: Any, discovery: Any) -> None:
        super().__init__(client, discovery)
        self._granularity = "date_id"

    def _aggregation_levels(self) -> dict[str, Any]:
        levels = copy.deepcopy(self.aggregation_levels)
        levels["timeline"] = self._granularity
        return levels

    def _country_hierarchy(self) -> str | None:
        try:
            catalog = self.discovery.filters()
        except AttributeError:
            return None
        rows = catalog.cascaded_rows("store")
        for row in rows:
            if row.extra.get("is_country"):
                return row.column_name
        return rows[0].column_name if rows else None

    def _extra_payload_fields(self, aggregation_levels: dict[str, Any]) -> dict[str, Any]:
        country = self._country_hierarchy()
        if not country:
            return {}
        return {"flags": {"country_hierarchy": country}}

    def _query_params(self) -> dict[str, Any]:
        return dict(self.query_params)

    def _request(self, payload: dict[str, Any]) -> ApiResponse:
        params = self._query_params()
        limit = params.get("limit")
        if not isinstance(limit, int) or limit <= 0:
            return super()._request(payload)
        rows: list[Any] = []
        offset = 0
        combined_payload: dict[str, Any] | None = None
        total_count: Any = None
        elapsed_ms = 0.0
        pages = 0
        while True:
            page_params = {**params, "offset": offset}
            response = self.client.post(
                self.ENDPOINT,
                payload,
                params=page_params,
                timeout=self.REQUEST_TIMEOUT_SECONDS,
            )
            elapsed_ms += response.elapsed_ms
            if not response.ok or not isinstance(response.payload, dict):
                return response if pages == 0 else ApiResponse(
                    status_code=response.status_code,
                    elapsed_ms=elapsed_ms,
                    payload=combined_payload,
                    text=response.text,
                )
            page_rows = response.payload.get("data")
            if not isinstance(page_rows, list):
                return response if pages == 0 else ApiResponse(
                    status_code=response.status_code,
                    elapsed_ms=elapsed_ms,
                    payload=combined_payload,
                    text=response.text,
                )
            if combined_payload is None:
                combined_payload = copy.deepcopy(response.payload)
                total_count = combined_payload.get("total_count")
            rows.extend(page_rows)
            pages += 1
            if not page_rows or len(page_rows) < limit:
                break
            if is_count(total_count) and len(rows) >= total_count:
                break
            if not is_count(total_count):
                break
            offset += limit
        combined_payload = combined_payload or {}
        combined_payload["data"] = rows
        combined_payload["total_count"] = total_count if is_count(total_count) else len(rows)
        return ApiResponse(
            status_code=200,
            elapsed_ms=elapsed_ms,
            payload=combined_payload,
            text="",
        )

    def _kpi_keys(self, timeline: dict[str, Any]) -> list[str]:
        return [key for key in timeline if key not in self.non_kpi_timeline_keys]

    def _returned_kpi_keys(self, data: Any) -> list[str]:
        rows = data if isinstance(data, list) else []
        if not rows:
            return []
        timeline = rows[0].get("timeline")
        if not isinstance(timeline, dict):
            return []
        return self._kpi_keys(timeline)

    def _extract_values(self, data: Any, kpi: str) -> dict[str, Any] | None:
        rows = data if isinstance(data, list) else []
        if not rows:
            return None

        def sum_field(getter) -> float | None:
            total = 0.0
            count = 0
            for row in rows:
                mapping = getter(row)
                if isinstance(mapping, dict):
                    value = mapping.get(kpi)
                    if is_finite_number(value):
                        total += float(value)
                        count += 1
            return total if count else None

        periods: list[str] = []
        for row in rows:
            compares = row.get("compare_timelines")
            if isinstance(compares, dict):
                for period in compares:
                    if period not in periods:
                        periods.append(period)

        def period_mapping(row: dict[str, Any], period: str) -> Any:
            compares = row.get("compare_timelines")
            return compares.get(period) if isinstance(compares, dict) else None

        return {
            "timeline": sum_field(lambda row: row.get("timeline")),
            "compare_timelines": {
                period: sum_field(lambda row, period=period: period_mapping(row, period))
                for period in periods
            },
        }

    def _start_of_week_index(self) -> int | None:
        raw = self.discovery.application_config().global_config.get("start_of_week")
        if not isinstance(raw, str):
            return None
        return _START_OF_WEEK.get(raw.strip().lower())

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
        rows = payload.get("data")
        if not isinstance(rows, list) or not rows:
            checks.append(CheckResult("response_shape", "fail", "data list missing or empty"))
            return checks, None
        total_count = payload.get("total_count")
        if not is_count(total_count) or total_count != len(rows):
            checks.append(
                CheckResult(
                    "response_shape",
                    "fail",
                    f"total_count={total_count!r} rows={len(rows)}",
                )
            )
        else:
            checks.append(
                CheckResult(
                    "response_shape",
                    "pass",
                    f"rows={len(rows)} total_count={total_count}",
                )
            )
        bad_rows = [
            index
            for index, row in enumerate(rows)
            if not isinstance(row, dict)
            or not isinstance(row.get("timeline"), dict)
            or not row["timeline"]
        ]
        if bad_rows:
            checks.append(
                CheckResult(
                    "row_shape",
                    "fail",
                    f"{len(bad_rows)} row(s) missing timeline; first indices={bad_rows[:5]}",
                )
            )
            return checks, None
        checks.append(CheckResult("row_shape", "pass", f"{len(rows)} rows with timeline dict"))

        first_timeline = rows[0]["timeline"]
        first_kpis = self._kpi_keys(first_timeline)
        kpi_view = {key: first_timeline[key] for key in first_kpis}
        checks.extend(
            check_kpi_echo(
                kpi_view,
                expected_kpis,
                required_kpis=required_kpis,
                missing_expected_status=missing_expected_status,
            )
        )

        for metadata_key in sorted(self.non_kpi_timeline_keys):
            present_rows = [row for row in rows if metadata_key in row["timeline"]]
            if not present_rows:
                continue
            non_list = sum(
                1
                for row in present_rows
                if not isinstance(row["timeline"][metadata_key], list)
            )
            checks.append(
                CheckResult(
                    f"{metadata_key}_field",
                    "pass" if non_list == 0 else "fail",
                    f"non-list {metadata_key} in {non_list} row(s)",
                )
            )

        inconsistent_rows = sum(
            1 for row in rows if set(self._kpi_keys(row["timeline"])) != set(first_kpis)
        )
        checks.append(
            CheckResult(
                "kpi_key_consistency",
                "pass" if inconsistent_rows == 0 else "fail",
                f"rows with different KPI key sets={inconsistent_rows}",
            )
        )

        invalid, nulls = self._series_stats(
            rows,
            first_kpis,
            lambda row, key: row["timeline"].get(key),
        )
        total_nulls = sum(nulls.values())
        if invalid:
            status: Status = "fail"
            detail = f"non-numeric: {', '.join(invalid[:10])}"
        elif total_nulls:
            status = "warn"
            null_kpis = [key for key in first_kpis if nulls[key] > 0]
            detail = (
                f"{total_nulls} null cell(s) across {len(null_kpis)} KPI(s) in {len(rows)} rows "
                f"(sparse: {', '.join(null_kpis[:5])})"
            )
        else:
            status = "pass"
            detail = f"{len(rows) * len(first_kpis)} values finite numeric"
        checks.append(CheckResult("timeline_values_numeric", status, detail))

        checks.extend(
            self._validate_compare_periods(
                rows,
                first_kpis,
                compare_periods,
            )
        )
        checks.extend(
            self._validate_dates(rows, total_count, timeline_payload)
        )
        if lenient:
            checks = downgrade_compare_failures(checks, "date_coverage")
        return checks, rows

    def _series_stats(
        self,
        rows: list[dict[str, Any]],
        keys: list[str],
        getter: Callable[[dict[str, Any], str], Any],
    ) -> tuple[list[str], dict[str, int]]:
        invalid: list[str] = []
        nulls = {key: 0 for key in keys}
        for row_index, row in enumerate(rows):
            for key in keys:
                value = getter(row, key)
                if value is None:
                    nulls[key] += 1
                elif not is_finite_number(value):
                    if len(invalid) < 10:
                        invalid.append(f"row{row_index}.{key}={value!r}")
        return invalid, nulls

    def _validate_compare_periods(
        self,
        rows: list[dict[str, Any]],
        first_kpis: list[str],
        compare_periods: list[str],
    ) -> list[CheckResult]:
        checks: list[CheckResult] = []
        if not compare_periods:
            return [CheckResult("compare_periods_present", "pass", "no compare periods configured")]
        nullable = self._nullable_periods()
        first_kpi_set = set(first_kpis)
        missing_rows: list[str] = []
        key_mismatch_rows: list[str] = []
        numeric_errors: dict[str, list[str]] = {period: [] for period in compare_periods}
        nulls_by_period: dict[str, dict[str, int]] = {
            period: {key: 0 for key in first_kpis} for period in compare_periods
        }
        compare_timeline_mismatch: list[str] = []

        for row_index, row in enumerate(rows):
            compare_timelines = row.get("compare_timelines")
            if not isinstance(compare_timelines, dict):
                missing_rows.append(f"row{row_index}:missing compare_timelines")
                continue
            for period in compare_periods:
                values = compare_timelines.get(period)
                if not isinstance(values, dict) or not values:
                    missing_rows.append(f"row{row_index}:{period}")
                    continue
                if set(values) != first_kpi_set:
                    key_mismatch_rows.append(f"row{row_index}:{period}")
                    continue
                for key in first_kpis:
                    value = values.get(key)
                    if value is None:
                        nulls_by_period[period][key] += 1
                        continue
                    if not is_finite_number(value):
                        if len(numeric_errors[period]) < 10:
                            numeric_errors[period].append(f"row{row_index}.{key}={value!r}")
            compare_timeline = row.get("compare_timeline")
            matched = isinstance(compare_timeline, dict) and any(
                isinstance(compare_timelines.get(period), dict)
                and mappings_match(compare_timeline, compare_timelines[period])
                for period in compare_periods
            )
            if not matched:
                compare_timeline_mismatch.append(f"row{row_index}")

        checks.append(
            CheckResult(
                "compare_periods_present",
                "pass" if not missing_rows else "fail",
                f"periods={','.join(compare_periods)}"
                if not missing_rows
                else f"{len(missing_rows)} row/period missing: {', '.join(missing_rows[:5])}",
            )
        )
        checks.append(
            CheckResult(
                "compare_period_keys",
                "pass" if not key_mismatch_rows else "fail",
                "all compare period KPI keys match timeline"
                if not key_mismatch_rows
                else f"{len(key_mismatch_rows)} mismatched: {', '.join(key_mismatch_rows[:5])}",
            )
        )
        for period in compare_periods:
            errors = numeric_errors[period]
            nulls = nulls_by_period[period]
            total_nulls = sum(nulls.values())
            if errors:
                status: Status = "fail"
                detail = f"non-numeric: {', '.join(errors[:10])}"
            elif period in nullable:
                status = "pass"
                detail = f"{len(rows)} rows numeric; {total_nulls} null(s) allowed"
            elif total_nulls:
                status = "warn"
                null_kpis = [key for key in first_kpis if nulls[key] > 0]
                detail = (
                    f"{total_nulls} null cell(s) across {len(null_kpis)} KPI(s) "
                    f"(sparse: {', '.join(null_kpis[:5])})"
                )
            else:
                status = "pass"
                detail = f"{len(rows)} rows numeric"
            checks.append(
                CheckResult(f"compare_period[{period}]_numeric", status, detail)
            )
        checks.append(
            CheckResult(
                "compare_timeline_matches_period",
                "pass" if not compare_timeline_mismatch else "fail",
                "every row compare_timeline matches a requested compare period"
                if not compare_timeline_mismatch
                else f"{len(compare_timeline_mismatch)} rows mismatch: {compare_timeline_mismatch[:5]}",
            )
        )
        return checks

    def _validate_dates(
        self,
        rows: list[dict[str, Any]],
        total_count: Any,
        timeline_payload: dict[str, Any] | None,
    ) -> list[CheckResult]:
        if self._granularity == "week_id":
            return self._validate_weeks(rows, total_count, timeline_payload)
        checks: list[CheckResult] = []
        parsed: list[tuple[date, date, date]] = []
        invalid_rows: list[str] = []
        for row_index, row in enumerate(rows):
            try:
                day = date.fromisoformat(str(row["date_id"]))
                week_start = date.fromisoformat(str(row["week_start_date"]))
                week_end = date.fromisoformat(str(row["week_end_date"]))
            except (KeyError, ValueError):
                if len(invalid_rows) < 10:
                    invalid_rows.append(f"row{row_index}")
                continue
            parsed.append((day, week_start, week_end))
        if invalid_rows or len(parsed) != len(rows):
            checks.append(
                CheckResult(
                    "date_fields",
                    "fail",
                    f"{len(rows) - len(parsed)} row(s) with invalid/missing dates: {', '.join(invalid_rows[:10])}",
                )
            )
            return checks
        checks.append(CheckResult("date_fields", "pass", f"{len(parsed)} rows parsed ISO dates"))

        bound_errors: list[str] = []
        for row_index, (day, week_start, week_end) in enumerate(parsed):
            if not (week_start <= day <= week_end) or week_end != week_start + timedelta(days=6):
                bound_errors.append(f"row{row_index}:{week_start}..{day}..{week_end}")
        checks.append(
            CheckResult(
                "week_bounds",
                "pass" if not bound_errors else "fail",
                "date_id within week and week span is 6 days"
                if not bound_errors
                else f"{len(bound_errors)} bad: {', '.join(bound_errors[:5])}",
            )
        )

        expected_weekday = self._start_of_week_index()
        if expected_weekday is not None:
            weekday_errors = [
                f"row{index}:{week_start.isoformat()}"
                for index, (_, week_start, _) in enumerate(parsed)
                if week_start.weekday() != expected_weekday
            ]
            checks.append(
                CheckResult(
                    "week_start_matches_config",
                    "pass" if not weekday_errors else "fail",
                    "every week_start_date matches configured start_of_week"
                    if not weekday_errors
                    else f"{len(weekday_errors)} bad: {', '.join(weekday_errors[:5])}",
                )
            )

        days = sorted(day for day, _, _ in parsed)
        duplicates = len(days) - len(set(days))
        contiguous = all(
            (days[index] - days[index - 1]).days == 1 for index in range(1, len(days))
        )
        expected_start = timeline_payload.get("start_date_id") if timeline_payload else None
        expected_end = timeline_payload.get("end_date_id") if timeline_payload else None
        problems: list[str] = []
        if duplicates:
            problems.append(f"duplicate date_ids={duplicates}")
        if not contiguous:
            problems.append("date_ids are not contiguous daily")
        if not is_count(total_count) or total_count != len(rows):
            problems.append(f"total_count={total_count!r} rows={len(rows)}")
        if expected_start and days[0].isoformat() != expected_start:
            problems.append(f"min date {days[0].isoformat()} != {expected_start}")
        if expected_end and days[-1].isoformat() != expected_end:
            problems.append(f"max date {days[-1].isoformat()} != {expected_end}")
        checks.append(
            CheckResult(
                "date_coverage",
                "pass" if not problems else "fail",
                f"{len(days)} unique contiguous dates {days[0].isoformat()}..{days[-1].isoformat()}"
                if not problems
                else "; ".join(problems),
            )
        )
        return checks

    def _validate_weeks(
        self,
        rows: list[dict[str, Any]],
        total_count: Any,
        timeline_payload: dict[str, Any] | None,
    ) -> list[CheckResult]:
        checks: list[CheckResult] = []
        parsed: list[tuple[int, date, date]] = []
        invalid_rows: list[str] = []
        for row_index, row in enumerate(rows):
            week_id = row.get("week_id")
            if isinstance(week_id, bool) or not isinstance(week_id, int):
                if len(invalid_rows) < 10:
                    invalid_rows.append(f"row{row_index}:week_id")
                continue
            try:
                week_start = date.fromisoformat(str(row["week_start_date"]))
                week_end = date.fromisoformat(str(row["week_end_date"]))
            except (KeyError, ValueError):
                if len(invalid_rows) < 10:
                    invalid_rows.append(f"row{row_index}:dates")
                continue
            parsed.append((week_id, week_start, week_end))
        if invalid_rows or len(parsed) != len(rows):
            checks.append(
                CheckResult(
                    "week_fields",
                    "fail",
                    f"{len(rows) - len(parsed)} row(s) with invalid/missing week fields: "
                    f"{', '.join(invalid_rows[:10])}",
                )
            )
            return checks
        checks.append(CheckResult("week_fields", "pass", f"{len(parsed)} rows parsed week fields"))

        bound_errors = [
            f"row{index}:{start}..{end}"
            for index, (_, start, end) in enumerate(parsed)
            if end != start + timedelta(days=6)
        ]
        checks.append(
            CheckResult(
                "week_bounds",
                "pass" if not bound_errors else "fail",
                "every week spans 6 days"
                if not bound_errors
                else f"{len(bound_errors)} bad: {', '.join(bound_errors[:5])}",
            )
        )
        expected_weekday = self._start_of_week_index()
        if expected_weekday is not None:
            weekday_errors = [
                f"row{index}:{start.isoformat()}"
                for index, (_, start, _) in enumerate(parsed)
                if start.weekday() != expected_weekday
            ]
            checks.append(
                CheckResult(
                    "week_start_matches_config",
                    "pass" if not weekday_errors else "fail",
                    "every week_start_date matches configured start_of_week"
                    if not weekday_errors
                    else f"{len(weekday_errors)} bad: {', '.join(weekday_errors[:5])}",
                )
            )

        week_ids = [week_id for week_id, _, _ in parsed]
        starts = sorted(start for _, start, _ in parsed)
        problems: list[str] = []
        if len(week_ids) != len(set(week_ids)):
            problems.append(f"duplicate week_ids={len(week_ids) - len(set(week_ids))}")
        contiguous = all(
            (starts[index] - starts[index - 1]).days == 7 for index in range(1, len(starts))
        )
        if not contiguous:
            problems.append("week_start_date values are not contiguous weekly")
        if not is_count(total_count) or total_count != len(rows):
            problems.append(f"total_count={total_count!r} rows={len(rows)}")
        if timeline_payload:
            start_week = timeline_payload.get("start_week_id")
            end_week = timeline_payload.get("end_week_id")
            if is_count(start_week) and is_count(end_week):
                expected_ids = set(range(start_week, end_week + 1))
                if set(week_ids) != expected_ids:
                    missing = sorted(expected_ids - set(week_ids))[:5]
                    extra = sorted(set(week_ids) - expected_ids)[:5]
                    problems.append(f"week_ids mismatch missing={missing} extra={extra}")
            expected_start = timeline_payload.get("start_date_id")
            expected_end = timeline_payload.get("end_date_id")
            if expected_start and starts[0].isoformat() != expected_start:
                problems.append(f"first week_start {starts[0].isoformat()} != {expected_start}")
            if expected_end:
                try:
                    end_date = date.fromisoformat(str(expected_end))
                    if not (starts[-1] <= end_date <= starts[-1] + timedelta(days=6)):
                        problems.append(
                            f"timeline end {expected_end} outside last week "
                            f"{starts[-1].isoformat()}..{(starts[-1] + timedelta(days=6)).isoformat()}"
                        )
                except ValueError:
                    problems.append(f"invalid timeline end_date_id={expected_end!r}")
        checks.append(
            CheckResult(
                "week_coverage",
                "pass" if not problems else "fail",
                f"{len(starts)} contiguous weeks {starts[0].isoformat()}.."
                f"{(starts[-1] + timedelta(days=6)).isoformat()}"
                if not problems
                else "; ".join(problems),
            )
        )
        return checks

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
        if rows:
            dates = sorted(
                str(row.get("date_id") or row.get("week_start_date"))
                for row in rows
                if isinstance(row.get("date_id") or row.get("week_start_date"), str)
            )
            summary["rows"] = len(rows)
            summary["returned_kpis"] = len(returned_kpi_keys or self._returned_kpi_keys(rows))
            summary["date_range"] = [dates[0], dates[-1]] if dates else None
            if kpis:
                values = self._extract_values(rows, kpis[0]) if len(kpis) == 1 else None
                if isinstance(values, dict):
                    summary["sums"] = {kpis[0]: values.get("timeline")}
        if isinstance(response.payload, dict):
            summary["total_count"] = response.payload.get("total_count")
        return summary

    def run_timelines(self) -> ScenarioResult:
        started = time.perf_counter()
        kpi = self.discovery.kpis().baseline_key_for(self.component)
        checks: list[CheckResult] = []
        summaries: dict[str, Any] = {}
        granularity_requests: list[dict[str, Any]] = []
        tiles_values: dict[str, Any] | None = None
        for granularity in self.timeline_granularities:
            self._granularity = granularity
            payload = self.build_payload([kpi])
            response = self._request(payload)
            checks_granularity, data = self.validate(
                response,
                expected_kpis=[kpi],
                compare_periods=self._compare_periods(payload),
                required_kpis=[kpi],
                timeline_payload=payload["filters"]["timeline"],
            )
            checks.extend(
                CheckResult(
                    f"{granularity}.{check.name}",
                    check.status,
                    check.detail,
                )
                for check in checks_granularity
            )
            rows = data if isinstance(data, list) else []
            if data is not None and tiles_values is None:
                from .tiles import TilesComponent

                tiles = TilesComponent(self.client, self.discovery)
                tiles_payload = tiles.build_payload([kpi])
                tiles_response = tiles._request(tiles_payload)
                _, tiles_row = tiles.validate(
                    tiles_response,
                    expected_kpis=[kpi],
                    compare_periods=self._compare_periods(tiles_payload),
                    required_kpis=[kpi],
                    timeline_payload=tiles_payload["filters"]["timeline"],
                )
                tiles_values = tiles._extract_values(tiles_row, kpi) if tiles_row else None
            if data is not None:
                values = self._extract_values(rows, kpi)
                checks.append(
                    self._compare_line_sums(granularity, kpi, values, tiles_values)
                )
            summaries[granularity] = self._response_summary(
                response,
                rows,
                kpis=[kpi],
                returned_kpi_keys=self._returned_kpi_keys(rows),
            )
            granularity_requests.append(
                {
                    "granularity": granularity,
                    "flags": payload.get("flags"),
                    "query_params": self._query_params(),
                }
            )
        self._granularity = "date_id"
        return ScenarioResult(
            name="timelines",
            checks=checks,
            duration_ms=(time.perf_counter() - started) * 1000,
            request={
                "endpoint": self.ENDPOINT,
                "component": self.component,
                "kpi": kpi,
                "granularities": granularity_requests,
            },
            response={"granularities": summaries},
        )

    def _compare_line_sums(
        self,
        granularity: str,
        kpi: str,
        values: dict[str, Any] | None,
        tiles_values: dict[str, Any] | None,
    ) -> CheckResult:
        if not isinstance(values, dict) or not isinstance(tiles_values, dict):
            return CheckResult(
                f"{granularity}.line_chart_vs_tiles",
                "fail",
                "values unavailable for comparison",
            )
        mismatches: list[str] = []
        timeline_value = values.get("timeline")
        tiles_timeline = tiles_values.get("timeline")
        if not (
            is_finite_number(timeline_value)
            and is_finite_number(tiles_timeline)
            and math.isclose(
                float(timeline_value),
                float(tiles_timeline),
                rel_tol=1e-6,
                abs_tol=0.06,
            )
        ):
            mismatches.append(f"timeline.{kpi}: line={timeline_value} tiles={tiles_timeline}")
        compares = values.get("compare_timelines") or {}
        tiles_compares = tiles_values.get("compare_timelines") or {}
        for period in dict.fromkeys([*compares, *tiles_compares]):
            left = compares.get(period)
            right = tiles_compares.get(period)
            if left is None and right is None:
                continue
            if is_finite_number(left) and is_finite_number(right) and math.isclose(
                float(left), float(right), rel_tol=1e-6, abs_tol=0.06
            ):
                continue
            mismatches.append(f"compare_timelines.{period}.{kpi}: line={left} tiles={right}")
        if mismatches:
            return CheckResult(
                f"{granularity}.line_chart_vs_tiles",
                "fail",
                "; ".join(mismatches[:5]),
            )
        return CheckResult(
            f"{granularity}.line_chart_vs_tiles",
            "pass",
            f"{kpi} timeline + compare periods match tiles",
        )

    def run_scenario(self, scenario: str) -> ScenarioResult:
        if scenario == "timelines":
            return self.run_timelines()
        return super().run_scenario(scenario)
