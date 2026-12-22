"""KPI tiles component."""

from __future__ import annotations

from typing import Any

from .kpi_data import KpiDataComponent


class TilesComponent(KpiDataComponent):
    name = "tiles"
    component = "tiles"
    aggregation_levels: dict[str, Any] = {}
    check_formula_metadata = True
