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
    def __init__(
        self,
        *,
        compare_periods: tuple[str, ...] = ("ly",),
        contribution_flags: dict[str, bool] | None = None,
    ) -> None:
        self._compare_periods = compare_periods
        self._contribution_flags = contribution_flags or {"sales": True, "quantity": True}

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
            [{"period_type": period, "timeline": {}} for period in self._compare_periods],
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
            by_key={
                key: KpiInfo(
                    key,
                    key,
                    "Sales",
                    self._contribution_flags.get(key),
                    {},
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
        return ["A", "B"]

    def custom_filter_options(self) -> dict:
        return {"gender": ["Female", "Male"], "s0_name": ["North", "South"]}


_UNSET = object()


class _FakeClient:
    def __init__(
        self,
        mismatch: bool = False,
        *,
        grid_data: Any = _UNSET,
        grid_metadata: dict[str, Any] | None = None,
        tiles_data: Any = _UNSET,
    ) -> None:
        self.payloads: list[dict[str, Any]] = []
        self.mismatch = mismatch
        self.grid_data = grid_data
        self.grid_metadata = grid_metadata
        self.tiles_data = tiles_data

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
        periods = [
            str(item.get("period_type"))
            for item in ((body.get("filters") or {}).get("compare_timelines") or [])
            if isinstance(item, dict) and item.get("period_type")
        ]
        row["timeline"] = actual
        if periods:
            row["compare_timelines"] = {period: compare for period in periods}
            row["absolute_deviations"] = {period: abs_dev for period in periods}
            row["percentage_deviations"] = {period: pct_dev for period in periods}
            row["percentage_contributions"] = {
                "ty": {kpi: 100.0 for kpi in kpis},
                **{period: {kpi: 100.0 for kpi in kpis} for period in periods},
            }
        else:
            row["percentage_contributions"] = {"ty": {kpi: 100.0 for kpi in kpis}}
        if body.get("component") == "grid":
            row["_row_type"] = "detail"
            data = [row] if self.grid_data is _UNSET else self.grid_data
            metadata = (
                self.grid_metadata
                if self.grid_metadata is not None
                else {"total_rows": 1, "total_columns": 1}
            )
            payload = {"data": data, "grid_metadata": metadata}
        else:
            data = [row] if self.tiles_data is _UNSET else self.tiles_data
            payload = {"data": data}
        return ApiResponse(status_code=200, elapsed_ms=1.0, payload=payload, text="")


def _component(
    client: _FakeClient | None = None,
    discovery: _Discovery | None = None,
) -> GridComponent:
    return GridComponent(client or _FakeClient(), discovery or _Discovery())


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


def _single_row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "l0_name": "A",
        "master_cpy_country": "A",
        "timeline": {"sales": 100.0},
        "_row_type": "detail",
    }
    row.update(overrides)
    return row


def _grid_config(
    *,
    kpis: tuple[str, ...] = ("sales",),
    selected_filters: dict[str, tuple[Any, ...]] | None = None,
) -> GridConfig:
    return GridConfig(
        rows=("l0_name",),
        columns=("master_cpy_country",),
        kpis=kpis,
        selected_filters=selected_filters or {},
    )


def _check(execution: Any, name: str) -> Any:
    return next(check for check in execution.checks if check.name == name)


def test_grid_missing_compare_period_without_filters_fails_even_when_tiles_omits_it() -> None:
    row = _single_row()
    client = _FakeClient(
        grid_data=[row],
        tiles_data=[row],
        grid_metadata={"total_rows": 1, "total_columns": 1},
    )
    execution = _component(client)._execute(_grid_config())
    assert execution.status == "fail"
    assert _check(execution, "compare_timelines_seen").status == "fail"


def test_grid_missing_compare_period_with_filters_warns() -> None:
    row = _single_row()
    client = _FakeClient(
        grid_data=[row],
        tiles_data=[row],
        grid_metadata={"total_rows": 1, "total_columns": 1},
    )
    execution = _component(client)._execute(
        _grid_config(selected_filters={"gender": ("Female",)})
    )
    assert execution.status == "warn"
    assert _check(execution, "compare_timelines_seen").status == "warn"


def test_grid_missing_plan_period_is_optional() -> None:
    row = _single_row(compare_timelines={"ly": {"sales": 80.0}})
    client = _FakeClient(
        grid_data=[row],
        tiles_data=[row],
        grid_metadata={"total_rows": 1, "total_columns": 1},
    )
    discovery = _Discovery(compare_periods=("ly", "planned"))
    execution = _component(client, discovery)._execute(_grid_config())
    assert execution.status == "pass"
    check = _check(execution, "compare_timelines_seen")
    assert check.status == "pass"
    assert "optional omitted" in check.detail


def test_grid_empty_with_tiles_data_fails_without_filters() -> None:
    client = _FakeClient(
        grid_data=[],
        grid_metadata={"total_rows": 0, "total_columns": 0},
        tiles_data=[_single_row()],
    )
    execution = _component(client)._execute(_grid_config())
    assert len(client.payloads) == 2
    assert execution.status == "fail"
    assert _check(execution, "grid_vs_tiles").status == "fail"


def test_grid_empty_with_tiles_data_fails_with_filters() -> None:
    client = _FakeClient(
        grid_data=[],
        grid_metadata={"total_rows": 0, "total_columns": 0},
        tiles_data=[_single_row()],
    )
    execution = _component(client)._execute(
        _grid_config(selected_filters={"gender": ("Female",)})
    )
    assert len(client.payloads) == 2
    assert execution.status == "fail"
    assert _check(execution, "grid_vs_tiles").status == "fail"


def test_grid_empty_and_empty_tiles_warns_with_filters() -> None:
    client = _FakeClient(
        grid_data=[],
        grid_metadata={"total_rows": 0, "total_columns": 0},
        tiles_data=[],
    )
    execution = _component(client)._execute(
        _grid_config(selected_filters={"gender": ("Female",)})
    )
    assert len(client.payloads) == 2
    assert execution.status == "warn"
    assert _check(execution, "response_shape").status == "warn"
    assert _check(execution, "grid_vs_tiles").status == "warn"


def test_grid_empty_and_empty_tiles_fails_without_filters() -> None:
    client = _FakeClient(
        grid_data=[],
        grid_metadata={"total_rows": 0, "total_columns": 0},
        tiles_data=[],
    )
    execution = _component(client)._execute(_grid_config())
    assert len(client.payloads) == 2
    assert execution.status == "fail"
    assert _check(execution, "response_shape").status == "fail"
    assert _check(execution, "grid_vs_tiles").status == "fail"


def test_grid_tiles_data_null_fails_without_raising() -> None:
    execution = _component(_FakeClient(tiles_data=None)).run_baseline()
    assert execution.status == "fail"
    check = _check(execution, "grid_vs_tiles")
    assert check.status == "fail"
    assert "invalid data" in check.detail


def test_grid_wrong_percentage_contribution_fails() -> None:
    row = _single_row(percentage_contributions={"ty": {"sales": 50.0}})
    client = _FakeClient(
        grid_data=[row],
        tiles_data=[row],
        grid_metadata={"total_rows": 1, "total_columns": 1},
    )
    discovery = _Discovery(compare_periods=())
    execution = _component(client, discovery)._execute(_grid_config())
    assert execution.status == "fail"
    check = _check(execution, "percentage_contributions")
    assert check.status == "fail"
    assert "checked=1" in check.detail
    assert "mismatches=1" in check.detail


def test_grid_contribution_matching_only_grand_total_fails() -> None:
    rows = [
        _single_row(
            l0_name="P1",
            master_cpy_country="A",
            timeline={"sales": 50.0},
            percentage_contributions={"ty": {"sales": 50.0}},
        ),
        _single_row(
            l0_name="P2",
            master_cpy_country="B",
            timeline={"sales": 50.0},
            percentage_contributions={"ty": {"sales": 50.0}},
        ),
    ]
    client = _FakeClient(
        grid_data=rows,
        tiles_data=rows,
        grid_metadata={"total_rows": 2, "total_columns": 1},
    )
    discovery = _Discovery(compare_periods=())
    execution = _component(client, discovery)._execute(_grid_config())
    assert execution.status == "fail"
    check = _check(execution, "percentage_contributions")
    assert check.status == "fail"
    assert "checked=2" in check.detail
    assert "mismatches=2" in check.detail


def test_grid_contribution_mismatch_after_display_limit_is_still_counted() -> None:
    rows = [
        _single_row(
            l0_name=f"P{index}",
            master_cpy_country="A",
            timeline={"sales": 10.0},
            percentage_contributions={"ty": {"sales": 0.0}},
        )
        for index in range(8)
    ]
    client = _FakeClient(
        grid_data=rows,
        tiles_data=rows,
        grid_metadata={"total_rows": 8, "total_columns": 1},
    )
    discovery = _Discovery(compare_periods=())
    execution = _component(client, discovery)._execute(_grid_config())
    check = _check(execution, "percentage_contributions")
    assert check.status == "fail"
    assert "checked=8" in check.detail
    assert "mismatches=8" in check.detail


def test_grid_contribution_kpi_without_flag_is_skipped() -> None:
    row = _single_row(
        timeline={"sales": 100.0, "quantity": 100.0},
        percentage_contributions={"ty": {"sales": 100.0, "quantity": 5.0}},
    )
    client = _FakeClient(
        grid_data=[row],
        tiles_data=[row],
        grid_metadata={"total_rows": 1, "total_columns": 1},
    )
    discovery = _Discovery(
        compare_periods=(),
        contribution_flags={"sales": True, "quantity": False},
    )
    execution = _component(client, discovery)._execute(
        _grid_config(kpis=("sales", "quantity"))
    )
    assert execution.status == "pass"
    check = _check(execution, "percentage_contributions")
    assert check.status == "pass"
    assert "eligible_kpis=sales" in check.detail
    assert "checked=1" in check.detail


def test_grid_incomplete_grid_with_contributions_warns() -> None:
    row = _single_row(percentage_contributions={"ty": {"sales": 100.0}})
    client = _FakeClient(
        grid_data=[row],
        tiles_data=[row],
        grid_metadata={"total_rows": 2, "total_columns": 1},
    )
    discovery = _Discovery(compare_periods=())
    execution = _component(client, discovery)._execute(_grid_config())
    assert execution.status == "warn"
    check = _check(execution, "percentage_contributions")
    assert check.status == "warn"
    assert "incomplete grid=1" in check.detail
    assert "checked=0" in check.detail


def test_grid_no_contribution_data_passes() -> None:
    row = _single_row()
    client = _FakeClient(
        grid_data=[row],
        tiles_data=[row],
        grid_metadata={"total_rows": 1, "total_columns": 1},
    )
    discovery = _Discovery(compare_periods=())
    execution = _component(client, discovery)._execute(_grid_config())
    assert execution.status == "pass"
    check = _check(execution, "percentage_contributions")
    assert check.status == "pass"
    assert "no contribution data returned" in check.detail


def test_grid_contribution_unchecked_reasons_are_reported() -> None:
    rows = [
        _single_row(
            l0_name="P1",
            master_cpy_country="A",
            timeline={"sales": None},
            percentage_contributions={"ty": {"sales": 10.0}},
        ),
        _single_row(
            l0_name="P2",
            master_cpy_country="B",
            timeline={"sales": 0.0},
            percentage_contributions={"ty": {"sales": 0.0}},
        ),
        _single_row(
            l0_name="P3",
            master_cpy_country="A",
            timeline={"sales": 5.0},
            percentage_contributions={},
        ),
        _single_row(
            l0_name="Subtotal",
            master_cpy_country="A",
            _row_type="subtotal",
            timeline={"sales": 5.0},
            percentage_contributions={"ty": {"sales": 100.0}},
        ),
    ]
    client = _FakeClient(
        grid_data=rows,
        tiles_data=rows,
        grid_metadata={"total_rows": 3, "total_columns": 1},
    )
    discovery = _Discovery(compare_periods=())
    execution = _component(client, discovery)._execute(_grid_config())
    check = _check(execution, "percentage_contributions")
    assert check.status == "pass"
    assert "checked=0" in check.detail
    for reason in (
        "null value=1",
        "missing contribution=1",
        "zero total=1",
        "incomplete grid=0",
        "subtotal/grand total row=1",
    ):
        assert reason in check.detail
