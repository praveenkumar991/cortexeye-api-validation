"""Live API discovery for application config, filters, KPI list and filter options."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

from . import filters as filter_payloads
from .api_client import ApiResponse, CortexEyeClient
from .filters import FilterCatalog, FilterRow
from .timelines import DEFAULT_TIMELINE, RefreshInfo, build_timeline_payload


class DiscoveryError(RuntimeError):
    """Raised when a prerequisite discovery endpoint fails."""


@dataclass(frozen=True)
class SplitConfig:
    key: str
    label: str
    values: tuple[str, ...]


@dataclass(frozen=True)
class ApplicationConfig:
    """Typed subset of application_configs used to build payloads."""

    global_config: dict[str, Any]
    basic_config: dict[str, Any]
    last_refresh: RefreshInfo
    currency_code: str
    splits: tuple[SplitConfig, ...] = ()

    def timeline(
        self,
        timeline_value: str = DEFAULT_TIMELINE,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        return build_timeline_payload(
            self.last_refresh,
            self.global_config,
            timeline_value=timeline_value,
        )


@dataclass(frozen=True)
class KpiInfo:
    key: str
    display_name: str
    category: str
    perc_contribution_flag: bool | None
    metadata: dict[str, Any]


@dataclass(frozen=True)
class KpiCatalog:
    """KPI catalog with component-aware category exclusions from the profile."""

    categories: dict[str, list[str]]
    by_key: dict[str, KpiInfo]
    category_exclusions: dict[str, tuple[str, ...]] = field(default_factory=dict)

    @property
    def all_keys(self) -> list[str]:
        return [key for keys in self.categories.values() for key in keys]

    def keys_for_component(self, component: str) -> list[str]:
        key = component.strip().lower()
        policy = self.category_exclusions.get(key)
        if policy is None:
            policy = self.category_exclusions.get("default", ())
        excluded = {category.strip().lower() for category in policy}
        keys: list[str] = []
        for category, category_keys in self.categories.items():
            if category.strip().lower() in excluded:
                continue
            keys.extend(category_keys)
        return keys

    def splits_for_key(self, key: str) -> tuple[str, ...]:
        info = self.by_key.get(key)
        if info is None:
            return ()
        raw = info.metadata.get("splits")
        if not isinstance(raw, list):
            return ()
        return tuple(str(value) for value in raw if isinstance(value, str) and value)

    def keys_with_split_for_component(self, component: str, split_key: str) -> list[str]:
        return [
            key
            for key in self.keys_for_component(component)
            if split_key in self.splits_for_key(key)
        ]

    def baseline_key_for(self, component: str) -> str:
        keys = self.keys_for_component(component)
        if not keys:
            raise DiscoveryError(f"kpi-list returned no applicable KPIs for component '{component}'")
        return keys[0]

    @property
    def baseline_key(self) -> str:
        return self.baseline_key_for("tiles")


_ERROR_SNIPPET_CHARS = 300


def _require_ok(name: str, response: ApiResponse) -> Any:
    if not response.ok:
        snippet = response.text[:_ERROR_SNIPPET_CHARS].replace("\n", " ")
        raise DiscoveryError(f"{name} failed with HTTP {response.status_code}: {snippet}")
    if response.payload is None:
        raise DiscoveryError(f"{name} did not return valid JSON")
    return response.payload


def _entry_data(payload: Any, name: str) -> Any:
    entries = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        raise DiscoveryError("application_configs response missing data list")
    return next(
        (
            entry.get("data")
            for entry in entries
            if isinstance(entry, dict) and entry.get("name") == name
        ),
        None,
    )


def _named_entry(payload: Any, name: str) -> Any:
    data = _entry_data(payload, name)
    if data is None:
        raise DiscoveryError(f"application_configs missing entry '{name}'")
    return data


def _required(source: Any, key: str, context: str) -> Any:
    if not isinstance(source, dict) or key not in source:
        raise DiscoveryError(f"{context} is missing '{key}'")
    return source[key]


def _as_int(value: Any, context: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise DiscoveryError(f"{context} must be an integer, got {value!r}") from exc


def _int_or_default(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _parse_last_refresh(raw: Any) -> RefreshInfo:
    context = "last_refresh_data"
    current_week = _as_int(_required(raw, "current_week", context), f"{context}.current_week")
    refresh_date = _required(raw, "last_refresh_date", context)
    try:
        parsed_date = date.fromisoformat(str(refresh_date))
    except ValueError as exc:
        raise DiscoveryError(
            f"{context}.last_refresh_date must be an ISO date, got {refresh_date!r}"
        ) from exc
    raw_week = raw.get("last_refresh_week") if isinstance(raw, dict) else None
    last_refresh_week = (
        _as_int(raw_week, f"{context}.last_refresh_week") if raw_week is not None else None
    )
    return RefreshInfo(
        current_week=current_week,
        last_refresh_date=parsed_date,
        last_refresh_week=last_refresh_week,
    )


def _parse_splits(raw: Any) -> tuple[SplitConfig, ...]:
    if not isinstance(raw, list):
        return ()
    splits: list[SplitConfig] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        key = item.get("key")
        if not isinstance(key, str) or not key.strip():
            continue
        values = item.get("values")
        clean_values = tuple(
            str(value) for value in values if value is not None
        ) if isinstance(values, list) else ()
        splits.append(
            SplitConfig(
                key=key.strip(),
                label=str(item.get("label") or key),
                values=clean_values,
            )
        )
    return tuple(splits)


def parse_kpi_catalog(
    payload: Any,
    category_exclusions: dict[str, tuple[str, ...]] | None = None,
) -> KpiCatalog:
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise DiscoveryError("kpi-list response missing data object")
    categories: dict[str, list[str]] = {}
    by_key: dict[str, KpiInfo] = {}
    for category, metrics in data.items():
        if not isinstance(metrics, dict):
            continue
        keys: list[str] = []
        for key, metadata in metrics.items():
            meta = metadata if isinstance(metadata, dict) else {}
            flag = meta.get("perc_contribution_flag")
            info = KpiInfo(
                key=key,
                display_name=str(meta.get("display_name") or key),
                category=str(category),
                perc_contribution_flag=flag if isinstance(flag, bool) else None,
                metadata=meta,
            )
            keys.append(key)
            by_key[key] = info
        categories[str(category)] = keys
    return KpiCatalog(
        categories=categories,
        by_key=by_key,
        category_exclusions=dict(category_exclusions or {}),
    )


def parse_filter_catalog(payload: Any) -> FilterCatalog:
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        raise DiscoveryError("filter_configurations/canvas response missing data list")
    rows: list[FilterRow] = []
    for item in data:
        if not isinstance(item, dict) or not item.get("columnName"):
            continue
        cascaded_from = item.get("cascadedFrom")
        extra = item.get("extra")
        rows.append(
            FilterRow(
                column_name=str(item["columnName"]),
                label=str(item.get("label") or item["columnName"]),
                dimension=str(item.get("dimension") or ""),
                category=str(item.get("category") or ""),
                level=_int_or_default(item.get("level")),
                display_order=_int_or_default(item.get("displayOrder")),
                cascaded_from=(
                    tuple(str(value) for value in cascaded_from)
                    if isinstance(cascaded_from, list)
                    else ()
                ),
                is_disabled=bool(item.get("isDisabled", False)),
                extra=dict(extra) if isinstance(extra, dict) else {},
            )
        )
    return FilterCatalog(rows=tuple(rows))


def parse_application_config(payload: Any) -> ApplicationConfig:
    global_config = _named_entry(payload, "global_config")
    basic_config = _named_entry(payload, "basic_config")
    last_refresh = _named_entry(payload, "last_refresh_data")
    if not isinstance(global_config, dict) or not isinstance(basic_config, dict):
        raise DiscoveryError("application_configs entries have unexpected shape")
    refresh = _parse_last_refresh(last_refresh)
    defaults = basic_config.get("user_defaults")
    currency = defaults.get("default_currency_code") if isinstance(defaults, dict) else None
    if not isinstance(currency, str) or not currency:
        raise DiscoveryError("application_configs missing default_currency_code")
    return ApplicationConfig(
        global_config=global_config,
        basic_config=basic_config,
        last_refresh=refresh,
        currency_code=currency,
        splits=_parse_splits(_entry_data(payload, "splits")),
    )


@dataclass
class Discovery:
    """Lazy, cached live discovery for one client/environment."""

    client: CortexEyeClient
    timeline_value: str | None = None
    _application_config: ApplicationConfig | None = field(default=None, init=False, repr=False)
    _filters: FilterCatalog | None = field(default=None, init=False, repr=False)
    _kpis: KpiCatalog | None = field(default=None, init=False, repr=False)
    _options: dict[tuple[str, str], list[Any]] = field(default_factory=dict, init=False, repr=False)
    _custom_options: dict[str, list[Any]] | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.timeline_value is None:
            self.timeline_value = self.client.client.timeline_type

    @property
    def application_code(self) -> int:
        raw = self.client.client.application_code
        try:
            return int(raw)
        except ValueError as exc:
            raise DiscoveryError(
                f"Client profile application_code must be numeric, got {raw!r}"
            ) from exc

    @property
    def screen_name(self) -> str:
        return self.client.client.screen_name

    def hierarchy_dimension(self, hierarchy: str) -> str:
        """Filter dimension that backs a payload hierarchy key, from the profile."""
        return self.client.client.hierarchy_dimensions.get(hierarchy, hierarchy)

    def application_config(self) -> ApplicationConfig:
        if self._application_config is None:
            response = self.client.get(
                "/api/v1/cortexeye/be/application-config/application_configs"
            )
            payload = _require_ok("application_configs", response)
            self._application_config = parse_application_config(payload)
        return self._application_config

    def filters(self) -> FilterCatalog:
        if self._filters is None:
            response = self.client.get(
                "/api/v1/cortexeye/be/application-config/filter_configurations/canvas"
            )
            payload = _require_ok("filter_configurations/canvas", response)
            self._filters = parse_filter_catalog(payload)
        return self._filters

    def kpis(self) -> KpiCatalog:
        if self._kpis is None:
            response = self.client.get("/api/v1/cortexeye/be/kpi/kpi-list")
            payload = _require_ok("kpi-list", response)
            self._kpis = parse_kpi_catalog(
                payload,
                self.client.client.kpi_category_exclusions,
            )
        return self._kpis

    def cross_filters(self, selected: dict[str, list[Any]] | None = None) -> dict[str, Any]:
        return filter_payloads.build_cross_filters(
            self.filters(),
            application_code=self.application_code,
            screen_name=self.screen_name,
            selected=selected,
        )

    def timeline(
        self,
        timeline_value: str | None = None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        return self.application_config().timeline(
            timeline_value or self.timeline_value or DEFAULT_TIMELINE
        )

    def cross_filter_options(self, dimension: str, attribute: str) -> list[Any]:
        cache_key = (dimension, attribute)
        if cache_key not in self._options:
            body = filter_payloads.build_cascaded_option_body(
                attribute,
                dimension,
                application_code=self.application_code,
                screen_name=self.screen_name,
            )
            response = self.client.post(
                "/api/v1/cortexeye/be/filters/cross-filter",
                body,
                timeout=90,
            )
            payload = _require_ok(f"cross-filter[{attribute}]", response)
            data = payload.get("data") if isinstance(payload, dict) else None
            values = data.get(attribute) if isinstance(data, dict) else None
            if not isinstance(values, list):
                raise DiscoveryError(f"cross-filter response missing option list for '{attribute}'")
            self._options[cache_key] = values
        return list(self._options[cache_key])

    def custom_filter_options(self) -> dict[str, list[Any]]:
        if self._custom_options is None:
            body = filter_payloads.build_custom_option_body(
                self.filters(),
                application_code=self.application_code,
                screen_name=self.screen_name,
            )
            response = self.client.post(
                "/api/v1/cortexeye/be/filters/cross-filter",
                body,
                timeout=120,
            )
            payload = _require_ok("cross-filter[non-cascaded]", response)
            data = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(data, dict):
                raise DiscoveryError("cross-filter non-cascaded response missing data object")
            self._custom_options = {
                str(key): list(value) if isinstance(value, list) else []
                for key, value in data.items()
            }
        return {key: list(value) for key, value in self._custom_options.items()}
