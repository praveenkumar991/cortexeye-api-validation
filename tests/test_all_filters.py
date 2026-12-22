from typing import Any

from cortexeye_api.api_client import ApiResponse
from cortexeye_api.components.tiles import TilesComponent
from cortexeye_api.discovery import KpiCatalog, KpiInfo
from cortexeye_api.filters import FilterCatalog, FilterRow, build_cross_filters


class _AppConfig:
    currency_code = "EUR"
    global_config = {"plan_types": ["planned"]}


class _Discovery:
    def application_config(self) -> _AppConfig:
        return _AppConfig()

    def timeline(self):
        timeline = {
            "start_week_id": 202601,
            "end_week_id": 202642,
            "start_date_id": "2026-03-05",
            "end_date_id": "2026-12-20",
        }
        compares = [{"period_type": "ly", "timeline": {}}]
        return timeline, compares

    def filters(self) -> FilterCatalog:
        return FilterCatalog(
            rows=(
                FilterRow("l0_name", "L0", "product", "product", 1, 1, (), False),
                FilterRow("l1_name", "L1", "product", "product", 2, 2, (), False),
                FilterRow("country", "Country", "store", "store", 1, 1, (), False),
                FilterRow("gender", "Gender", "product", "channel", 1, 3, (), False),
            )
        )

    def kpis(self) -> KpiCatalog:
        keys = ["sales", "quantity"]
        return KpiCatalog(
            categories={"Sales": keys},
            by_key={
                key: KpiInfo(key, key, "Sales", None, {}) for key in keys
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

    def custom_filter_options(self) -> dict[str, list[str]]:
        return {"gender": ["opt3", "opt4"]}


class _FakeClient:
    def __init__(self) -> None:
        self.payloads: list[dict[str, Any]] = []

    def post(self, endpoint: str, body: dict[str, Any], timeout: float = 180) -> ApiResponse:
        self.payloads.append(body)
        kpis = list(body["kpis"])
        timeline = {kpi: 100.0 for kpi in kpis}
        compare = {"ly": {kpi: 90.0 for kpi in kpis}}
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


def test_all_filters_sends_one_request_with_all_attributes_and_kpis() -> None:
    client = _FakeClient()
    component = TilesComponent(client, _Discovery())
    result = component.run_all_filters()
    assert result.status == "pass"
    assert len(client.payloads) == 1
    payload = client.payloads[0]
    assert payload["kpis"] == ["sales", "quantity"]
    cross = payload["cross_filters"]
    assert set(cross) == {"cascaded", "non_cascaded"}
    product = next(block for block in cross["cascaded"] if block["attributes"][0]["dimension"] == "product")
    store = next(block for block in cross["cascaded"] if block["attributes"][0]["dimension"] == "store")
    assert [item["attribute_name"] for item in product["filters"]] == [
        "l0_name",
        "l1_name",
        "active",
    ]
    assert [item["attribute_name"] for item in store["filters"]] == ["country", "active"]
    assert [item["attribute_name"] for item in cross["non_cascaded"][0]["attributes"]] == [
        "gender"
    ]
    names = {check.name for check in result.checks}
    assert {
        "payload_product_cascaded_attributes",
        "payload_store_cascaded_attributes",
        "payload_non_cascaded_attributes",
        "payload_kpis",
    }.issubset(names)


def test_all_filters_payload_completeness_detects_missing_attributes() -> None:
    component = TilesComponent(_FakeClient(), _Discovery())
    payload = component.build_payload(["sales", "quantity"])
    payload["cross_filters"] = {"cascaded": [], "non_cascaded": []}
    checks = component._payload_completeness_checks(payload, ["sales", "quantity"])
    failed = [check.name for check in checks if check.status == "fail"]
    assert "payload_product_cascaded_attributes" in failed
    assert "payload_store_cascaded_attributes" in failed
    assert "payload_non_cascaded_attributes" in failed


def _selected_values(body: dict[str, Any]) -> dict[str, list[Any]]:
    selected: dict[str, list[Any]] = {}
    for block in [*body["cross_filters"]["cascaded"], *body["cross_filters"]["non_cascaded"]]:
        for item in block.get("filters", []):
            if item.get("values") and item["attribute_name"] != "active":
                selected[item["attribute_name"]] = item["values"]
    return selected


class _SparseFilteredClient(_FakeClient):
    """Returns a narrower slice with no compare periods for filtered requests."""

    def post(self, endpoint: str, body: dict[str, Any], timeout: float = 180) -> ApiResponse:
        response = super().post(endpoint, body, timeout)
        if _selected_values(body):
            row = response.payload["data"][0]
            row.pop("compare_timelines")
            row["timeline"] = {key: 40.0 for key in row["timeline"]}
        return response


def test_filtered_slice_is_validated_leniently() -> None:
    result = TilesComponent(_SparseFilteredClient(), _Discovery()).run_filtered()
    statuses = {check.name: check.status for check in result.checks}
    assert statuses["compare_periods_present"] == "warn"
    assert statuses["filter_changes_value"] == "pass"
    assert result.status == "warn"
    assert not [check for check in result.checks if check.status == "fail"]


def test_filtered_slice_http_error_still_fails() -> None:
    class _FailingClient(_SparseFilteredClient):
        def post(self, endpoint: str, body: dict[str, Any], timeout: float = 180) -> ApiResponse:
            response = super().post(endpoint, body, timeout)
            if _selected_values(body):
                return ApiResponse(status_code=503, elapsed_ms=1.0, payload=None, text="unavailable")
            return response

    result = TilesComponent(_FailingClient(), _Discovery()).run_filtered()
    assert result.status == "fail"
    assert any(check.name == "http_status" and check.status == "fail" for check in result.checks)


def test_filtered_slice_with_non_numeric_compare_value_fails() -> None:
    class _BadCompareClient(_SparseFilteredClient):
        def post(self, endpoint: str, body: dict[str, Any], timeout: float = 180) -> ApiResponse:
            response = super().post(endpoint, body, timeout)
            if _selected_values(body):
                response.payload["data"][0]["compare_timelines"] = {"ly": {"sales": "n/a"}}
            return response

    result = TilesComponent(_BadCompareClient(), _Discovery()).run_filtered()
    assert result.status == "fail"
    statuses = {check.name: check.status for check in result.checks}
    assert statuses["compare_period[ly]_numeric"] == "fail"
    assert statuses["filter_changes_value"] == "pass"
