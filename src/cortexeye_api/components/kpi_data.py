"""Shared base for kpi-data driven components (tiles, line-chart, ...)."""

from __future__ import annotations

import copy
import random
import time
from dataclasses import dataclass
from typing import Any

from ..api_client import ApiResponse, CortexEyeClient, TransportError
from ..discovery import Discovery, DiscoveryError
from ..results import CheckResult, ScenarioResult, Status
from ..timelines import plan_types
from ..validators import (
    check_compare_periods,
    check_filter_effect,
    check_formula_descriptions,
    check_http_status,
    check_kpi_echo,
    check_numeric_values,
    check_response_shape,
    check_total_count,
    check_value_consistency,
)
from .support import candidate_filter_values, downgrade_compare_failures

MAX_SUMMARY_KPIS = 5


@dataclass(frozen=True)
class BaselineResult:
    """Cached outcome of the component's baseline request."""

    kpi: str
    payload: dict[str, Any]
    response: ApiResponse
    checks: list[CheckResult]
    data: Any
    values: dict[str, Any] | None


class KpiDataComponent:
    """Base component for APIs that return KPI data (tiles, line-chart, ...)."""

    name = ""
    component = ""
    aggregation_levels: dict[str, Any] = {}
    mode: tuple[str, ...] = ("date_id",)
    check_formula_metadata = False
    include_currency = True
    check_single_kpi_consistency = True
    SCENARIOS = ("baseline", "all-kpis", "filtered", "all-filters")
    ENDPOINT = "/api/v1/cortexeye/be/kpi/kpi-data"
    REQUEST_TIMEOUT_SECONDS = 180

    def __init__(self, client: CortexEyeClient, discovery: Discovery) -> None:
        self.client = client
        self.discovery = discovery
        self._baseline: BaselineResult | None = None

    @property
    def baseline_kpi(self) -> str | None:
        return self._baseline.kpi if self._baseline else None

    @property
    def baseline_values(self) -> dict[str, Any] | None:
        return self._baseline.values if self._baseline else None

    def _aggregation_levels(self) -> dict[str, Any]:
        return copy.deepcopy(self.aggregation_levels)

    def _extra_payload_fields(self, aggregation_levels: dict[str, Any]) -> dict[str, Any]:
        return {}

    def _query_params(self) -> dict[str, Any]:
        return {}

    def build_payload(
        self,
        kpis: list[str],
        *,
        selected_filters: dict[str, list[Any]] | None = None,
    ) -> dict[str, Any]:
        timeline, compares = self.discovery.timeline()
        aggregation_levels = self._aggregation_levels()
        payload: dict[str, Any] = {
            "component": self.component,
            "filters": {"timeline": timeline, "compare_timelines": compares},
            "aggregation_levels": aggregation_levels,
            "kpis": list(kpis),
            "cross_filters": self.discovery.cross_filters(selected_filters),
            "mode": list(self.mode),
        }
        if self.include_currency:
            payload["currency_code"] = self.discovery.application_config().currency_code
        payload.update(self._extra_payload_fields(aggregation_levels))
        return payload

    def _compare_periods(self, payload: dict[str, Any]) -> list[str]:
        return [item["period_type"] for item in payload["filters"]["compare_timelines"]]

    def _nullable_periods(self) -> set[str]:
        return set(plan_types(self.discovery.application_config().global_config))

    def _request(self, payload: dict[str, Any]) -> ApiResponse:
        params = self._query_params()
        if params:
            return self.client.post(
                self.ENDPOINT, payload, params=params, timeout=self.REQUEST_TIMEOUT_SECONDS
            )
        return self.client.post(self.ENDPOINT, payload, timeout=self.REQUEST_TIMEOUT_SECONDS)

    def _request_summary(self, payload: dict[str, Any], **extra: Any) -> dict[str, Any]:
        filters = payload["filters"]
        summary: dict[str, Any] = {
            "endpoint": self.ENDPOINT,
            "component": payload["component"],
            "requested_kpi_count": len(payload["kpis"]),
            "currency_code": payload.get("currency_code"),
            "timeline": filters["timeline"],
            "compare_periods": self._compare_periods(payload),
        }
        if len(payload["kpis"]) <= MAX_SUMMARY_KPIS:
            summary["requested_kpis"] = list(payload["kpis"])
        summary.update(extra)
        return summary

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
        if isinstance(data, dict):
            timeline = data.get("timeline", {})
            summary["returned_kpis"] = (
                len(returned_kpi_keys) if returned_kpi_keys is not None else len(timeline)
            )
            if kpis:
                summary["values"] = {key: timeline.get(key) for key in kpis if key in timeline}
        if isinstance(response.payload, dict):
            summary["total_count"] = response.payload.get("total_count")
        return summary

    def _returned_kpi_keys(self, data: Any) -> list[str]:
        if isinstance(data, dict) and isinstance(data.get("timeline"), dict):
            return list(data["timeline"])
        return []

    def _extract_values(self, data: Any, kpi: str) -> dict[str, Any] | None:
        if not isinstance(data, dict):
            return None
        timeline = data.get("timeline") if isinstance(data.get("timeline"), dict) else {}
        compares = data.get("compare_timelines") if isinstance(data.get("compare_timelines"), dict) else {}
        return {
            "timeline": timeline.get(kpi),
            "compare_timelines": {
                period: values.get(kpi) if isinstance(values, dict) else None
                for period, values in compares.items()
            },
        }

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
        shape_checks, row = check_response_shape(response.payload)
        checks.extend(shape_checks)
        if row is None:
            return checks, None
        checks.append(check_total_count(response.payload))
        timeline = row["timeline"]
        checks.extend(
            check_kpi_echo(
                timeline,
                expected_kpis,
                required_kpis=required_kpis,
                missing_expected_status=missing_expected_status,
            )
        )
        checks.append(check_numeric_values("timeline_values_numeric", timeline))
        checks.extend(
            check_compare_periods(
                row,
                compare_periods,
                nullable_periods=self._nullable_periods(),
            )
        )
        if self.check_formula_metadata:
            checks.append(check_formula_descriptions(response.payload, list(timeline)))
        if lenient:
            checks = downgrade_compare_failures(checks)
        return checks, row

    def _baseline_kpi_keys(self) -> list[str]:
        return [self.discovery.kpis().baseline_key_for(self.component)]

    def _all_kpis_keys(self) -> list[str]:
        return self.discovery.kpis().keys_for_component(self.component)

    def _load_baseline(self) -> BaselineResult:
        if self._baseline is None:
            kpis = self._baseline_kpi_keys()
            kpi = kpis[0]
            payload = self.build_payload(kpis)
            response = self._request(payload)
            checks, data = self.validate(
                response,
                expected_kpis=kpis,
                compare_periods=self._compare_periods(payload),
                required_kpis=kpis,
                timeline_payload=payload["filters"]["timeline"],
            )
            self._baseline = BaselineResult(
                kpi=kpi,
                payload=payload,
                response=response,
                checks=checks,
                data=data,
                values=self._extract_values(data, kpi) if data is not None else None,
            )
        return self._baseline

    def _ensure_baseline(self) -> tuple[str, dict[str, Any] | None]:
        baseline = self._load_baseline()
        return baseline.kpi, baseline.values

    def _check_baseline_consistency(
        self,
        kpi: str,
        current_values: dict[str, Any] | None,
    ) -> CheckResult:
        baseline_values = self.baseline_values
        if not isinstance(baseline_values, dict) or not isinstance(current_values, dict):
            return CheckResult("single_vs_all_kpi_consistency", "fail", "baseline values unavailable")
        comparisons: list[tuple[str, Any, Any]] = [
            ("timeline", baseline_values.get("timeline"), current_values.get("timeline"))
        ]
        base_compares = baseline_values.get("compare_timelines")
        current_compares = current_values.get("compare_timelines")
        if isinstance(base_compares, dict) and isinstance(current_compares, dict):
            for period, value in current_compares.items():
                comparisons.append((f"compare_timelines.{period}", base_compares.get(period), value))
        failed = []
        for label, expected, actual in comparisons:
            result = check_value_consistency(label, expected, actual, kpi=kpi)
            if result.status == "fail":
                failed.append(f"{label}: baseline={expected} all={actual}")
        if failed:
            return CheckResult("single_vs_all_kpi_consistency", "fail", "; ".join(failed))
        return CheckResult(
            "single_vs_all_kpi_consistency",
            "pass",
            f"{kpi} matches baseline across timeline and {len(comparisons) - 1} compare period(s)",
        )

    def _reference_checks(
        self,
        payload: dict[str, Any],
        data: Any,
    ) -> list[CheckResult]:
        return []

    def _reference_filter_checks(
        self,
        payload: dict[str, Any],
        data: Any,
    ) -> list[CheckResult]:
        return []

    def _filter_candidates(self) -> list[tuple[str, str, str]]:
        catalog = self.discovery.filters()
        candidates = [
            (dimension, attribute, "cascaded")
            for dimension in catalog.dimensions()
            for attribute in catalog.cascaded_attributes(dimension)
        ]
        candidates.extend(
            (row.dimension, row.column_name, "non-cascaded") for row in catalog.non_cascaded_rows()
        )
        random.shuffle(candidates)
        return candidates

    def _pick_filter(self) -> tuple[str, str, Any, int]:
        custom_options: dict[str, list[Any]] | None = None
        failures: list[str] = []
        for dimension, attribute, filter_type in self._filter_candidates():
            try:
                if filter_type == "cascaded":
                    values = self.discovery.cross_filter_options(dimension, attribute)
                else:
                    if custom_options is None:
                        custom_options = self.discovery.custom_filter_options()
                    values = custom_options.get(attribute, [])
            except (DiscoveryError, TransportError) as exc:
                failures.append(f"{dimension}.{attribute}: {exc}")
                continue
            cleaned = candidate_filter_values(values, limit=len(values))
            if cleaned:
                return dimension, attribute, random.choice(cleaned), len(values)
        suffix = f"; errors: {'; '.join(failures[:3])}" if failures else ""
        raise DiscoveryError(f"No filter attribute returned selectable options{suffix}")

    def _all_filters_kpis(self) -> list[str]:
        return self.discovery.kpis().keys_for_component(self.component)

    @staticmethod
    def _attribute_check(label: str, expected: list[str], actual: list[Any]) -> CheckResult:
        missing = [name for name in expected if name not in actual]
        if missing:
            return CheckResult(label, "fail", f"missing: {', '.join(missing[:10])}")
        return CheckResult(label, "pass", f"{len(expected)} expected")

    def _payload_completeness_checks(
        self,
        payload: dict[str, Any],
        kpis: list[str],
    ) -> list[CheckResult]:
        catalog = self.discovery.filters()
        cross_filters = payload.get("cross_filters") or {}
        cascaded = cross_filters.get("cascaded") or []
        non_cascaded = cross_filters.get("non_cascaded") or []
        checks: list[CheckResult] = []
        for dimension in catalog.dimensions():
            expected = catalog.cascaded_attributes(dimension)
            if not expected:
                continue
            block = next(
                (
                    item
                    for item in cascaded
                    if item.get("attributes") and item["attributes"][0].get("dimension") == dimension
                ),
                None,
            )
            actual = (
                [item.get("attribute_name") for item in block.get("filters", [])]
                if isinstance(block, dict)
                else []
            )
            checks.append(self._attribute_check(f"payload_{dimension}_cascaded_attributes", expected, actual))
        non_cascaded_expected = catalog.non_cascaded_attributes()
        if non_cascaded_expected:
            block = non_cascaded[0] if non_cascaded else {}
            actual = [item.get("attribute_name") for item in block.get("attributes", [])]
            checks.append(
                self._attribute_check("payload_non_cascaded_attributes", non_cascaded_expected, actual)
            )
        payload_kpis = list(payload.get("kpis") or [])
        checks.append(self._attribute_check("payload_kpis", kpis, payload_kpis))
        return checks

    def run_all_filters(self) -> ScenarioResult:
        started = time.perf_counter()
        kpis = self._all_filters_kpis()
        payload = self.build_payload(kpis)
        checks = self._payload_completeness_checks(payload, kpis)
        response = self._request(payload)
        validation_checks, data = self.validate(
            response,
            expected_kpis=kpis,
            compare_periods=self._compare_periods(payload),
            required_kpis=kpis,
            timeline_payload=payload["filters"]["timeline"],
        )
        checks.extend(validation_checks)
        if data is not None:
            returned_keys = self._returned_kpi_keys(data)
            checks.append(
                CheckResult("returned_kpis", "pass", f"{len(returned_keys)}/{len(kpis)} KPIs returned")
            )
            checks.extend(self._reference_filter_checks(payload, data))
        return ScenarioResult(
            name="all-filters",
            checks=checks,
            duration_ms=(time.perf_counter() - started) * 1000,
            request=self._request_summary(payload),
            response=self._response_summary(
                response,
                data,
                kpis=kpis if len(kpis) <= MAX_SUMMARY_KPIS else None,
                returned_kpi_keys=self._returned_kpi_keys(data) or None,
            ),
        )

    def run_baseline(self) -> ScenarioResult:
        started = time.perf_counter()
        baseline = self._load_baseline()
        kpis = list(baseline.payload.get("kpis", []))
        return ScenarioResult(
            name="baseline",
            checks=list(baseline.checks),
            duration_ms=(time.perf_counter() - started) * 1000,
            request=self._request_summary(baseline.payload),
            response=self._response_summary(
                baseline.response,
                baseline.data,
                kpis=kpis or None,
                returned_kpi_keys=self._returned_kpi_keys(baseline.data),
            ),
        )

    def run_all_kpis(self) -> ScenarioResult:
        started = time.perf_counter()
        catalog = self.discovery.kpis()
        requested = self._all_kpis_keys()
        baseline_kpi = requested[0] if requested else catalog.baseline_key_for(self.component)
        payload = self.build_payload(requested)
        response = self._request(payload)
        checks, data = self.validate(
            response,
            expected_kpis=requested,
            compare_periods=self._compare_periods(payload),
            required_kpis=[baseline_kpi],
            missing_expected_status="warn",
            timeline_payload=payload["filters"]["timeline"],
        )
        returned_keys: list[str] = []
        if data is not None:
            returned_keys = self._returned_kpi_keys(data)
            checks.append(
                CheckResult("returned_kpis", "pass", f"{len(returned_keys)}/{len(requested)} KPIs returned")
            )
            if self.check_single_kpi_consistency:
                self._ensure_baseline()
                current_values = self._extract_values(data, baseline_kpi)
                checks.append(self._check_baseline_consistency(baseline_kpi, current_values))
            checks.extend(self._reference_checks(payload, data))
        return ScenarioResult(
            name="all-kpis",
            checks=checks,
            duration_ms=(time.perf_counter() - started) * 1000,
            request=self._request_summary(payload),
            response=self._response_summary(
                response,
                data,
                returned_kpi_keys=returned_keys or None,
            ),
        )

    def run_filtered(self) -> ScenarioResult:
        started = time.perf_counter()
        kpi, baseline_values = self._ensure_baseline()
        baseline_value = (
            baseline_values.get("timeline") if isinstance(baseline_values, dict) else None
        )
        dimension, attribute, value, option_count = self._pick_filter()
        selected = {attribute: [value]}
        payload = self.build_payload([kpi], selected_filters=selected)
        response = self._request(payload)
        checks, data = self.validate(
            response,
            expected_kpis=[kpi],
            compare_periods=self._compare_periods(payload),
            required_kpis=[kpi],
            timeline_payload=payload["filters"]["timeline"],
            lenient=True,
        )
        checks.append(
            CheckResult(
                "filter_selected",
                "pass",
                f"{dimension}.{attribute}={value!r} (from {option_count} live options)",
            )
        )
        if data is not None:
            filtered_values = self._extract_values(data, kpi)
            filtered_value = (
                filtered_values.get("timeline") if isinstance(filtered_values, dict) else None
            )
            checks.extend(check_filter_effect(baseline_value, filtered_value, kpi=kpi))
        return ScenarioResult(
            name="filtered",
            checks=checks,
            duration_ms=(time.perf_counter() - started) * 1000,
            request=self._request_summary(
                payload,
                applied_filters=selected,
                filter_dimension=dimension,
            ),
            response=self._response_summary(
                response,
                data,
                kpis=[kpi],
                returned_kpi_keys=self._returned_kpi_keys(data) or None,
            ),
        )

    def run_scenario(self, scenario: str) -> ScenarioResult:
        runners = {
            "baseline": self.run_baseline,
            "all-kpis": self.run_all_kpis,
            "filtered": self.run_filtered,
            "all-filters": self.run_all_filters,
        }
        if scenario not in runners:
            raise ValueError(f"Unknown scenario '{scenario}'. Known: {', '.join(self.SCENARIOS)}")
        return runners[scenario]()
