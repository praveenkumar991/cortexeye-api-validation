from typing import Any

from cortexeye_api.api_client import ApiResponse
from cortexeye_api.components import GridComponent
from cortexeye_api.components.grid import GridConfig
from cortexeye_api.discovery import KpiCatalog, KpiInfo
from cortexeye_api.filters import FilterCatalog, FilterRow, build_cross_filters


class _AppConfig:
    currency_code = "EUR"
    global_config = {"plan_types": ["planned"]}


class _Discovery:
    def application_config(self) -> _AppConfig:
        return _AppConfig()

    def timeline(self):
        return (
            {
                "start_week_id": 202601,
                "end_week_id": 202642,
                "start_date_id": "2026-03-05",
                "end_date_id": "2026-12-21",
            },
            [{"period_type": "ly", "timeline": {}}],
        )

    def filters(self) -> FilterCatalog:
        return FilterCatalog(
            rows=(
                FilterRow("l0_name", "Division", "product", "product", 1, 1, (), False),
                FilterRow("l1_name", "Teams", "product", "product", 2, 2, (), False),
                FilterRow("master_cpy_country", "Country", "store", "store", 1, 1, (), False),
                FilterRow("gender", "Gender", "product", "channel", 1, 3, (), False),
                FilterRow("s0_name", "Region", "store", "channel", 2, 4, (), False),
            )
        )

    def kpis(self) -> KpiCatalog:
        keys = ["sales", "quantity"]
        return KpiCatalog(
            categories={"Sales": keys},
            by_key={key: KpiInfo(key, key, "Sales", True, {}) for key in keys},
        )

    def cross_filters(self, selected=None) -> dict:
        return build_cross_filters(
            self.filters(),
            application_code=8,
            screen_name="Overview",
            selected=selected,
        )

    def cross_filter_options(self, dimension: str, attribute: str) -> list:
        return ["A", "B"]

    def custom_filter_options(self) -> dict:
        return {"gender": ["Female", "Male"], "s0_name": ["North", "South"]}


class _FakeClient:
    def __init__(self, mismatch: bool = False) -> None:
        self.payloads: list[dict[str, Any]] = []
        self.mismatch = mismatch

    def post(
        self,
        endpoint: str,
        body: dict[str, Any],
        params: dict[str, Any] | None = None,
        timeout: float = 180,
    ) -> ApiResponse:
        self.payloads.append(body)
        agg = body.get("aggregation_levels") or {}
        fields = [
            *agg.get("product_hierarchy", []),
            *agg.get("store_hierarchy", []),
        ]
        display = body.get("display_metadata") or {}
        fields = [*display.get("row_aggregations", []), *display.get("column_aggregations", [])] or fields
        kpis = list(body.get("kpis") or [])
        offset = 1.0 if self.mismatch and body.get("component") == "tiles" else 0.0
        row: dict[str, Any] = {name: "A" for name in fields}
        actual = {kpi: 100.0 + offset for kpi in kpis}
        compare = {kpi: 80.0 + offset for kpi in kpis}
        abs_dev = {kpi: actual[kpi] - compare[kpi] for kpi in kpis}
        pct_dev = {
            kpi: (actual[kpi] - compare[kpi]) / abs(compare[kpi]) * 100.0
            for kpi in kpis
        }
        if body.get("component") == "grid":
            row["timeline"] = actual
            row["compare_timelines"] = {"ly": compare}
            row["absolute_deviations"] = {"ly": abs_dev}
            row["percentage_deviations"] = {"ly": pct_dev}
            row["percentage_contributions"] = {
                "ty": {kpi: 100.0 for kpi in kpis},
                "ly": {kpi: 100.0 for kpi in kpis},
            }
            row["_row_type"] = "detail"
            payload = {
                "data": [row],
                "grid_metadata": {"total_rows": 1, "total_columns": 1},
            }
        else:
            row["timeline"] = actual
            row["compare_timelines"] = {"ly": compare}
            row["absolute_deviations"] = {"ly": abs_dev}
            row["percentage_deviations"] = {"ly": pct_dev}
            row["percentage_contributions"] = {
                "ty": {kpi: 100.0 for kpi in kpis},
                "ly": {kpi: 100.0 for kpi in kpis},
            }
            payload = {"data": [row]}
        return ApiResponse(status_code=200, elapsed_ms=1.0, payload=payload, text="")


def _component(client: _FakeClient | None = None) -> GridComponent:
    return GridComponent(client or _FakeClient(), _Discovery())


def test_grid_fields_are_dynamic_and_include_time_fields() -> None:
    component = _component()
    names = [item.name for item in component._fields()]
    assert {"l0_name", "l1_name", "master_cpy_country", "gender", "s0_name"}.issubset(names)
    assert {"cortex_fiscal_season", "cortex_fiscal_quarter", "cortex_date"}.issubset(names)
    assert "sales" not in names
    assert component._kpi_names() == ["sales", "quantity"]


def test_grid_payload_constraints() -> None:
    component = _component()
    payload = component.build_payload(["sales"])
    assert payload["component"] == "grid"
    assert payload["aggregation_levels"]["product_hierarchy"] == ["l0_name", "l1_name"]
    assert payload["aggregation_levels"]["store_hierarchy"] == ["master_cpy_country"]
    assert payload["aggregation_levels"]["timeline"] == ""
    assert payload["display_metadata"]["row_aggregations"] == ["l0_name", "l1_name"]
    assert payload["display_metadata"]["column_aggregations"] == ["master_cpy_country"]
    assert payload["kpi_filters"] == {}

    invalid_configs = [
        GridConfig(("l0_name", "l1_name", "gender", "s0_name", "cortex_date"), ("master_cpy_country",), ("sales",)),
        GridConfig(("l0_name",), ("master_cpy_country", "gender", "s0_name", "cortex_date"), ("sales",)),
        GridConfig(("sales",), ("master_cpy_country",), ("sales",)),
        GridConfig(("l0_name",), ("master_cpy_country",), ("l0_name",)),
        GridConfig(("l0_name",), ("master_cpy_country",), ()),
        GridConfig(("l0_name", "l0_name"), ("master_cpy_country",), ("sales",)),
    ]
    for config in invalid_configs:
        try:
            component._validate_config(config)
        except ValueError:
            continue
        raise AssertionError(f"expected validation error for {config}")


def test_grid_time_fields_and_filters_are_allowed() -> None:
    component = _component()
    config = GridConfig(
        rows=("cortex_fiscal_season",),
        columns=("master_cpy_country",),
        kpis=("sales", "quantity"),
        selected_filters={"gender": ("Female",)},
    )
    payload = component._validate_config(config)
    assert payload["aggregation_levels"]["product_hierarchy"] == ["cortex_fiscal_season"]
    assert payload["kpis"] == ["sales", "quantity"]
    non_cascaded = payload["cross_filters"]["non_cascaded"][0]
    gender = next(item for item in non_cascaded["filters"] if item["attribute_name"] == "gender")
    assert gender["values"] == ["Female"]


def test_grid_baseline_validation_and_tiles_comparison_pass() -> None:
    client = _FakeClient()
    result = _component(client).run_baseline()
    assert result.status == "pass", result.checks
    assert len(client.payloads) == 2
    grid_payload, tiles_payload = client.payloads
    assert grid_payload["component"] == "grid"
    assert tiles_payload["component"] == "tiles"
    assert tiles_payload["aggregation_levels"] == grid_payload["aggregation_levels"]
    for key in ("row_aggregations", "column_aggregations", "calculation_types"):
        assert tiles_payload["display_metadata"][key] == grid_payload["display_metadata"][key]
    assert "row_aggregation" not in tiles_payload["display_metadata"]
    names = {check.name for check in result.checks}
    assert "grid_vs_tiles" in names
    assert "calculation_math" in names


def test_grid_mismatch_with_tiles_fails() -> None:
    result = _component(_FakeClient(mismatch=True)).run_baseline()
    assert result.status == "fail"
    assert any(
        check.name == "grid_vs_tiles" and check.status == "fail" for check in result.checks
    )


def test_grid_bad_deviation_math_fails() -> None:
    client = _FakeClient()
    component = _component(client)
    payload = component._validate_config(component._baseline_config())
    payload_response_row = {
        "l0_name": "A",
        "l1_name": "A",
        "master_cpy_country": "A",
        "timeline": {"sales": 100.0},
        "compare_timelines": {"ly": {"sales": 80.0}},
        "absolute_deviations": {"ly": {"sales": 999.0}},
        "percentage_deviations": {"ly": {"sales": 25.0}},
        "percentage_contributions": {},
    }
    response = ApiResponse(
        status_code=200,
        elapsed_ms=1.0,
        payload={
            "data": [payload_response_row],
            "grid_metadata": {"total_rows": 1, "total_columns": 1},
        },
        text="",
    )
    component._active_fields = ("l0_name", "l1_name", "master_cpy_country")
    checks, _ = component.validate(
        response,
        expected_kpis=["sales"],
        compare_periods=["ly"],
        required_kpis=["sales"],
        timeline_payload=payload["filters"]["timeline"],
    )
    assert any(check.name == "calculation_math" and check.status == "fail" for check in checks)
