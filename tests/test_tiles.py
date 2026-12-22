import random

import pytest

from cortexeye_api.api_client import ApiResponse
from cortexeye_api.components.support import candidate_filter_values, downgrade_compare_failures
from cortexeye_api.components.tiles import TilesComponent
from cortexeye_api.discovery import DiscoveryError, KpiCatalog
from cortexeye_api.filters import FilterCatalog, FilterRow
from cortexeye_api.results import CheckResult
from cortexeye_api.runner import parse_scenarios
from cortexeye_api.validators import (
    check_compare_periods,
    check_filter_effect,
    check_formula_descriptions,
    check_kpi_echo,
    check_numeric_values,
    check_total_count,
    check_value_consistency,
)


class FakeApplicationConfig:
    currency_code = "EUR"
    global_config = {"plan_types": ["planned"]}


class FakeDiscovery:
    def application_config(self) -> FakeApplicationConfig:
        return FakeApplicationConfig()

    def timeline(self) -> tuple[dict, list[dict]]:
        return (
            {
                "start_week_id": 202601,
                "end_week_id": 202641,
                "start_date_id": "2026-03-05",
                "end_date_id": "2026-12-15",
            },
            [
                {"period_type": "ly", "timeline": {}},
                {"period_type": "lly", "timeline": {}},
                {"period_type": "planned", "timeline": {}},
            ],
        )

    def cross_filters(self, selected=None) -> dict:
        return {"cascaded": [], "non_cascaded": [], "selected": selected or {}}

    def kpis(self) -> KpiCatalog:
        return KpiCatalog(categories={"Sales": ["sales", "quantity"]}, by_key={})


class FakeClient:
    pass


def _response(payload, status_code=200):
    return ApiResponse(status_code=status_code, elapsed_ms=10.0, payload=payload, text="")


def _row(**overrides):
    timeline = {"sales": 100.0, "quantity": 10.0}
    row = {
        "timeline": timeline,
        "compare_timeline": {"sales": 90.0, "quantity": 9.0},
        "compare_timelines": {
            "ly": {"sales": 90.0, "quantity": 9.0},
            "lly": {"sales": 80.0, "quantity": 8.0},
            "planned": {"sales": 110.0, "quantity": None},
        },
    }
    row.update(overrides)
    return row


def _component() -> TilesComponent:
    return TilesComponent(FakeClient(), FakeDiscovery())


def _payload(data=None, total_count=1):
    rows = data if data is not None else [_row()]
    metadata = {
        "kpi_formula_description": {
            "sales": {"description": "Sales", "formula": "Sales"},
            "quantity": {"description": "Quantity", "formula": "Quantity"},
        }
    }
    return {"data": [*rows, metadata], "total_count": total_count}


def test_tiles_payload_is_dynamic_and_complete() -> None:
    payload = _component().build_payload(["sales"], selected_filters={"l0_name": ["Kids Division"]})
    assert payload["component"] == "tiles"
    assert payload["filters"]["timeline"]["start_week_id"] == 202601
    assert [item["period_type"] for item in payload["filters"]["compare_timelines"]] == [
        "ly",
        "lly",
        "planned",
    ]
    assert payload["aggregation_levels"] == {}
    assert payload["kpis"] == ["sales"]
    assert payload["currency_code"] == "EUR"
    assert payload["mode"] == ["date_id"]
    assert payload["cross_filters"]["selected"] == {"l0_name": ["Kids Division"]}


def test_validate_good_response_allows_null_planned_values() -> None:
    component = _component()
    checks, row = component.validate(
        _response(_payload()),
        expected_kpis=["sales", "quantity"],
        compare_periods=["ly", "lly", "planned"],
        required_kpis=["sales"],
    )
    assert row is not None
    assert all(check.status == "pass" for check in checks), checks


def test_validate_missing_required_kpi_fails() -> None:
    component = _component()
    checks, _ = component.validate(
        _response(_payload()),
        expected_kpis=["sales", "missing_kpi"],
        compare_periods=["ly", "lly", "planned"],
        required_kpis=["missing_kpi"],
    )
    failed = [check for check in checks if check.status == "fail"]
    assert failed
    assert any(check.name == "required_kpis_present" for check in failed)


def test_validate_unexpected_kpi_fails() -> None:
    component = _component()
    checks, _ = component.validate(
        _response(_payload()),
        expected_kpis=["sales"],
        compare_periods=["ly", "lly", "planned"],
    )
    assert any(check.name == "no_unexpected_kpis" and check.status == "fail" for check in checks)


def test_total_count_mismatch_fails() -> None:
    result = check_total_count(_payload(total_count=2))
    assert result.status == "fail"
    assert check_total_count(_payload(total_count=1)).status == "pass"


def test_formula_descriptions_check() -> None:
    payload = _payload()
    assert check_formula_descriptions(payload, ["sales", "quantity"]).status == "pass"
    assert check_formula_descriptions(payload, ["sales", "missing"]).status == "fail"
    assert check_formula_descriptions({"data": [_row()], "total_count": 1}, ["sales"]).status == "warn"


def test_value_consistency_check() -> None:
    assert check_value_consistency("same", 100.0, 100.0000001, kpi="sales").status == "pass"
    assert check_value_consistency("diff", 100.0, 120.0, kpi="sales").status == "fail"
    assert check_value_consistency("none", 100.0, None, kpi="sales").status == "fail"
    assert check_value_consistency("both_null", None, None, kpi="sales").status == "pass"
    assert check_value_consistency("text", "n/a", "n/a", kpi="sales").status == "fail"


def test_validate_http_error_fails_fast() -> None:
    component = _component()
    checks, row = component.validate(
        _response({"error": "boom"}, status_code=500),
        expected_kpis=["sales"],
        compare_periods=["ly"],
    )
    assert row is None
    assert checks == [CheckResult("http_status", "fail", "HTTP 500: ")]


def test_compare_period_key_mismatch_fails() -> None:
    row = _row()
    row["compare_timelines"]["lly"] = {"sales": 1.0}
    checks = check_compare_periods(row, ["ly", "lly"], nullable_periods={"planned"})
    failed = [check for check in checks if check.status == "fail"]
    assert any(check.name == "compare_period[lly]" for check in failed)


def test_compare_timeline_can_match_any_compare_period() -> None:
    row = _row()
    row["compare_timeline"] = dict(row["compare_timelines"]["lly"])
    checks = check_compare_periods(row, ["ly", "lly"], nullable_periods={"planned"})
    matched = next(check for check in checks if check.name == "compare_timeline_matches_period")
    assert matched.status == "pass"
    assert "lly" in matched.detail


def test_echo_and_numeric_checks() -> None:
    echo = check_kpi_echo({"sales": 1.0}, ["sales", "other"], missing_expected_status="warn")
    statuses = {check.name: check.status for check in echo}
    assert statuses["requested_kpis_echoed"] == "warn"
    assert check_numeric_values("values", {"a": 1.0, "b": None}, allow_none=True).status == "pass"
    assert check_numeric_values("values", {"a": 1.0, "b": None}).status == "fail"
    assert check_numeric_values("values", {"a": float("nan")}).status == "fail"


def test_filter_effect_checks() -> None:
    changed = {check.name: check.status for check in check_filter_effect(100.0, 40.0, kpi="sales")}
    assert changed == {"filter_changes_value": "pass", "filter_narrows_value": "pass"}
    same = {check.name: check.status for check in check_filter_effect(100.0, 100.0, kpi="sales")}
    assert same == {"filter_changes_value": "fail"}
    higher = {check.name: check.status for check in check_filter_effect(100.0, 120.0, kpi="ros")}
    assert higher == {"filter_changes_value": "pass", "filter_narrows_value": "warn"}


def test_lenient_validation_downgrades_compare_failures() -> None:
    row = _row()
    del row["compare_timelines"]["planned"]
    component = _component()
    checks, _ = component.validate(
        _response(_payload([row])),
        expected_kpis=["sales", "quantity"],
        compare_periods=["ly", "lly", "planned"],
        required_kpis=["sales"],
        lenient=True,
    )
    statuses = {check.name: check.status for check in checks}
    assert statuses["compare_periods_present"] == "warn"
    assert not [check for check in checks if check.status == "fail"]


def test_lenient_validation_still_fails_on_non_numeric_compare_values() -> None:
    row = _row()
    row["compare_timelines"]["ly"]["sales"] = "n/a"
    del row["compare_timelines"]["planned"]
    checks, _ = _component().validate(
        _response(_payload([row])),
        expected_kpis=["sales", "quantity"],
        compare_periods=["ly", "lly", "planned"],
        required_kpis=["sales"],
        lenient=True,
    )
    statuses = {check.name: check.status for check in checks}
    assert statuses["compare_periods_present"] == "warn"
    assert statuses["compare_period[ly]_numeric"] == "fail"
    assert statuses["compare_period[lly]_numeric"] == "pass"
    assert statuses["compare_timeline_matches_period"] == "warn"
    assert "compare_period[planned]" not in statuses


def test_missing_compare_period_still_validates_the_periods_present() -> None:
    row = _row()
    del row["compare_timelines"]["planned"]
    row["compare_timelines"]["lly"]["quantity"] = float("inf")
    checks = check_compare_periods(row, ["ly", "lly", "planned"], nullable_periods={"planned"})
    statuses = {check.name: check.status for check in checks}
    assert statuses == {
        "compare_periods_present": "fail",
        "compare_period[ly]_numeric": "pass",
        "compare_period[lly]_numeric": "fail",
        "compare_timeline_matches_period": "pass",
    }


def test_downgrade_compare_failures_only_touches_coverage_checks() -> None:
    checks = [
        CheckResult("compare_periods_present", "fail", "x"),
        CheckResult("compare_period[ly]", "fail", "x"),
        CheckResult("compare_period[ly]_numeric", "fail", "x"),
        CheckResult("compare_timeline_matches_period", "fail", "x"),
        CheckResult("http_status", "fail", "x"),
        CheckResult("date_coverage", "fail", "x"),
        CheckResult("compare_period[lly]_numeric", "warn", "x"),
    ]
    downgraded = downgrade_compare_failures(checks)
    assert [(check.name, check.status) for check in downgraded] == [
        ("compare_periods_present", "warn"),
        ("compare_period[ly]", "warn"),
        ("compare_period[ly]_numeric", "fail"),
        ("compare_timeline_matches_period", "warn"),
        ("http_status", "fail"),
        ("date_coverage", "fail"),
        ("compare_period[lly]_numeric", "warn"),
    ]
    with_date = downgrade_compare_failures(checks, "date_coverage")
    assert (with_date[-2].name, with_date[-2].status) == ("date_coverage", "warn")
    assert [check.status for check in checks].count("fail") == 6


def test_candidate_filter_values_filters_and_samples_randomly() -> None:
    assert candidate_filter_values(["NA", "", None, "a", "b"]) == ["a", "b"]
    assert candidate_filter_values(["x", "y"], limit=0) == []
    values = list(range(100))
    candidates = candidate_filter_values(values, limit=4)
    assert len(candidates) == 4
    assert len(set(candidates)) == 4
    assert all(value in values for value in candidates)
    more = candidate_filter_values(values, limit=8)
    assert len(more) == 8
    assert len(set(more)) == 8
    assert candidate_filter_values(values, limit=4, rng=random.Random(7)) == (
        candidate_filter_values(values, limit=4, rng=random.Random(7))
    )


def test_validate_with_zero_compare_periods_passes() -> None:
    row = _row(compare_timelines={}, compare_timeline={})
    component = _component()
    checks, _ = component.validate(
        _response(_payload([row])),
        expected_kpis=["sales", "quantity"],
        compare_periods=[],
        required_kpis=["sales"],
    )
    statuses = {check.name: check.status for check in checks}
    assert statuses["compare_periods_present"] == "pass"
    assert not [check for check in checks if check.status == "fail"]


def test_parse_scenarios() -> None:
    assert parse_scenarios("baseline, filtered") == ["baseline", "filtered"]
    try:
        parse_scenarios("unknown")
    except ValueError as exc:
        assert "Unknown scenario" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_total_count_rejects_boolean_values() -> None:
    payload = _payload()
    payload["total_count"] = True
    assert check_total_count(payload).status == "fail"
    payload["total_count"] = 1
    assert check_total_count(payload).status == "pass"


class _FailFirstClient:
    def __init__(self) -> None:
        self.payloads: list[dict] = []

    def post(self, endpoint: str, body: dict, timeout: float = 180) -> ApiResponse:
        self.payloads.append(body)
        if len(self.payloads) == 1:
            return _response({"error": "boom"}, status_code=503)
        return _response(_payload())


def test_failed_baseline_is_requested_once_and_reused() -> None:
    client = _FailFirstClient()
    component = TilesComponent(client, FakeDiscovery())
    assert component.run_baseline().status == "fail"
    assert component.baseline_kpi == "sales"
    assert component.baseline_values is None
    result = component.run_all_kpis()
    assert [len(payload["kpis"]) for payload in client.payloads] == [1, 2]
    statuses = {check.name: check.status for check in result.checks}
    assert statuses["single_vs_all_kpi_consistency"] == "fail"


def test_successful_baseline_is_cached_across_scenarios() -> None:
    class _RecordingClient:
        def __init__(self) -> None:
            self.payloads: list[dict] = []

        def post(self, endpoint: str, body: dict, timeout: float = 180) -> ApiResponse:
            self.payloads.append(body)
            return _response(_payload())

    client = _RecordingClient()
    component = TilesComponent(client, FakeDiscovery())
    component.run_baseline()
    component.run_baseline()
    component.run_all_kpis()
    assert [len(payload["kpis"]) for payload in client.payloads] == [1, 2]
    assert component.baseline_values == {
        "timeline": 100.0,
        "compare_timelines": {"ly": 90.0, "lly": 80.0, "planned": 110.0},
    }


class _NoOptionsDiscovery(FakeDiscovery):
    def filters(self) -> FilterCatalog:
        return FilterCatalog(
            rows=(FilterRow("level_1", "Level 1", "group", "group", 1, 1, (), False),)
        )

    def cross_filter_options(self, dimension: str, attribute: str) -> list:
        raise DiscoveryError("cross-filter failed with HTTP 500")


def test_pick_filter_reports_why_no_filter_was_selected() -> None:
    component = TilesComponent(FakeClient(), _NoOptionsDiscovery())
    with pytest.raises(DiscoveryError) as excinfo:
        component._pick_filter()
    assert "No filter attribute returned selectable options" in str(excinfo.value)
    assert "group.level_1: cross-filter failed with HTTP 500" in str(excinfo.value)
