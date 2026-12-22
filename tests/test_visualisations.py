from typing import Any

import pytest

from cortexeye_api.api_client import ApiResponse
from cortexeye_api.components import (
    BarChartComponent,
    ComboChartComponent,
    HeatMapComponent,
    SplitStackComponent,
)
from cortexeye_api.discovery import DiscoveryError, KpiCatalog, KpiInfo, SplitConfig
from cortexeye_api.filters import FilterCatalog, FilterRow, build_cross_filters
from cortexeye_api.results import CheckResult


class _AppConfig:
    currency_code = "GBP"
    global_config = {"plan_types": ["planned"]}
    splits = (
        SplitConfig("price_bucket", "Price Bucket", ("LOW", "HIGH")),
        SplitConfig("promo_flag", "Promo", ("Promo", "Non-Promo")),
    )


class _Discovery:
    def application_config(self) -> _AppConfig:
        return _AppConfig()

    def timeline(self):
        return (
            {
                "start_week_id": 202601,
                "end_week_id": 202647,
                "start_date_id": "2026-02-01",
                "end_date_id": "2026-12-20",
            },
            [{"period_type": "ly", "timeline": {}}],
        )

    def filters(self) -> FilterCatalog:
        return FilterCatalog(
            rows=(
                FilterRow("s0_name", "Region", "store", "channel", 1, 1, (), False),
                FilterRow("l1_name", "Gender", "product", "product", 1, 2, (), False),
                FilterRow("l2_name", "Group", "product", "product", 2, 3, (), False),
                FilterRow("s2_name", "Country", "store", "store", 2, 2, ("region",), False),
            )
        )

    def kpis(self) -> KpiCatalog:
        keys = ["sales", "quantity"]
        return KpiCatalog(
            categories={"Sales": keys},
            by_key={
                "sales": KpiInfo("sales", "sales", "Sales", None, {"splits": ["price_bucket"]}),
                "quantity": KpiInfo(
                    "quantity", "quantity", "Sales", None, {"splits": ["promo_flag"]}
                ),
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
        return ["v1", "v2"]

    def custom_filter_options(self) -> dict:
        return {"s0_name": ["Region A", "Region B"]}

    def hierarchy_dimension(self, hierarchy: str) -> str:
        return {"product": "product", "store": "store"}.get(hierarchy, hierarchy)


class _FakeClient:
    def __init__(self, mismatch: bool = False) -> None:
        self.payloads: list[dict[str, Any]] = []
        self.params: list[dict[str, Any]] = []
        self.mismatch = mismatch

    def post(
        self,
        endpoint: str,
        body: dict[str, Any],
        *,
        params: dict[str, Any] | None = None,
        timeout: float = 180,
    ) -> ApiResponse:
        self.payloads.append(body)
        self.params.append(dict(params or {}))
        component = body["component"]
        agg = body.get("aggregation_levels") or {}
        kpis = list(body["kpis"])
        offset = 1.0 if self.mismatch and component == "tiles" else 0.0
        if component == "split-stack" or (
            component == "tiles" and "dimension_attribute" in agg
        ):
            split_key = (agg.get("dimension_attribute") or ["price_bucket"])[0]
            rows = [
                {
                    "l1_name": "A",
                    split_key: "LOW",
                    "timeline": {kpi: 10.0 + offset for kpi in kpis},
                    "compare_timeline": {kpi: 9.0 + offset for kpi in kpis},
                    "compare_timelines": {"ly": {kpi: 9.0 + offset for kpi in kpis}},
                }
            ]
            if component == "split-stack":
                payload = {
                    "data": {"graph_data": rows, "label_order": ["A"], "timeline": {}},
                    "total_count": 1,
                }
            else:
                payload = {"data": rows, "total_count": 1}
        elif component == "heat-map" or (
            component == "tiles" and "store_hierarchy" in agg
        ):
            rows = [
                {
                    "l2_name": "Group A",
                    "s2_name": "Country A",
                    "timeline": {kpi: 20.0 + offset for kpi in kpis},
                    "compare_timelines": {"ly": {kpi: 19.0 + offset for kpi in kpis}},
                }
            ]
            payload = {"data": rows}
            if component == "heat-map":
                payload["grid_metadata"] = {"total_rows": 1, "total_columns": 1}
        else:
            rows = [
                {
                    "l1_name": "A",
                    "timeline": {kpi: 30.0 + offset for kpi in kpis},
                    "compare_timeline": {kpi: 29.0 + offset for kpi in kpis},
                    "compare_timelines": {"ly": {kpi: 29.0 + offset for kpi in kpis}},
                }
            ]
            payload = {"data": rows, "total_count": 1}
            if component == "tiles":
                payload["data"].append({"kpi_formula_description": {}})
        return ApiResponse(status_code=200, elapsed_ms=1.0, payload=payload, text="")


def _component(cls, client=None):
    return cls(client or _FakeClient(), _Discovery())


def test_bar_chart_payload_and_tiles_comparison() -> None:
    client = _FakeClient()
    component = _component(BarChartComponent, client)
    result = component.run_baseline()
    assert result.status == "pass"
    assert len(client.payloads) == 2
    chart_payload, tiles_payload = client.payloads
    assert chart_payload["component"] == "bar-chart"
    assert chart_payload["aggregation_levels"] == {"product_hierarchy": ["l1_name"]}
    assert chart_payload["currency_code"] == "GBP"
    assert tiles_payload["component"] == "tiles"
    assert tiles_payload["aggregation_levels"] == chart_payload["aggregation_levels"]
    assert client.params[0] == {"limit": 100, "offset": 0}
    assert any(
        check.name == "chart_vs_tiles" and check.status == "pass" for check in result.checks
    )


def test_heat_map_payload_is_dynamic_without_currency() -> None:
    client = _FakeClient()
    component = _component(HeatMapComponent, client)
    result = component.run_baseline()
    assert result.status == "pass"
    payload = client.payloads[0]
    assert payload["component"] == "heat-map"
    assert payload["aggregation_levels"] == {
        "product_hierarchy": ["l2_name"],
        "store_hierarchy": ["s2_name"],
    }
    assert payload["display_metadata"] == {
        "column_aggregations": ["l2_name"],
        "row_aggregations": ["s2_name"],
    }
    assert "currency_code" not in payload
    assert client.params[0] == {
        "x_limit": 50,
        "y_limit": 6,
        "x_offset": 0,
        "y_offset": 0,
    }


def test_combo_chart_uses_two_kpis_and_split_stack_uses_configured_split() -> None:
    combo_client = _FakeClient()
    combo_result = _component(ComboChartComponent, combo_client).run_baseline()
    assert combo_result.status == "pass"
    assert combo_client.payloads[0]["component"] == "bar-chart"
    assert combo_client.payloads[0]["kpis"] == ["sales", "quantity"]

    split_client = _FakeClient()
    split_result = _component(SplitStackComponent, split_client).run_baseline()
    assert split_result.status == "pass"
    split_payload = split_client.payloads[0]
    assert split_payload["component"] == "split-stack"
    split_key = split_payload["aggregation_levels"]["dimension_attribute"][0]
    assert split_key in {"price_bucket", "promo_flag"}
    assert "product_hierarchy" in split_payload["aggregation_levels"]
    assert split_client.params[0] == {"limit": 50, "offset": 0}


def test_chart_value_mismatch_with_tiles_fails() -> None:
    client = _FakeClient(mismatch=True)
    result = _component(BarChartComponent, client).run_baseline()
    assert result.status == "fail"
    mismatch = next(check for check in result.checks if check.name == "chart_vs_tiles")
    assert mismatch.status == "fail"
    assert "chart=" in mismatch.detail and "tiles=" in mismatch.detail


class _RenamedDimensionDiscovery(_Discovery):
    """Same shape as the default fake, but the client names its dimensions differently."""

    def filters(self) -> FilterCatalog:
        return FilterCatalog(
            rows=(
                FilterRow("zone_code", "Zone", "location", "channel", 1, 1, (), False),
                FilterRow("style_code", "Style", "article", "article", 1, 2, (), False),
                FilterRow("colour_code", "Colour", "article", "article", 2, 3, (), False),
                FilterRow("shop_code", "Shop", "location", "location", 1, 2, (), False),
            )
        )

    def hierarchy_dimension(self, hierarchy: str) -> str:
        return {"product": "article", "store": "location"}[hierarchy]


def test_chart_hierarchy_dimensions_come_from_the_profile() -> None:
    client = _FakeClient()
    heat_map = HeatMapComponent(client, _RenamedDimensionDiscovery())
    assert heat_map.build_payload(["sales"])["aggregation_levels"] == {
        "product_hierarchy": ["colour_code"],
        "store_hierarchy": ["shop_code"],
    }
    bar_chart = BarChartComponent(client, _RenamedDimensionDiscovery())
    assert bar_chart.build_payload(["sales"])["aggregation_levels"] == {
        "product_hierarchy": ["style_code"]
    }


def test_chart_without_hierarchy_attributes_fails_clearly() -> None:
    empty = FilterCatalog(rows=())
    discovery = _RenamedDimensionDiscovery()
    discovery.filters = lambda: empty
    with pytest.raises(DiscoveryError, match="product='article'"):
        BarChartComponent(_FakeClient(), discovery).build_payload(["sales"])


def _response(payload: Any, status_code: int = 200) -> ApiResponse:
    return ApiResponse(status_code=status_code, elapsed_ms=1.0, payload=payload, text="")


def _bar_row(**overrides: Any) -> dict[str, Any]:
    row = {
        "l1_name": "A",
        "timeline": {"sales": 30.0},
        "compare_timeline": {"sales": 29.0},
        "compare_timelines": {"ly": {"sales": 29.0}},
    }
    row.update(overrides)
    return row


def _statuses(component, payload: Any, **kwargs: Any) -> dict[str, str]:
    kwargs.setdefault("expected_kpis", ["sales"])
    kwargs.setdefault("compare_periods", ["ly"])
    checks, _ = component.validate(_response(payload), **kwargs)
    return {check.name: check.status for check in checks}


def test_chart_validate_fails_fast_on_http_errors_and_bad_shapes() -> None:
    bar_chart = _component(BarChartComponent)
    checks, data = bar_chart.validate(
        _response({"error": "x"}, status_code=500),
        expected_kpis=["sales"],
        compare_periods=["ly"],
    )
    assert (checks, data) == ([CheckResult("http_status", "fail", "HTTP 500: ")], None)
    assert list(_statuses(bar_chart, None)) == ["http_status", "response_shape"]
    shapes = [
        ("not-a-dict", "response body is not a JSON object"),
        ({"data": {}}, "data list missing or empty"),
        ({"data": []}, "data list missing or empty"),
        ({"data": [{"kpi_formula_description": {}}]}, "no chart rows found"),
    ]
    for payload, detail in shapes:
        checks, data = bar_chart.validate(
            _response(payload), expected_kpis=["sales"], compare_periods=["ly"]
        )
        assert (checks[-1], data) == (CheckResult("response_shape", "fail", detail), None)


def test_chart_validate_checks_total_count_and_grid_metadata() -> None:
    bar_chart = _component(BarChartComponent)
    statuses = _statuses(bar_chart, {"data": [_bar_row()], "total_count": 2})
    assert statuses["total_count_consistent"] == "fail"
    assert [name for name, status in statuses.items() if status != "pass"] == ["total_count_consistent"]

    heat_map = _component(HeatMapComponent)
    row = {"l2_name": "Group A", "s2_name": "Country A", "timeline": {"sales": 20.0}}
    statuses = _statuses(heat_map, {"data": [row]})
    assert "total_count_consistent" not in statuses
    assert statuses["grid_metadata"] == "fail"
    statuses = _statuses(heat_map, {"data": [row], "grid_metadata": {"total_rows": 1, "total_columns": 2}})
    assert statuses["grid_metadata"] == "pass"
    assert "total_count_consistent" not in statuses

    split_stack = _component(SplitStackComponent)
    assert list(_statuses(split_stack, {"data": {}})) == ["http_status", "response_shape"]
    assert list(_statuses(split_stack, {"data": {"graph_data": []}})) == ["http_status", "response_shape"]


def test_chart_validate_flags_missing_unexpected_and_non_numeric_cells() -> None:
    bar_chart = _component(BarChartComponent)
    bar_chart.build_payload(["sales"])
    rows = [
        _bar_row(timeline={"sales": 30.0, "bonus": 1.0}),
        {"timeline": {"sales": "n/a"}},
        _bar_row(timeline={"sales": None}, compare_timeline={"sales": 1.0}),
    ]
    statuses = _statuses(bar_chart, {"data": rows, "total_count": 3}, required_kpis=["sales"])
    assert statuses == {
        "http_status": "pass",
        "total_count_consistent": "pass",
        "aggregation_keys": "fail",
        "requested_kpis_echoed": "pass",
        "required_kpis_present": "pass",
        "no_unexpected_kpis": "fail",
        "timeline_values_numeric": "fail",
        "compare_timelines_seen": "pass",
        "compare_timeline_consistency": "fail",
    }


def test_chart_validate_reports_missing_kpis_periods_and_nulls() -> None:
    bar_chart = _component(BarChartComponent)
    missing = _statuses(
        bar_chart,
        {"data": [_bar_row(timeline={"other": 1.0}, compare_timelines={})]},
        compare_periods=["ly", "planned"],
        required_kpis=["sales"],
        missing_expected_status="warn",
    )
    assert missing["requested_kpis_echoed"] == "warn"
    assert missing["required_kpis_present"] == "fail"
    assert missing["no_unexpected_kpis"] == "fail"
    assert missing["compare_timelines_seen"] == "warn"

    optional_only = _statuses(
        bar_chart, {"data": [_bar_row()]}, compare_periods=["ly", "planned"]
    )
    assert optional_only["compare_timelines_seen"] == "pass"

    nulls = _statuses(bar_chart, {"data": [_bar_row(timeline={"sales": None})]})
    assert nulls["timeline_values_numeric"] == "warn"
    assert not [name for name, status in nulls.items() if status == "fail"]


def _has_selected_filter(body: dict[str, Any]) -> bool:
    blocks = [*body["cross_filters"]["cascaded"], *body["cross_filters"]["non_cascaded"]]
    return any(
        item.get("values") and item.get("attribute_name") != "active"
        for block in blocks
        for item in block.get("filters", [])
    )


def test_chart_filtered_compares_slice_with_baseline_and_tiles() -> None:
    client = _FakeClient()
    result = _component(BarChartComponent, client).run_filtered()
    assert result.status == "warn"
    checks = {check.name: check for check in result.checks}
    assert checks["filter_changes_values"].status == "warn"
    assert checks["chart_vs_tiles"].status == "pass"
    assert result.request["applied_filters"] and result.request["filter_dimension"]


class _EmptySliceClient(_FakeClient):
    def post(
        self,
        endpoint: str,
        body: dict[str, Any],
        *,
        params: dict[str, Any] | None = None,
        timeout: float = 180,
    ) -> ApiResponse:
        if body["component"] == "bar-chart" and _has_selected_filter(body):
            self.payloads.append(body)
            self.params.append(dict(params or {}))
            return _response({"data": []})
        return super().post(endpoint, body, params=params, timeout=timeout)


def test_chart_filtered_warns_after_three_empty_slices() -> None:
    client = _EmptySliceClient()
    result = _component(BarChartComponent, client).run_filtered()
    assert result.status == "warn"
    checks = {check.name: check for check in result.checks}
    assert "empty slice for 3 random filter selection(s)" in checks["response_shape"].detail
    assert checks["http_status"].status == "pass"
    assert checks["filter_selected"].status == "pass"
    assert checks["chart_vs_tiles"].status == "warn"
    assert result.request["applied_filters"]
    assert sum(payload["component"] == "bar-chart" for payload in client.payloads) == 4
    assert not [payload for payload in client.payloads if payload["component"] == "tiles"]


class _FailingChartClient(_FakeClient):
    def post(
        self,
        endpoint: str,
        body: dict[str, Any],
        *,
        params: dict[str, Any] | None = None,
        timeout: float = 180,
    ) -> ApiResponse:
        if body["component"] == "bar-chart":
            self.payloads.append(body)
            self.params.append(dict(params or {}))
            return _response(None, status_code=503)
        return super().post(endpoint, body, params=params, timeout=timeout)


def test_chart_baseline_http_error_skips_the_tiles_reference_request() -> None:
    client = _FailingChartClient()
    result = _component(BarChartComponent, client).run_baseline()
    checks = {check.name: check for check in result.checks}
    assert checks["http_status"].status == "fail"
    assert checks["chart_vs_tiles"].status == "fail"
    assert checks["chart_vs_tiles"].detail == "chart rows unavailable"
    assert [payload["component"] for payload in client.payloads] == ["bar-chart"]


def test_chart_filtered_http_error_makes_no_change_or_tiles_claim() -> None:
    client = _FailingChartClient()
    result = _component(BarChartComponent, client).run_filtered()
    names = [check.name for check in result.checks]
    assert "filter_changes_values" not in names
    assert "chart_vs_tiles" in names
    assert result.status == "fail"
    assert [payload["component"] for payload in client.payloads] == ["bar-chart", "bar-chart"]


def test_chart_counts_must_be_real_integers() -> None:
    bar_chart = _component(BarChartComponent)
    for total_count in (True, "1", 2.0):
        payload = {"data": [_bar_row()], "total_count": total_count}
        assert _statuses(bar_chart, payload)["total_count_consistent"] == "fail"
    row = {"l2_name": "Group A", "s2_name": "Country A", "timeline": {"sales": 20.0}}
    grid = {"total_rows": True, "total_columns": 1}
    assert _statuses(_component(HeatMapComponent), {"data": [row], "grid_metadata": grid})[
        "grid_metadata"
    ] == "fail"


def test_chart_row_without_timeline_is_reported() -> None:
    statuses = _statuses(_component(BarChartComponent), {"data": [{"l1_name": "A"}]})
    assert statuses["timeline_values_numeric"] == "fail"
    assert statuses["requested_kpis_echoed"] == "fail"


def test_split_stack_keeps_one_split_across_its_requests() -> None:
    client = _FakeClient()
    component = _component(SplitStackComponent, client)
    component.run_baseline()
    component.run_filtered()
    split_keys = [
        payload["aggregation_levels"]["dimension_attribute"][0]
        for payload in client.payloads
        if payload["component"] == "split-stack"
    ]
    assert len(split_keys) == 2
    assert len(set(split_keys)) == 1
    assert split_keys[0] in {"price_bucket", "promo_flag"}
    for payload in client.payloads:
        if payload["component"] != "split-stack":
            continue
        split_key = payload["aggregation_levels"]["dimension_attribute"][0]
        expected = "sales" if split_key == "price_bucket" else "quantity"
        assert payload["kpis"] == [expected]


def test_split_stack_all_kpis_only_uses_kpis_supporting_selected_split() -> None:
    client = _FakeClient()
    component = _component(SplitStackComponent, client)
    result = component.run_all_kpis()
    assert result.status == "pass"
    split_payloads = [
        payload for payload in client.payloads if payload["component"] == "split-stack"
    ]
    assert len(split_payloads) == 1
    payload = split_payloads[0]
    split_key = payload["aggregation_levels"]["dimension_attribute"][0]
    expected = "sales" if split_key == "price_bucket" else "quantity"
    assert payload["kpis"] == [expected]
    assert any(
        check.name == "chart_vs_tiles" and check.status == "pass" for check in result.checks
    )
