from cortexeye_api.filters import (
    FilterCatalog,
    FilterRow,
    build_cascaded_option_body,
    build_cross_filters,
    build_custom_option_body,
)


def _row(
    column: str,
    dimension: str,
    category: str,
    order: int,
    level: int | None = None,
    extra: dict | None = None,
) -> FilterRow:
    return FilterRow(
        column_name=column,
        label=column,
        dimension=dimension,
        category=category,
        level=level if level is not None else order,
        display_order=order,
        cascaded_from=(),
        is_disabled=False,
        extra=extra or {},
    )


CATALOG = FilterCatalog(
    rows=(
        _row("z_code", "dimension_a", "custom_group", 3),
        _row("alpha", "dimension_a", "custom_group", 1),
        _row("layer_2", "dimension_a", "dimension_a", 2),
        _row("layer_1", "dimension_a", "dimension_a", 1),
        _row("zone", "dimension_b", "dimension_b", 1),
    )
)


def test_catalog_groups_cascaded_and_non_cascaded_attributes() -> None:
    assert CATALOG.dimensions() == ["dimension_a", "dimension_b"]
    assert CATALOG.cascaded_attributes("dimension_a") == ["layer_1", "layer_2"]
    assert CATALOG.cascaded_attributes("dimension_b") == ["zone"]
    assert CATALOG.non_cascaded_attributes() == ["alpha", "z_code"]


def test_build_cross_filters_matches_expected_payload_shape() -> None:
    payload = build_cross_filters(
        CATALOG,
        application_code=12,
        screen_name="Dashboard",
    )
    assert set(payload) == {"cascaded", "non_cascaded"}
    assert len(payload["cascaded"]) == 2

    first_block = payload["cascaded"][0]
    assert first_block["attributes"] == [
        {"attribute_name": "layer_2", "dimension": "dimension_a", "filter_type": "cascaded"}
    ]
    assert first_block["filter_type"] == "cascaded"
    assert [item["attribute_name"] for item in first_block["filters"]] == [
        "layer_1",
        "layer_2",
        "active",
    ]
    assert first_block["filters"][0]["values"] == []
    assert first_block["filters"][0]["check_configuration"][0]["checkAll"] is True
    assert first_block["filters"][-1]["dimension"] == "dimension_a"
    assert first_block["is_urm_filter"] is False
    assert first_block["screen_name"] == "Dashboard"
    assert first_block["application_code"] == 12

    second_block = payload["cascaded"][1]
    assert second_block["attributes"][0]["attribute_name"] == "zone"
    assert [item["attribute_name"] for item in second_block["filters"]] == ["zone", "active"]
    assert second_block["filters"][-1]["dimension"] == "dimension_b"

    non_cascaded = payload["non_cascaded"]
    assert len(non_cascaded) == 1
    block = non_cascaded[0]
    assert block["attributes"] == [
        {"attribute_name": "alpha", "dimension": "dimension_a", "filter_type": "non-cascaded"},
        {"attribute_name": "z_code", "dimension": "dimension_a", "filter_type": "non-cascaded"},
    ]
    assert [item["attribute_name"] for item in block["filters"]] == [
        "alpha",
        "z_code",
        "active",
        "active",
    ]
    assert [item["dimension"] for item in block["filters"][-2:]] == [
        "dimension_a",
        "dimension_b",
    ]


def test_selected_filter_values_are_applied() -> None:
    payload = build_cross_filters(
        CATALOG,
        application_code=12,
        screen_name="Dashboard",
        selected={"layer_1": ["north"], "alpha": ["black"]},
    )
    first_filters = payload["cascaded"][0]["filters"]
    layer_1 = next(item for item in first_filters if item["attribute_name"] == "layer_1")
    assert layer_1["values"] == ["north"]
    assert layer_1["check_configuration"][0]["checkAll"] is False
    layer_2 = next(item for item in first_filters if item["attribute_name"] == "layer_2")
    assert layer_2["values"] == []
    assert layer_2["check_configuration"][0]["checkAll"] is True
    alpha = next(
        item
        for item in payload["non_cascaded"][0]["filters"]
        if item["attribute_name"] == "alpha"
    )
    assert alpha["values"] == ["black"]


def test_build_cascaded_option_body() -> None:
    body = build_cascaded_option_body(
        "layer_1",
        "dimension_a",
        application_code=12,
        screen_name="Dashboard",
    )
    assert body["attributes"] == [
        {"attribute_name": "layer_1", "dimension": "dimension_a", "filter_type": "cascaded"}
    ]
    assert body["filter_type"] == "cascaded"
    assert [item["attribute_name"] for item in body["filters"]] == ["layer_1", "active"]
    assert body["filters"][0]["filter_id"] == "layer_1"
    assert body["filters"][0]["check_configuration"][0]["checkAll"] is True
    assert body["application_code"] == 12
    assert body["screen_name"] == "Dashboard"


def test_build_custom_option_body() -> None:
    body = build_custom_option_body(CATALOG, application_code=12, screen_name="Dashboard")
    assert body["filter_type"] == "non-cascaded"
    assert [item["attribute_name"] for item in body["attributes"]] == ["alpha", "z_code"]
    assert [item["attribute_name"] for item in body["filters"]] == [
        "alpha",
        "z_code",
        "active",
        "active",
    ]
    assert body["screen_name"] == "Dashboard"
    assert body["application_code"] == 12


def test_rows_with_typed_extra_are_excluded_from_filter_attributes() -> None:
    catalog = FilterCatalog(
        rows=(
            _row("level_1", "dimension_a", "dimension_a", 1),
            _row("display_name", "dimension_a", "dimension_a", 2, extra={"visible_in": ["grid"]}),
            _row(
                "icon_blob",
                "dimension_a",
                "dimension_a",
                3,
                extra={"type": "image", "visible_in": ["grid"]},
            ),
        )
    )
    assert catalog.cascaded_attributes("dimension_a") == ["level_1", "display_name"]


def test_cross_filters_follow_catalog_dimensions() -> None:
    catalog = FilterCatalog(
        rows=(
            _row("region_code", "region", "region", 1),
            _row("region_name", "region", "region", 2),
            _row("tier", "region", "custom_attr", 3),
        )
    )
    payload = build_cross_filters(
        catalog,
        application_code=9,
        screen_name="Region Overview",
    )
    assert [block["attributes"][0]["dimension"] for block in payload["cascaded"]] == ["region"]
    block = payload["cascaded"][0]
    assert block["attributes"][0]["attribute_name"] == "region_name"
    assert [item["attribute_name"] for item in block["filters"]] == [
        "region_code",
        "region_name",
        "active",
    ]
    assert block["filters"][-1]["dimension"] == "region"
    assert block["screen_name"] == "Region Overview"
    assert block["application_code"] == 9
    non_cascaded = payload["non_cascaded"][0]
    assert non_cascaded["attributes"] == [
        {"attribute_name": "tier", "dimension": "region", "filter_type": "non-cascaded"}
    ]
    assert non_cascaded["filters"][-1]["dimension"] == "region"
