"""Filter configuration parsing and kpi-data cross_filters payload building."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class FilterRow:
    column_name: str
    label: str
    dimension: str
    category: str
    level: int
    display_order: int
    cascaded_from: tuple[str, ...]
    is_disabled: bool
    extra: dict[str, Any] = field(default_factory=dict)


def _is_filterable(row: FilterRow) -> bool:
    return not row.is_disabled and not row.extra.get("type")


@dataclass(frozen=True)
class FilterCatalog:
    rows: tuple[FilterRow, ...]

    def _enabled_sorted(self) -> list[FilterRow]:
        rows = [row for row in self.rows if _is_filterable(row)]
        return sorted(rows, key=lambda row: (row.display_order, row.level, row.column_name))

    def dimensions(self) -> list[str]:
        dimensions: list[str] = []
        for row in self.rows:
            if not _is_filterable(row) or not row.dimension:
                continue
            if row.dimension not in dimensions:
                dimensions.append(row.dimension)
        return dimensions

    def cascaded_attributes(self, dimension: str) -> list[str]:
        return [row.column_name for row in self.cascaded_rows(dimension)]

    def cascaded_rows(self, dimension: str) -> list[FilterRow]:
        return [
            row
            for row in self._enabled_sorted()
            if row.dimension == dimension and row.category == dimension
        ]

    def non_cascaded_rows(self) -> list[FilterRow]:
        return [row for row in self._enabled_sorted() if row.category != row.dimension]

    def non_cascaded_attributes(self) -> list[str]:
        return [row.column_name for row in self.non_cascaded_rows()]


def _active_filter(dimension: str) -> dict[str, Any]:
    return {
        "attribute_name": "active",
        "dimension": dimension,
        "values": [True, False],
        "operator": "in",
        "extra": {"initialData": [True, False]},
    }


def _cascaded_filter(attribute: str, dimension: str, values: list[Any]) -> dict[str, Any]:
    return {
        "attribute_name": attribute,
        "filter_type": "cascaded",
        "operator": "in",
        "values": list(values),
        "dimension": dimension,
        "filter_id": attribute,
        "category": dimension,
        "check_configuration": [
            {"checkAll": not values, "meta": {}},
            {"unCheckedRows": []},
        ],
    }


def build_cross_filters(
    catalog: FilterCatalog,
    *,
    application_code: int,
    screen_name: str,
    selected: dict[str, list[Any]] | None = None,
) -> dict[str, Any]:
    chosen = selected or {}
    dimensions = catalog.dimensions()
    cascaded_blocks: list[dict[str, Any]] = []
    for dimension in dimensions:
        attributes = catalog.cascaded_attributes(dimension)
        if not attributes:
            continue
        cascaded_blocks.append(
            {
                "attributes": [
                    {
                        "attribute_name": attributes[-1],
                        "dimension": dimension,
                        "filter_type": "cascaded",
                    }
                ],
                "filter_type": "cascaded",
                "filters": [
                    _cascaded_filter(attribute, dimension, chosen.get(attribute, []))
                    for attribute in attributes
                ]
                + [_active_filter(dimension)],
                "is_urm_filter": False,
                "screen_name": screen_name,
                "application_code": application_code,
            }
        )

    non_cascaded_blocks: list[dict[str, Any]] = []
    non_cascaded_rows = catalog.non_cascaded_rows()
    if non_cascaded_rows:
        non_cascaded_blocks.append(
            {
                "attributes": [
                    {
                        "attribute_name": row.column_name,
                        "dimension": row.dimension,
                        "filter_type": "non-cascaded",
                    }
                    for row in non_cascaded_rows
                ],
                "filter_type": "non-cascaded",
                "filters": [
                    {
                        "attribute_name": row.column_name,
                        "dimension": row.dimension,
                        "values": list(chosen.get(row.column_name, [])),
                    }
                    for row in non_cascaded_rows
                ]
                + [_active_filter(dimension) for dimension in dimensions],
                "is_urm_filter": False,
                "screen_name": screen_name,
                "application_code": application_code,
            }
        )

    return {"cascaded": cascaded_blocks, "non_cascaded": non_cascaded_blocks}


def build_cascaded_option_body(
    attribute: str,
    dimension: str,
    *,
    application_code: int,
    screen_name: str,
) -> dict[str, Any]:
    return {
        "attributes": [
            {"attribute_name": attribute, "dimension": dimension, "filter_type": "cascaded"}
        ],
        "filter_type": "cascaded",
        "filters": [_cascaded_filter(attribute, dimension, []), _active_filter(dimension)],
        "is_urm_filter": False,
        "screen_name": screen_name,
        "application_code": application_code,
    }


def build_custom_option_body(
    catalog: FilterCatalog,
    *,
    application_code: int,
    screen_name: str,
) -> dict[str, Any]:
    rows = catalog.non_cascaded_rows()
    return {
        "attributes": [
            {
                "attribute_name": row.column_name,
                "dimension": row.dimension,
                "filter_type": "non-cascaded",
            }
            for row in rows
        ],
        "filter_type": "non-cascaded",
        "filters": [
            {"attribute_name": row.column_name, "dimension": row.dimension, "values": []}
            for row in rows
        ]
        + [_active_filter(dimension) for dimension in catalog.dimensions()],
        "is_urm_filter": False,
        "screen_name": screen_name,
        "application_code": application_code,
    }
