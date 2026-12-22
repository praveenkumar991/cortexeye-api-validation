import json
from datetime import date
from typing import Any

import pytest

from cortexeye_api.api_client import ApiResponse
from cortexeye_api.config import Client
from cortexeye_api.discovery import (
    Discovery,
    DiscoveryError,
    KpiCatalog,
    KpiInfo,
    parse_application_config,
    parse_filter_catalog,
    parse_kpi_catalog,
)
from cortexeye_api.runner import build_discovery_summary
from cortexeye_api.timelines import RefreshInfo

EXCLUSIONS = {
    "default": ("Weather Metrics", "Planned Metrics"),
    "map": ("Planned Metrics",),
}

PATH_APPLICATION_CONFIGS = "/api/v1/cortexeye/be/application-config/application_configs"
PATH_FILTERS = "/api/v1/cortexeye/be/application-config/filter_configurations/canvas"
PATH_KPI_LIST = "/api/v1/cortexeye/be/kpi/kpi-list"
PATH_CROSS_FILTER = "/api/v1/cortexeye/be/filters/cross-filter"

GLOBAL_CONFIG = {
    "start_of_week": "Mo",
    "plan_types": ["plan"],
    "years_start_date": {
        "2025": {"start_of_month": 0, "start_of_day": 6},
        "2026": {"start_of_month": 0, "start_of_day": 5},
    },
    "applicable_timelines": [
        {
            "value": "std",
            "comparable_timeline": [
                {"label": "LY", "value": "ly"},
                {"label": "Custom", "value": "custom"},
            ],
        }
    ],
}

FILTER_CONFIGURATION = {
    "data": [
        {
            "columnName": "grp_code",
            "label": "Group",
            "dimension": "article",
            "category": "article",
            "level": 1,
            "displayOrder": 1,
        },
        {
            "columnName": "grp_name",
            "label": "Group Name",
            "dimension": "article",
            "category": "article",
            "level": 2,
            "displayOrder": 2,
        },
        {
            "columnName": "flag",
            "label": "Flag",
            "dimension": "article",
            "category": "custom",
            "level": 1,
            "displayOrder": 3,
        },
        {"label": "row without a column name"},
    ]
}

KPI_LIST = {
    "data": {
        "Sales": {"rev": {"display_name": "Revenue", "perc_contribution_flag": True}},
        "Weather Metrics": {"temp": {}},
    }
}


def _application_configs(global_config: dict[str, Any]) -> dict[str, Any]:
    return {
        "data": [
            {"name": "global_config", "data": global_config},
            {"name": "basic_config", "data": {"user_defaults": {"default_currency_code": "XXX"}}},
            {
                "name": "last_refresh_data",
                "data": {
                    "current_week": 202610,
                    "last_refresh_date": "2026-03-09",
                    "last_refresh_week": 202609,
                },
            },
            {
                "name": "splits",
                "data": [{"key": "bucket", "label": "Bucket", "values": ["low", "high"]}],
            },
        ]
    }


def _ok(payload: Any) -> ApiResponse:
    return ApiResponse(status_code=200, elapsed_ms=1.0, payload=payload, text=json.dumps(payload))


def _http(status_code: int, text: str = "boom") -> ApiResponse:
    return ApiResponse(status_code=status_code, elapsed_ms=1.0, payload=None, text=text)


def _responses(**overrides: ApiResponse) -> dict[str, ApiResponse]:
    return {
        PATH_APPLICATION_CONFIGS: _ok(_application_configs(GLOBAL_CONFIG)),
        PATH_FILTERS: _ok(FILTER_CONFIGURATION),
        PATH_KPI_LIST: _ok(KPI_LIST),
        PATH_CROSS_FILTER: _ok({"data": {"grp_code": ["alpha", "beta"]}}),
        **overrides,
    }


class _FakeTransport:
    """Stands in for CortexEyeClient: answers by path and records every call."""

    def __init__(self, responses: dict[str, ApiResponse], **profile: Any) -> None:
        fields = {
            "name": "demo",
            "env": "prod",
            "base_url": "https://demo.example",
            "application_code": "7",
            "screen_name": "Dashboard",
            **profile,
        }
        self.client = Client(**fields)
        self.responses = responses
        self.calls: list[tuple[str, str, Any]] = []

    def get(self, path: str, **kwargs: Any) -> ApiResponse:
        self.calls.append(("GET", path, None))
        return self.responses[path]

    def post(self, path: str, body: Any, **kwargs: Any) -> ApiResponse:
        self.calls.append(("POST", path, body))
        return self.responses[path]

    def paths(self) -> list[str]:
        return [path for _, path, _ in self.calls]


def _catalog() -> KpiCatalog:
    return KpiCatalog(
        categories={
            "Sales": ["sales", "quantity"],
            "Weather Metrics": ["avg_temp"],
            "Planned Metrics": ["planned_sales"],
        },
        by_key={},
        category_exclusions=EXCLUSIONS,
    )


def test_component_kpi_filtering_excludes_weather_and_planned() -> None:
    catalog = _catalog()
    assert catalog.keys_for_component("tiles") == ["sales", "quantity"]
    assert catalog.keys_for_component("line-chart") == ["sales", "quantity"]
    assert catalog.baseline_key_for("tiles") == "sales"
    assert catalog.baseline_key == "sales"


def test_map_component_includes_weather_but_never_planned() -> None:
    catalog = _catalog()
    assert catalog.keys_for_component("map") == ["sales", "quantity", "avg_temp"]
    assert "planned_sales" not in catalog.keys_for_component("map")


def test_component_without_profile_exclusions_keeps_every_category() -> None:
    catalog = KpiCatalog(categories=_catalog().categories, by_key={})
    assert catalog.keys_for_component("tiles") == ["sales", "quantity", "avg_temp", "planned_sales"]


def test_parse_kpi_catalog_applies_profile_exclusions() -> None:
    payload = {
        "data": {
            "Sales": {"sales": {"display_name": "Sales Value"}},
            "Weather Metrics": {"avg_temp": {"display_name": "Temperature"}},
            "Planned Metrics": {"planned_sales": {"display_name": "Planned Sales"}},
        }
    }
    catalog = parse_kpi_catalog(payload, EXCLUSIONS)
    assert catalog.all_keys == ["sales", "avg_temp", "planned_sales"]
    assert catalog.keys_for_component("tiles") == ["sales"]
    assert catalog.keys_for_component("map") == ["sales", "avg_temp"]


def test_component_split_filtering_uses_kpi_metadata_splits() -> None:
    catalog = KpiCatalog(
        categories={
            "Sales": ["sales", "quantity"],
            "Weather Metrics": ["temp"],
            "Planned Metrics": ["planned_sales"],
        },
        by_key={
            "sales": KpiInfo("sales", "Sales", "Sales", None, {"splits": ["price_bucket", "promo_flag"]}),
            "quantity": KpiInfo("quantity", "Quantity", "Sales", None, {"splits": ["promo_flag"]}),
            "temp": KpiInfo("temp", "Temp", "Weather Metrics", None, {"splits": ["price_bucket"]}),
            "planned_sales": KpiInfo(
                "planned_sales", "Planned", "Planned Metrics", None, {"splits": ["price_bucket"]}
            ),
        },
        category_exclusions=EXCLUSIONS,
    )
    assert catalog.splits_for_key("sales") == ("price_bucket", "promo_flag")
    assert catalog.splits_for_key("missing") == ()
    assert catalog.keys_with_split_for_component("split-stack", "price_bucket") == ["sales"]
    assert catalog.keys_with_split_for_component("split-stack", "promo_flag") == [
        "sales",
        "quantity",
    ]


def test_parse_kpi_catalog_defaults_missing_metadata() -> None:
    catalog = parse_kpi_catalog({"data": {"Sales": {"sales": "text", "qty": {}}}})
    assert catalog.by_key["sales"].display_name == "sales"
    assert catalog.by_key["sales"].perc_contribution_flag is None
    assert catalog.by_key["qty"].metadata == {}
    with pytest.raises(DiscoveryError, match="kpi-list"):
        parse_kpi_catalog({"data": []})


def test_parse_application_config_reads_live_values() -> None:
    config = Discovery(_FakeTransport(_responses())).application_config()
    assert config.currency_code == "XXX"
    assert config.last_refresh == RefreshInfo(202610, date(2026, 3, 9), 202609)
    assert [split.key for split in config.splits] == ["bucket"]


def test_parse_filter_catalog_skips_rows_without_a_column() -> None:
    catalog = Discovery(_FakeTransport(_responses())).filters()
    assert [row.column_name for row in catalog.rows] == ["grp_code", "grp_name", "flag"]
    assert catalog.cascaded_attributes("article") == ["grp_code", "grp_name"]
    assert catalog.non_cascaded_attributes() == ["flag"]


def test_discovery_fetches_each_endpoint_once_and_summarises_skipped_periods() -> None:
    transport = _FakeTransport(
        _responses(),
        kpi_category_exclusions={"default": ("Weather Metrics",)},
    )
    discovery = Discovery(transport)
    first = build_discovery_summary(discovery)
    second = build_discovery_summary(discovery)
    assert first == second
    assert transport.paths() == [PATH_APPLICATION_CONFIGS, PATH_KPI_LIST, PATH_FILTERS]
    assert first["currency_code"] == "XXX"
    assert first["kpi_count"] == 1
    assert first["kpi_total_count"] == 2
    assert first["dimensions"] == ["article"]
    assert first["cascaded_filters"] == {"article": 2}
    assert first["non_cascaded"] == 1
    assert first["compare_periods"] == ["ly"]
    assert first["skipped_compare_periods"] == ["custom"]
    assert first["timeline"] == {
        "start_week_id": 202601,
        "end_week_id": 202610,
        "start_date_id": "2026-01-05",
        "end_date_id": "2026-03-09",
    }


def test_discovery_reports_no_skipped_periods_when_every_entry_is_resolved() -> None:
    only_ly = {"value": "std", "comparable_timeline": [{"value": "ly"}]}
    configs = _ok(_application_configs({**GLOBAL_CONFIG, "applicable_timelines": [only_ly]}))
    summary = build_discovery_summary(Discovery(_FakeTransport(_responses(**{PATH_APPLICATION_CONFIGS: configs}))))
    assert summary["skipped_compare_periods"] == []
    assert summary["compare_periods"] == ["ly"]


def test_discovery_cross_filter_options_are_fetched_once_per_attribute() -> None:
    transport = _FakeTransport(_responses())
    discovery = Discovery(transport)
    options = discovery.cross_filter_options("article", "grp_code")
    assert discovery.cross_filter_options("article", "grp_code") == options == ["alpha", "beta"]
    assert transport.paths() == [PATH_CROSS_FILTER]
    method, _, body = transport.calls[0]
    assert method == "POST"
    assert body["attributes"] == [
        {"attribute_name": "grp_code", "dimension": "article", "filter_type": "cascaded"}
    ]
    assert body["application_code"] == 7
    assert body["screen_name"] == "Dashboard"
    options.append("gamma")
    assert discovery.cross_filter_options("article", "grp_code") == ["alpha", "beta"]


def test_discovery_custom_filter_options_are_fetched_once() -> None:
    options = {"data": {"flag": ["on"], "other": "not-a-list"}}
    transport = _FakeTransport(_responses(**{PATH_CROSS_FILTER: _ok(options)}))
    discovery = Discovery(transport)
    assert discovery.custom_filter_options() == {"flag": ["on"], "other": []}
    assert discovery.custom_filter_options() == {"flag": ["on"], "other": []}
    assert transport.paths() == [PATH_FILTERS, PATH_CROSS_FILTER]


def test_discovery_cross_filter_options_requires_an_option_list() -> None:
    transport = _FakeTransport(_responses(**{PATH_CROSS_FILTER: _ok({"data": {"other": ["x"]}})}))
    with pytest.raises(DiscoveryError, match="grp_code"):
        Discovery(transport).cross_filter_options("article", "grp_code")


def test_discovery_rejects_failed_or_non_json_endpoints() -> None:
    transport = _FakeTransport(_responses(**{PATH_KPI_LIST: _http(503, "unavailable")}))
    with pytest.raises(DiscoveryError, match="HTTP 503"):
        Discovery(transport).kpis()
    transport = _FakeTransport(_responses(**{PATH_KPI_LIST: _http(200, "not json")}))
    with pytest.raises(DiscoveryError, match="valid JSON"):
        Discovery(transport).kpis()


def test_discovery_requires_a_numeric_application_code() -> None:
    transport = _FakeTransport(_responses(), application_code="seven")
    with pytest.raises(DiscoveryError, match="numeric"):
        Discovery(transport).cross_filters()


def _configs_with_last_refresh(last_refresh: Any) -> dict[str, Any]:
    configs = _application_configs(GLOBAL_CONFIG)
    for entry in configs["data"]:
        if entry["name"] == "last_refresh_data":
            entry["data"] = last_refresh
    return configs


@pytest.mark.parametrize(
    ("last_refresh", "message"),
    [
        ({"last_refresh_date": "2026-03-09"}, "current_week"),
        ({"current_week": "ten", "last_refresh_date": "2026-03-09"}, "must be an integer"),
        ({"current_week": 202610, "last_refresh_date": "09/03/2026"}, "ISO date"),
        (
            {"current_week": 202610, "last_refresh_date": "2026-03-09", "last_refresh_week": "x"},
            "last_refresh_week",
        ),
        (None, "missing entry 'last_refresh_data'"),
    ],
)
def test_malformed_last_refresh_is_a_clear_discovery_error(
    last_refresh: Any, message: str
) -> None:
    with pytest.raises(DiscoveryError, match=message):
        parse_application_config(_configs_with_last_refresh(last_refresh))


def test_missing_config_entries_and_currency_are_discovery_errors() -> None:
    with pytest.raises(DiscoveryError, match="missing entry 'basic_config'"):
        parse_application_config({"data": [{"name": "global_config", "data": {}}]})
    with pytest.raises(DiscoveryError, match="data list"):
        parse_application_config({"data": {"global_config": {}}})
    configs = _application_configs(GLOBAL_CONFIG)
    configs["data"][1]["data"] = {"user_defaults": {}}
    with pytest.raises(DiscoveryError, match="default_currency_code"):
        parse_application_config(configs)


def test_filter_rows_tolerate_odd_optional_fields() -> None:
    payload = {
        "data": [
            {
                "columnName": "a",
                "level": "high",
                "cascadedFrom": "parent",
                "extra": ["x"],
                "isDisabled": True,
            },
            {"columnName": "b", "level": "2", "displayOrder": "3"},
        ]
    }
    catalog = parse_filter_catalog(payload)
    assert [
        (row.column_name, row.level, row.display_order, row.cascaded_from, row.extra, row.is_disabled)
        for row in catalog.rows
    ] == [("a", 0, 0, (), {}, True), ("b", 2, 3, (), {}, False)]
    with pytest.raises(DiscoveryError, match="filter_configurations"):
        parse_filter_catalog({"data": {"not": "a list"}})


def test_timeline_value_must_exist_in_applicable_timelines() -> None:
    discovery = Discovery(_FakeTransport(_responses()), timeline_value="rolling")
    with pytest.raises(ValueError, match="Timeline 'rolling' not found"):
        build_discovery_summary(discovery)
