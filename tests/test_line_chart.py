from cortexeye_api.api_client import ApiResponse
from cortexeye_api.components import LineChartComponent
from cortexeye_api.discovery import KpiCatalog
from cortexeye_api.filters import FilterCatalog, FilterRow


class _AppConfig:
    currency_code = "EUR"
    global_config = {"plan_types": ["planned"], "start_of_week": "Th"}


class _Discovery:
    def application_config(self) -> _AppConfig:
        return _AppConfig()

    def timeline(self):
        timeline = {
            "start_week_id": 202601,
            "end_week_id": 202601,
            "start_date_id": "2026-03-05",
            "end_date_id": "2026-03-11",
        }
        compares = [
            {"period_type": "ly", "timeline": {}},
            {"period_type": "lly", "timeline": {}},
            {"period_type": "planned", "timeline": {}},
        ]
        return timeline, compares

    def cross_filters(self, selected=None) -> dict:
        return {"cascaded": [], "non_cascaded": []}

    def filters(self) -> FilterCatalog:
        return FilterCatalog(
            rows=(
                FilterRow("region", "Region", "store", "store", 1, 1, (), False),
                FilterRow(
                    "s2_name",
                    "Country",
                    "store",
                    "store",
                    2,
                    2,
                    ("region",),
                    False,
                    {"is_country": True},
                ),
            )
        )


def _row(day: str, sales: float, ly_sales: float, planned_sales: float) -> dict:
    return {
        "date_id": day,
        "week_start_date": "2026-03-05",
        "week_end_date": "2026-03-11",
        "timeline": {"sales": sales, "quantity": 1.0, "events": []},
        "compare_timeline": {"sales": ly_sales, "quantity": 1.0},
        "compare_timelines": {
            "ly": {"sales": ly_sales, "quantity": 1.0},
            "lly": {"sales": ly_sales / 2, "quantity": 1.0},
            "planned": {"sales": planned_sales, "quantity": None},
        },
    }


def _payload() -> dict:
    days = [f"2026-03-{day:02d}" for day in range(5, 12)]
    rows = [
        _row(day, 100.0 + index, 90.0 + index, 110.0 + index)
        for index, day in enumerate(days)
    ]
    return {"data": rows, "total_count": len(rows)}


def _component() -> LineChartComponent:
    return LineChartComponent(object(), _Discovery())


def _validate(payload: dict):
    component = _component()
    response = ApiResponse(status_code=200, elapsed_ms=10.0, payload=payload, text="")
    return component.validate(
        response,
        expected_kpis=["sales", "quantity"],
        compare_periods=["ly", "lly", "planned"],
        required_kpis=["sales"],
        timeline_payload={"start_date_id": "2026-03-05", "end_date_id": "2026-03-11"},
    )


def test_line_chart_valid_response_passes_all_checks() -> None:
    checks, rows = _validate(_payload())
    assert rows is not None
    assert len(rows) == 7
    assert all(check.status == "pass" for check in checks), checks


def test_line_chart_rejects_boolean_and_non_integer_total_count() -> None:
    for total_count in (True, "7", 6):
        payload = _payload()
        payload["total_count"] = total_count
        checks, _ = _validate(payload)
        statuses = {check.name: check.status for check in checks}
        assert statuses["response_shape"] == "fail"
        assert statuses["date_coverage"] == "fail"


def test_line_chart_payload_has_daily_aggregation() -> None:
    payload = _component().build_payload(["sales"])
    assert payload["component"] == "line-chart"
    assert payload["aggregation_levels"] == {
        "product_hierarchy": [],
        "store_hierarchy": [],
        "timeline": "date_id",
    }
    assert payload["mode"] == ["date_id"]
    assert payload["flags"] == {"country_hierarchy": "s2_name"}


def test_line_chart_week_granularity_validation_passes() -> None:
    component = _component()
    component._granularity = "week_id"
    rows = [
        {
            "week_id": 202601,
            "week_start_date": "2026-03-05",
            "week_end_date": "2026-03-11",
            "timeline": {"sales": 100.0, "events": []},
            "compare_timeline": {"sales": 90.0},
            "compare_timelines": {"ly": {"sales": 90.0}},
        },
        {
            "week_id": 202602,
            "week_start_date": "2026-03-12",
            "week_end_date": "2026-03-18",
            "timeline": {"sales": 110.0, "events": []},
            "compare_timeline": {"sales": 95.0},
            "compare_timelines": {"ly": {"sales": 95.0}},
        },
    ]
    response = ApiResponse(
        status_code=200,
        elapsed_ms=1.0,
        payload={"data": rows, "total_count": 2},
        text="",
    )
    checks, validated = component.validate(
        response,
        expected_kpis=["sales"],
        compare_periods=["ly"],
        required_kpis=["sales"],
        timeline_payload={
            "start_week_id": 202601,
            "end_week_id": 202602,
            "start_date_id": "2026-03-05",
            "end_date_id": "2026-03-13",
        },
    )
    assert validated is not None
    assert all(check.status == "pass" for check in checks), checks
    assert any(check.name == "week_coverage" for check in checks)


def test_line_chart_extract_values_sums_rows() -> None:
    component = _component()
    values = component._extract_values(_payload()["data"], "sales")
    assert values is not None
    assert values["timeline"] == sum(100.0 + index for index in range(7))
    assert values["compare_timelines"]["ly"] == sum(90.0 + index for index in range(7))
    assert values["compare_timelines"]["planned"] == sum(110.0 + index for index in range(7))


def test_line_chart_detects_invalid_week_and_missing_date() -> None:
    payload = _payload()
    payload["data"][0]["week_start_date"] = "2026-03-06"
    checks, _ = _validate(payload)
    statuses = {check.name: check.status for check in checks}
    assert statuses["week_bounds"] == "fail"
    assert statuses["week_start_matches_config"] == "fail"

    payload = _payload()
    payload["data"].pop()
    payload["total_count"] = len(payload["data"])
    checks, _ = _validate(payload)
    statuses = {check.name: check.status for check in checks}
    assert statuses["date_coverage"] == "fail"


def test_line_chart_compare_timeline_mismatch_fails() -> None:
    payload = _payload()
    payload["data"][0]["compare_timeline"] = {"sales": 1.0, "quantity": 1.0}
    checks, _ = _validate(payload)
    statuses = {check.name: check.status for check in checks}
    assert statuses["compare_timeline_matches_period"] == "fail"


def test_line_chart_sparse_nulls_are_warnings() -> None:
    payload = _payload()
    payload["data"][3]["timeline"]["quantity"] = None
    payload["data"][2]["compare_timelines"]["ly"]["quantity"] = None
    payload["data"][2]["compare_timeline"]["quantity"] = None
    checks, _ = _validate(payload)
    statuses = {check.name: check.status for check in checks}
    assert statuses["timeline_values_numeric"] == "warn"
    assert statuses["compare_period[ly]_numeric"] == "warn"
    assert not [check for check in checks if check.status == "fail"]


def test_line_chart_all_null_kpi_is_warning() -> None:
    payload = _payload()
    for row in payload["data"]:
        row["timeline"]["quantity"] = None
    checks, _ = _validate(payload)
    statuses = {check.name: check.status for check in checks}
    assert statuses["timeline_values_numeric"] == "warn"
    assert not [check for check in checks if check.status == "fail"]


def test_line_chart_non_finite_value_fails() -> None:
    payload = _payload()
    payload["data"][0]["timeline"]["quantity"] = "not-a-number"
    checks, _ = _validate(payload)
    statuses = {check.name: check.status for check in checks}
    assert statuses["timeline_values_numeric"] == "fail"


def test_line_chart_extract_values_handles_malformed_compare_timelines() -> None:
    rows = _payload()["data"]
    rows[1]["compare_timelines"] = []
    values = _component()._extract_values(rows, "sales")
    assert values is not None
    assert values["timeline"] == sum(100.0 + index for index in range(7))
    assert "ly" in values["compare_timelines"]


def test_line_chart_validate_with_zero_compare_periods() -> None:
    payload = _payload()
    component = _component()
    response = ApiResponse(status_code=200, elapsed_ms=1.0, payload=payload, text="")
    checks, _ = component.validate(
        response,
        expected_kpis=["sales", "quantity"],
        compare_periods=[],
        required_kpis=["sales"],
        timeline_payload={"start_date_id": "2026-03-05", "end_date_id": "2026-03-11"},
    )
    statuses = {check.name: check.status for check in checks}
    assert statuses["compare_periods_present"] == "pass"
    assert not [check for check in checks if check.status == "fail"]


def test_line_chart_lenient_downgrades_compare_failures() -> None:
    payload = _payload()
    for row in payload["data"]:
        row["compare_timelines"].pop("ly")
        row["compare_timeline"] = dict(row["compare_timelines"]["lly"])
    component = _component()
    response = ApiResponse(status_code=200, elapsed_ms=1.0, payload=payload, text="")
    checks, _ = component.validate(
        response,
        expected_kpis=["sales", "quantity"],
        compare_periods=["ly", "lly", "planned"],
        required_kpis=["sales"],
        timeline_payload={"start_date_id": "2026-03-05", "end_date_id": "2026-03-11"},
        lenient=True,
    )
    statuses = {check.name: check.status for check in checks}
    assert statuses["compare_periods_present"] == "warn"
    assert not [check for check in checks if check.status == "fail"]


class _FilterableDiscovery(_Discovery):
    def filters(self) -> FilterCatalog:
        return FilterCatalog(
            rows=(FilterRow("level_1", "Level 1", "group", "group", 1, 1, (), False),)
        )

    def kpis(self) -> KpiCatalog:
        return KpiCatalog(categories={"Sales": ["sales", "quantity"]}, by_key={})

    def cross_filter_options(self, dimension: str, attribute: str) -> list:
        return ["option_a", "option_b"]

    def cross_filters(self, selected=None) -> dict:
        return {"cascaded": [], "non_cascaded": [], "selected": selected or {}}


class _GapClient:
    """Returns a day gap (sparse slice) for filtered requests only."""

    def __init__(self) -> None:
        self.payloads: list[dict] = []

    def post(
        self,
        endpoint: str,
        body: dict,
        params: dict | None = None,
        timeout: float = 180,
    ) -> ApiResponse:
        self.payloads.append(body)
        payload = _payload()
        if body["cross_filters"].get("selected"):
            payload["data"].pop(3)
            for row in payload["data"]:
                mappings = [row["timeline"], row["compare_timeline"], *row["compare_timelines"].values()]
                for mapping in mappings:
                    mapping.pop("quantity")
            payload["total_count"] = len(payload["data"])
        return ApiResponse(status_code=200, elapsed_ms=1.0, payload=payload, text="")


def test_line_chart_filtered_slice_date_gap_warns_instead_of_failing() -> None:
    client = _GapClient()
    result = LineChartComponent(client, _FilterableDiscovery()).run_filtered()
    statuses = {check.name: check.status for check in result.checks}
    assert statuses["date_coverage"] == "warn"
    assert result.status == "warn"
    assert not [check for check in result.checks if check.status == "fail"]
    assert len(client.payloads) == 2
