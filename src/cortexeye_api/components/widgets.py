"""Widgets component: tiles payload restricted to 1-4 KPIs per request."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from ..api_client import CortexEyeClient
from ..discovery import Discovery, DiscoveryError
from ..results import CheckResult, ScenarioResult, Status, worst_status
from ..timelines import plan_types
from ..validators import (
    CONSISTENCY_ABS_TOL,
    CONSISTENCY_REL_TOL,
    EXACT_TOLERANCE,
    check_filter_effect,
    numbers_match,
)
from .kpi_data import BaselineResult
from .tiles import TilesComponent

DEFAULT_WIDGET_KPIS = 4
MIN_WIDGET_KPIS = 1
MAX_WIDGET_KPIS = 4
_DETAIL_CHARS = 120
_FAILURE_CHARS = 160


@dataclass(frozen=True)
class _BatchOutcome:
    """Validation outcome of one widget KPI batch."""

    index: int
    chunk: list[str]
    check_count: int
    failed: list[CheckResult]
    warned: list[CheckResult]

    @property
    def status(self) -> Status:
        if self.failed:
            return "fail"
        if self.warned:
            return "warn"
        return "pass"

    def to_detail(self) -> dict[str, Any]:
        return {
            "chunk": self.index,
            "kpis": self.chunk,
            "kpi_count": len(self.chunk),
            "status": self.status,
            "detail": "; ".join(
                f"{check.name}: {check.detail[:_DETAIL_CHARS]}"
                for check in [*self.failed, *self.warned][:3]
            ),
        }


class WidgetsComponent(TilesComponent):
    """Widget requests use the tiles API shape with 1-4 KPIs."""

    name = "widgets"
    component = "tiles"
    min_kpis = MIN_WIDGET_KPIS
    max_kpis = MAX_WIDGET_KPIS

    def __init__(self, client: CortexEyeClient, discovery: Discovery) -> None:
        super().__init__(client, discovery)
        self._baseline_values_by_kpi: dict[str, dict[str, Any] | None] = {}

    def build_payload(
        self,
        kpis: list[str],
        *,
        selected_filters: dict[str, list[Any]] | None = None,
    ) -> dict[str, Any]:
        count = len(kpis)
        if count < self.min_kpis or count > self.max_kpis:
            raise ValueError(
                f"widgets payload requires between {self.min_kpis} and "
                f"{self.max_kpis} KPIs, got {count}"
            )
        return super().build_payload(kpis, selected_filters=selected_filters)

    def _widget_kpis(self, limit: int = DEFAULT_WIDGET_KPIS) -> list[str]:
        keys = self.discovery.kpis().keys_for_component(self.component)
        if not keys:
            raise DiscoveryError("kpi-list returned no applicable KPIs for widgets")
        return keys[: max(self.min_kpis, min(limit, self.max_kpis))]

    def _baseline_kpi_keys(self) -> list[str]:
        return self._widget_kpis()

    def _all_filters_kpis(self) -> list[str]:
        return self._widget_kpis()

    def _load_baseline(self) -> BaselineResult:
        baseline = self._baseline
        if baseline is None:
            baseline = super()._load_baseline()
            self._baseline_values_by_kpi = {
                kpi: self._extract_values(baseline.data, kpi) for kpi in baseline.payload["kpis"]
            }
        return baseline

    def _plan_supported_kpis(self) -> set[str]:
        prefixes = {f"{plan_type}_" for plan_type in plan_types(self.discovery.application_config().global_config)}
        supported: set[str] = set()
        for key in self.discovery.kpis().all_keys:
            for prefix in prefixes:
                if key.startswith(prefix):
                    supported.add(key[len(prefix) :])
        return supported

    def _compare_with_tiles(
        self,
        kpis: list[str],
        widget_data: Any,
        selected_filters: dict[str, list[Any]] | None = None,
    ) -> list[CheckResult]:
        if widget_data is None:
            return [CheckResult("widgets_vs_tiles", "fail", "widget response data unavailable")]
        payload = self.build_payload(kpis, selected_filters=selected_filters)
        response = self._request(payload)
        _, tiles_data = self.validate(
            response,
            expected_kpis=kpis,
            compare_periods=self._compare_periods(payload),
            required_kpis=kpis,
            timeline_payload=payload["filters"]["timeline"],
        )
        if not response.ok or tiles_data is None:
            return [
                CheckResult(
                    "widgets_vs_tiles",
                    "fail",
                    f"tiles reference request failed (HTTP {response.status_code})",
                )
            ]
        checks: list[CheckResult] = []
        for kpi in kpis:
            widget_values = self._extract_values(widget_data, kpi)
            tiles_values = self._extract_values(tiles_data, kpi)
            checks.append(self._compare_kpi_values(kpi, widget_values, tiles_values))
        return checks

    @staticmethod
    def _compare_kpi_values(
        kpi: str, widget_values: dict[str, Any] | None, tiles_values: dict[str, Any] | None
    ) -> CheckResult:
        if not isinstance(widget_values, dict) or not isinstance(tiles_values, dict):
            return CheckResult(f"widgets_vs_tiles[{kpi}]", "fail", "missing KPI values")
        widget_compares = widget_values.get("compare_timelines") or {}
        tiles_compares = tiles_values.get("compare_timelines") or {}
        periods = list(dict.fromkeys([*widget_compares, *tiles_compares]))
        comparisons = [("timeline", widget_values.get("timeline"), tiles_values.get("timeline"))]
        comparisons.extend(
            (f"compare_timelines.{period}", widget_compares.get(period), tiles_compares.get(period))
            for period in periods
        )
        mismatches = [
            f"{label}: widget={widget_value} tiles={tiles_value}"
            for label, widget_value, tiles_value in comparisons
            if not numbers_match(
                widget_value,
                tiles_value,
                rel_tol=CONSISTENCY_REL_TOL,
                abs_tol=CONSISTENCY_ABS_TOL,
            )
        ]
        if mismatches:
            return CheckResult(f"widgets_vs_tiles[{kpi}]", "fail", "; ".join(mismatches[:5]))
        return CheckResult(
            f"widgets_vs_tiles[{kpi}]",
            "pass",
            f"timeline + {len(periods)} compare period(s) match",
        )

    def _reference_filter_checks(
        self,
        payload: dict[str, Any],
        data: Any,
    ) -> list[CheckResult]:
        return self._compare_with_tiles(list(payload.get("kpis", [])), data)

    def _changed_kpis(self, kpis: list[str], filtered_data: Any) -> tuple[list[str], list[str]]:
        """Split KPIs into those whose timeline value moved after filtering and the rest."""
        changed: list[str] = []
        unchanged: list[str] = []
        for name in kpis:
            before = self._baseline_values_by_kpi.get(name)
            after = self._extract_values(filtered_data, name)
            before_value = before.get("timeline") if isinstance(before, dict) else None
            after_value = after.get("timeline") if isinstance(after, dict) else None
            if numbers_match(before_value, after_value, rel_tol=0.0, abs_tol=EXACT_TOLERANCE):
                unchanged.append(name)
            else:
                changed.append(name)
        return changed, unchanged

    def run_baseline(self) -> ScenarioResult:
        started = time.perf_counter()
        baseline = self._load_baseline()
        kpis = list(baseline.payload.get("kpis", []))
        checks = [*baseline.checks, *self._compare_with_tiles(kpis, baseline.data)]
        return ScenarioResult(
            name="baseline",
            checks=checks,
            duration_ms=(time.perf_counter() - started) * 1000,
            request=self._request_summary(baseline.payload),
            response=self._response_summary(
                baseline.response,
                baseline.data,
                kpis=kpis or None,
                returned_kpi_keys=self._returned_kpi_keys(baseline.data),
            ),
        )

    def run_filtered(self) -> ScenarioResult:
        started = time.perf_counter()
        kpi, baseline_values = self._ensure_baseline()
        baseline_value = (
            baseline_values.get("timeline") if isinstance(baseline_values, dict) else None
        )
        kpis = self._widget_kpis()
        dimension, attribute, value, option_count = self._pick_filter()
        selected = {attribute: [value]}
        payload = self.build_payload(kpis, selected_filters=selected)
        response = self._request(payload)
        checks, data = self.validate(
            response,
            expected_kpis=kpis,
            compare_periods=self._compare_periods(payload),
            required_kpis=kpis,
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
            changed_kpis, unchanged_kpis = self._changed_kpis(kpis, data)
            checks.append(
                CheckResult(
                    "widget_filter_changes_all_kpis",
                    "pass" if not unchanged_kpis else "warn",
                    f"changed={len(changed_kpis)}/{len(kpis)}"
                    + (f" unchanged={unchanged_kpis}" if unchanged_kpis else ""),
                )
            )
            checks.extend(self._compare_with_tiles(kpis, data, selected_filters=selected))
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
                kpis=kpis,
                returned_kpi_keys=self._returned_kpi_keys(data) or None,
            ),
        )

    def _run_batch(
        self,
        index: int,
        chunk: list[str],
        plan_supported: set[str],
        plan_periods: set[str],
    ) -> _BatchOutcome:
        payload = self.build_payload(chunk)
        response = self._request(payload)
        compare_periods = self._compare_periods(payload)
        if not any(kpi in plan_supported for kpi in chunk):
            compare_periods = [period for period in compare_periods if period not in plan_periods]
        checks, data = self.validate(
            response,
            expected_kpis=chunk,
            compare_periods=compare_periods,
            required_kpis=chunk,
            timeline_payload=payload["filters"]["timeline"],
        )
        if data is not None:
            checks.extend(self._compare_with_tiles(chunk, data))
        return _BatchOutcome(
            index=index,
            chunk=chunk,
            check_count=len(checks),
            failed=[check for check in checks if check.status == "fail"],
            warned=[check for check in checks if check.status == "warn"],
        )

    def run_all_kpis(self) -> ScenarioResult:
        started = time.perf_counter()
        keys = self.discovery.kpis().keys_for_component(self.component)
        if not keys:
            raise DiscoveryError(f"kpi-list returned no applicable KPIs for {self.name}")
        plan_supported = self._plan_supported_kpis()
        plan_periods = self._nullable_periods()
        batches = [
            self._run_batch(index, keys[start : start + self.max_kpis], plan_supported, plan_periods)
            for index, start in enumerate(range(0, len(keys), self.max_kpis), start=1)
        ]
        details = [batch.to_detail() for batch in batches]
        failed_batches = [batch.index for batch in batches if batch.status == "fail"]
        warn_batches = [batch.index for batch in batches if batch.status == "warn"]
        failed_checks = [
            f"chunk{batch.index}:{check.name}: {check.detail}"
            for batch in batches
            for check in batch.failed[:3]
        ]
        aggregate_status = worst_status(batch.status for batch in batches)
        checks = [
            CheckResult(
                "widget_kpi_batches",
                aggregate_status,
                f"{len(batches)} batches of <= {self.max_kpis} KPIs; {len(keys)} KPIs total"
                + (f"; failed={failed_batches}" if failed_batches else "")
                + (f"; warn={warn_batches}" if warn_batches else ""),
            ),
            CheckResult(
                "widget_kpi_batch_size",
                "pass",
                f"every batch size between {self.min_kpis} and {self.max_kpis}",
            ),
            CheckResult(
                "widget_kpi_validation",
                aggregate_status,
                f"{sum(batch.check_count for batch in batches)} checks across {len(batches)} batches"
                + (f"; {failed_checks[0][:_FAILURE_CHARS]}" if failed_checks else ""),
            ),
        ]
        return ScenarioResult(
            name="all-kpis",
            checks=checks,
            duration_ms=(time.perf_counter() - started) * 1000,
            request={
                "endpoint": self.ENDPOINT,
                "component": self.component,
                "chunks": len(batches),
                "kpi_count": len(keys),
                "max_kpis_per_request": self.max_kpis,
            },
            response={
                "chunks": len(batches),
                "kpi_count": len(keys),
                "pass": len(batches) - len(failed_batches) - len(warn_batches),
                "warn": len(warn_batches),
                "fail": len(failed_batches),
            },
            details=details,
        )
