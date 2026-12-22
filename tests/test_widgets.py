from typing import Any

import pytest

from cortexeye_api.api_client import ApiResponse
from cortexeye_api.components import WidgetsComponent
from cortexeye_api.discovery import DiscoveryError, KpiCatalog, KpiInfo
from cortexeye_api.filters import FilterCatalog, FilterRow, build_cross_filters


def _selected_values(body: dict[str, Any]) -> dict[str, list[Any]]:
    selected: dict[str, list[Any]] = {}
    cross = body["cross_filters"]
    for block in cross.get("cascaded", []):
        for item in block.get("filters", []):
            if item.get("values") and item["attribute_name"] != "active":
                selected[item["attribute_name"]] = item["values"]
    for block in cross.get("non_cascaded", []):
        for item in block.get("filters", []):
            if item.get("values") and item["attribute_name"] != "active":
                selected[item["attribute_name"]] = item["values"]
    return selected


class _AppConfig:
    currency_code = "EUR"
    global_config = {"plan_types": ["planned"]}


class _Discovery:
    def application_config(self) -> _AppConfig:
        return _AppConfig()

    def timeline(self) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        return (
            {
                "start_week_id": 202601,
                "end_week_id": 202642,
                "start_date_id": "2026-03-05",
                "end_date_id": "2026-12-20",
            },
            [{"period_type": "ly", "timeline": {}}],
        )

    def filters(self) -> FilterCatalog:
        return FilterCatalog(
            rows=(
                FilterRow(
                    column_name="layer_1",
                    label="Layer 1",
                    dimension="product",
                    category="product",
                    level=1,
                    display_order=1,
                    cascaded_from=(),
                    is_disabled=False,
                ),
            )
        )

    def kpis(self) -> KpiCatalog:
        keys = ["sales", "quantity", "aur", "margin", "osp"]
        return KpiCatalog(
            categories={"Sales": keys},
            by_key={
                key: KpiInfo(
                    key=key,
                    display_name=key,
                    category="Sales",
                    perc_contribution_flag=None,
                    metadata={},
                )
                for key in keys
            },
        )

    def cross_filters(self, selected=None) -> dict:
        return build_cross_filters(
            self.filters(),
            application_code=8,
            screen_name="Overview",
            selected=selected,
        )

    def cross_filter_options(self, dimension: str, attribute: str) -> list:
        return ["opt1", "opt2"]


class _FakeClient:
    def __init__(self) -> None:
        self.payloads: list[dict[str, Any]] = []

    def post(self, endpoint: str, body: dict[str, Any], timeout: float = 180) -> ApiResponse:
        self.payloads.append(body)
        filtered = bool(_selected_values(body))
        kpis = list(body["kpis"])
        value = 50.0 if filtered else 100.0
        timeline = {kpi: value for kpi in kpis}
        compare = {"ly": {kpi: value - 10 for kpi in kpis}}
        payload = {
            "data": [
                {
                    "timeline": timeline,
                    "compare_timeline": dict(compare["ly"]),
                    "compare_timelines": compare,
                },
                {
                    "kpi_formula_description": {
                        kpi: {"description": kpi, "formula": kpi} for kpi in kpis
                    }
                },
            ],
            "total_count": 1,
        }
        return ApiResponse(status_code=200, elapsed_ms=1.0, payload=payload, text="")


def _component(client: _FakeClient | None = None) -> WidgetsComponent:
    return WidgetsComponent(client or _FakeClient(), _Discovery())


def test_widgets_payload_uses_tiles_shape_and_enforces_kpi_range() -> None:
    component = _component()
    payload = component.build_payload(["sales", "quantity", "aur", "margin"])
    assert payload["component"] == "tiles"
    assert payload["aggregation_levels"] == {}
    assert payload["kpis"] == ["sales", "quantity", "aur", "margin"]
    for invalid in ([], ["sales", "quantity", "aur", "margin", "osp"]):
        try:
            component.build_payload(invalid)
        except ValueError as exc:
            assert "between 1 and 4 KPIs" in str(exc)
        else:
            raise AssertionError("expected ValueError")


def test_widgets_baseline_sends_four_kpis() -> None:
    client = _FakeClient()
    result = _component(client).run_baseline()
    assert result.status == "pass"
    assert len(client.payloads) == 2  # widget request + separate tiles reference request
    assert client.payloads[0]["kpis"] == ["sales", "quantity", "aur", "margin"]
    assert client.payloads[1]["kpis"] == ["sales", "quantity", "aur", "margin"]
    names = {check.name for check in result.checks}
    assert "widgets_vs_tiles[sales]" in names
    assert all(
        check.status == "pass"
        for check in result.checks
        if check.name.startswith("widgets_vs_tiles[")
    )


def test_widgets_all_kpis_splits_into_batches_of_four() -> None:
    client = _FakeClient()
    result = _component(client).run_all_kpis()
    assert result.status == "pass"
    assert [len(payload["kpis"]) for payload in client.payloads] == [4, 4, 1, 1]
    assert len(result.details) == 2
    assert result.response == {"chunks": 2, "kpi_count": 5, "pass": 2, "warn": 0, "fail": 0}


def test_widgets_filtered_uses_four_kpis() -> None:
    client = _FakeClient()
    result = _component(client).run_filtered()
    assert result.status == "pass"
    filtered_payload = client.payloads[-1]
    assert len(filtered_payload["kpis"]) == 4
    assert _selected_values(filtered_payload) in (
        {"layer_1": ["opt1"]},
        {"layer_1": ["opt2"]},
    )
    names = {check.name for check in result.checks}
    assert "widget_filter_changes_all_kpis" in names


def test_widgets_all_filters_uses_one_request_with_all_attributes() -> None:
    client = _FakeClient()
    result = _component(client).run_all_filters()
    assert result.status == "pass"
    assert len(client.payloads) == 2  # widget request + separate tiles reference request
    all_filters_payload = client.payloads[0]
    assert all_filters_payload["kpis"] == ["sales", "quantity", "aur", "margin"]
    assert all_filters_payload["cross_filters"]["cascaded"]
    assert all_filters_payload["component"] == "tiles"
    assert any(
        check.name == "widgets_vs_tiles[sales]" and check.status == "pass"
        for check in result.checks
    )


def test_widgets_filtered_slice_is_validated_leniently() -> None:
    class _SparseFilteredClient(_FakeClient):
        def post(self, endpoint: str, body: dict[str, Any], timeout: float = 180) -> ApiResponse:
            response = super().post(endpoint, body, timeout)
            if _selected_values(body):
                response.payload["data"][0].pop("compare_timelines")
            return response

    result = _component(_SparseFilteredClient()).run_filtered()
    statuses = {check.name: check.status for check in result.checks}
    assert statuses["compare_periods_present"] == "warn"
    assert result.status == "warn"
    assert not [check for check in result.checks if check.status == "fail"]


def test_widgets_values_are_compared_with_tiles() -> None:
    class _MismatchClient(_FakeClient):
        def post(self, endpoint: str, body: dict[str, Any], timeout: float = 180) -> ApiResponse:
            response = super().post(endpoint, body, timeout)
            if len(self.payloads) % 2 == 0:
                for row in response.payload["data"]:
                    if "timeline" in row:
                        row["timeline"] = {
                            key: value + 1.0 for key, value in row["timeline"].items()
                        }
            return response

    result = _component(_MismatchClient()).run_baseline()
    mismatches = [
        check
        for check in result.checks
        if check.name.startswith("widgets_vs_tiles[") and check.status == "fail"
    ]
    assert mismatches
    assert any("widget=" in check.detail and "tiles=" in check.detail for check in mismatches)


def test_widgets_all_kpis_reports_failed_batches() -> None:
    class _FailSmallBatchClient(_FakeClient):
        def post(self, endpoint: str, body: dict[str, Any], timeout: float = 180) -> ApiResponse:
            if len(body["kpis"]) == 1:
                self.payloads.append(body)
                return ApiResponse(
                    status_code=500, elapsed_ms=1.0, payload={"error": "boom"}, text="boom"
                )
            return super().post(endpoint, body, timeout)

    result = _component(_FailSmallBatchClient()).run_all_kpis()
    assert result.status == "fail"
    checks = {check.name: check for check in result.checks}
    assert checks["widget_kpi_batches"].status == "fail"
    assert "failed=[2]" in checks["widget_kpi_batches"].detail
    assert "chunk2:http_status" in checks["widget_kpi_validation"].detail
    assert [row["status"] for row in result.details] == ["pass", "fail"]
    assert result.response["fail"] == 1 and result.response["pass"] == 1


def test_widgets_filtered_warns_when_a_kpi_ignores_the_filter() -> None:
    class _PartiallyUnchangedClient(_FakeClient):
        def post(self, endpoint: str, body: dict[str, Any], timeout: float = 180) -> ApiResponse:
            response = super().post(endpoint, body, timeout)
            if _selected_values(body):
                row = response.payload["data"][0]
                for field in (row["timeline"], row["compare_timeline"]):
                    field["margin"] = 100.0
                row["compare_timelines"]["ly"]["margin"] = 100.0
            return response

    result = _component(_PartiallyUnchangedClient()).run_filtered()
    assert result.status == "warn"
    checks = {check.name: check for check in result.checks}
    assert checks["filter_changes_value"].status == "pass"
    assert checks["widget_filter_changes_all_kpis"].status == "warn"
    assert "unchanged=['margin']" in checks["widget_filter_changes_all_kpis"].detail
    assert not [check for check in result.checks if check.status == "fail"]


def test_widgets_null_in_both_widget_and_tiles_values_is_a_match() -> None:
    class _NullSalesClient(_FakeClient):
        def post(self, endpoint: str, body: dict[str, Any], timeout: float = 180) -> ApiResponse:
            response = super().post(endpoint, body, timeout)
            for row in response.payload["data"]:
                for field in ("timeline", "compare_timeline"):
                    if isinstance(row.get(field), dict):
                        row[field]["sales"] = None
                for period in row.get("compare_timelines", {}).values():
                    period["sales"] = None
            return response

    result = _component(_NullSalesClient()).run_baseline()
    compared = [check for check in result.checks if check.name.startswith("widgets_vs_tiles[")]
    assert all(check.status == "pass" for check in compared)


class _EmptyCatalogDiscovery(_Discovery):
    def kpis(self) -> KpiCatalog:
        return KpiCatalog(categories={}, by_key={})


def test_widgets_all_kpis_requires_applicable_kpis() -> None:
    with pytest.raises(DiscoveryError, match="no applicable KPIs"):
        WidgetsComponent(_FakeClient(), _EmptyCatalogDiscovery()).run_all_kpis()


def test_widgets_filter_change_counts_a_null_to_value_move_as_a_change() -> None:
    class _NullBaselineClient(_FakeClient):
        def post(self, endpoint: str, body: dict[str, Any], timeout: float = 180) -> ApiResponse:
            response = super().post(endpoint, body, timeout)
            if not _selected_values(body):
                for row in response.payload["data"]:
                    if isinstance(row.get("timeline"), dict):
                        row["timeline"]["sales"] = None
                        row["compare_timelines"]["ly"]["sales"] = None
            return response

    result = _component(_NullBaselineClient()).run_filtered()
    checks = {check.name: check for check in result.checks}
    assert checks["widget_filter_changes_all_kpis"].status == "pass"
    assert "unchanged=" not in checks["widget_filter_changes_all_kpis"].detail
    assert "changed=4/4" in checks["widget_filter_changes_all_kpis"].detail
