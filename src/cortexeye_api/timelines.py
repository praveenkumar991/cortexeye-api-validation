"""Timeline derivation driven by application_configs."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

DEFAULT_TIMELINE = "std"

_PERIOD_NOUNS = r"(?:day|week|month|quarter|season|period)"


@dataclass(frozen=True)
class RefreshInfo:
    current_week: int
    last_refresh_date: date
    last_refresh_week: int | None = None


@dataclass(frozen=True)
class Timeline:
    start_week_id: int
    end_week_id: int
    start_date_id: str
    end_date_id: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "start_week_id": self.start_week_id,
            "end_week_id": self.end_week_id,
            "start_date_id": self.start_date_id,
            "end_date_id": self.end_date_id,
        }


def plan_types(global_config: dict[str, Any]) -> list[str]:
    return [p for p in global_config.get("plan_types", []) or [] if isinstance(p, str)]


def timeline_option(global_config: dict[str, Any], timeline_value: str) -> dict[str, Any]:
    options = global_config.get("applicable_timelines", []) or []
    for option in options:
        if isinstance(option, dict) and option.get("value") == timeline_value:
            return option
    available = [
        str(option.get("value"))
        for option in options
        if isinstance(option, dict) and option.get("value")
    ]
    raise ValueError(
        f"Timeline '{timeline_value}' not found in application config. Available: {', '.join(available)}"
    )


def _is_plan_comparable(entry: dict[str, Any], global_config: dict[str, Any]) -> bool:
    value = str(entry.get("value") or "")
    if value in plan_types(global_config):
        return True
    plan_label = global_config.get("plan_label")
    if isinstance(plan_label, str) and plan_label.strip():
        wanted = plan_label.strip().lower()
        labels = {
            str(entry.get("label") or "").strip().lower(),
            str(entry.get("short_label") or "").strip().lower(),
        }
        if wanted in labels:
            return True
    return False


def _years_back_from_text(text: str) -> int | None:
    lowered = text.strip().lower()
    if not lowered:
        return None
    match = re.search(r"(\d+)\s*(?:years?|yrs?|ya)\b", lowered)
    if match:
        years = int(match.group(1))
        return years if years > 0 else None
    match = re.match(r"^(l+)(y)$", lowered)
    if match:
        return len(match.group(1))
    match = re.match(r"^(p+)(y)$", lowered)
    if match:
        return len(match.group(1))
    if lowered in {"last year", "year ago", "previous year", "prior year"}:
        return 1
    if lowered in {"last last year", "year before last", "previous previous year"}:
        return 2
    return None


def parse_years_back(entry: dict[str, Any]) -> int | None:
    for key in ("value", "short_label", "label"):
        raw = entry.get(key)
        if not isinstance(raw, str):
            continue
        years = _years_back_from_text(raw)
        if years is not None:
            return years
    return None


def _is_previous_period_comparable(entry: dict[str, Any]) -> bool:
    label = str(entry.get("label") or "").strip().lower()
    short_label = str(entry.get("short_label") or "").strip().lower()
    if short_label and re.match(r"^p[a-z]$", short_label):
        return True
    if not label:
        return False
    if label.startswith(("previous", "prior", "prev")):
        return True
    return bool(re.search(rf"^last\s+{_PERIOD_NOUNS}s?$", label))


def comparable_rule(
    entry: dict[str, Any],
    global_config: dict[str, Any],
) -> tuple[str, int] | None:
    if _is_plan_comparable(entry, global_config):
        return ("plan", 0)
    years_back = parse_years_back(entry)
    if years_back is not None:
        return ("years_back", years_back)
    if _is_previous_period_comparable(entry):
        return ("previous_period", 0)
    return None


def comparable_entries(
    global_config: dict[str, Any],
    timeline_value: str = DEFAULT_TIMELINE,
) -> list[dict[str, Any]]:
    option = timeline_option(global_config, timeline_value)
    entries = option.get("comparable_timeline", []) or []
    return [entry for entry in entries if isinstance(entry, dict)]


def comparable_period_types(
    global_config: dict[str, Any],
    timeline_value: str = DEFAULT_TIMELINE,
) -> list[str]:
    periods: list[str] = []
    for entry in comparable_entries(global_config, timeline_value):
        value = entry.get("value")
        if not isinstance(value, str) or not value:
            continue
        if comparable_rule(entry, global_config) is None:
            continue
        if value not in periods:
            periods.append(value)
    return periods


def skipped_comparable_entries(
    global_config: dict[str, Any],
    timeline_value: str = DEFAULT_TIMELINE,
) -> list[str]:
    skipped: list[str] = []
    for entry in comparable_entries(global_config, timeline_value):
        if comparable_rule(entry, global_config) is None:
            skipped.append(str(entry.get("value") or entry.get("label") or "unknown"))
    return skipped


def fiscal_year_start(years_start_date: dict[str, Any], year: int) -> date:
    entry = years_start_date.get(str(year))
    if not isinstance(entry, dict):
        raise KeyError(f"years_start_date has no entry for {year}")
    # start_of_month follows JavaScript's 0-based month convention.
    return date(year, int(entry["start_of_month"]) + 1, int(entry["start_of_day"]))


def week_start_date(years_start_date: dict[str, Any], year: int, week: int) -> date:
    return fiscal_year_start(years_start_date, year) + timedelta(weeks=week - 1)


def week_id_for_date(years_start_date: dict[str, Any], day: date) -> int | None:
    years = sorted(
        int(year)
        for year in years_start_date
        if str(year).isdigit() and fiscal_year_start(years_start_date, int(year)) <= day
    )
    if not years:
        return None
    year = years[-1]
    start = fiscal_year_start(years_start_date, year)
    week = (day - start).days // 7 + 1
    return year * 100 + week


def current_timeline(refresh: RefreshInfo, years_start_date: dict[str, Any]) -> Timeline:
    year, week = divmod(refresh.current_week, 100)
    start = fiscal_year_start(years_start_date, year)
    return Timeline(
        start_week_id=year * 100 + 1,
        end_week_id=refresh.current_week,
        start_date_id=start.isoformat(),
        end_date_id=refresh.last_refresh_date.isoformat(),
    )


def shifted_timeline(
    refresh: RefreshInfo,
    years_start_date: dict[str, Any],
    years_back: int,
) -> Timeline:
    year, week = divmod(refresh.current_week, 100)
    current_week_start = week_start_date(years_start_date, year, week)
    offset_days = (refresh.last_refresh_date - current_week_start).days
    target_year = year - years_back
    target_start = fiscal_year_start(years_start_date, target_year)
    target_week_start = target_start + timedelta(weeks=week - 1)
    return Timeline(
        start_week_id=target_year * 100 + 1,
        end_week_id=target_year * 100 + week,
        start_date_id=target_start.isoformat(),
        end_date_id=(target_week_start + timedelta(days=offset_days)).isoformat(),
    )


def previous_period_timeline(current: Timeline, years_start_date: dict[str, Any]) -> Timeline:
    start = date.fromisoformat(current.start_date_id)
    end = date.fromisoformat(current.end_date_id)
    span_days = (end - start).days + 1
    prev_start = start - timedelta(days=span_days)
    prev_end = end - timedelta(days=span_days)
    start_week = week_id_for_date(years_start_date, prev_start)
    end_week = week_id_for_date(years_start_date, prev_end)
    if start_week is None or end_week is None:
        raise ValueError(
            f"Cannot derive previous-period week ids for {prev_start.isoformat()}..{prev_end.isoformat()}"
        )
    return Timeline(
        start_week_id=start_week,
        end_week_id=end_week,
        start_date_id=prev_start.isoformat(),
        end_date_id=prev_end.isoformat(),
    )


def compare_timeline(
    comparable: dict[str, Any],
    refresh: RefreshInfo,
    global_config: dict[str, Any],
    current: Timeline,
) -> Timeline | None:
    rule = comparable_rule(comparable, global_config)
    if rule is None:
        return None
    kind, years_back = rule
    if kind == "plan":
        return current
    if kind == "years_back":
        return shifted_timeline(refresh, global_config.get("years_start_date", {}), years_back)
    if kind == "previous_period":
        return previous_period_timeline(current, global_config.get("years_start_date", {}))
    return None


def build_timeline_payload(
    refresh: RefreshInfo,
    global_config: dict[str, Any],
    timeline_value: str = DEFAULT_TIMELINE,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    timeline_option(global_config, timeline_value)
    if timeline_value != DEFAULT_TIMELINE:
        raise ValueError(
            f"Timeline '{timeline_value}' is not computed yet; currently supported: {DEFAULT_TIMELINE}"
        )
    current = current_timeline(refresh, global_config.get("years_start_date", {}))
    compares: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in comparable_entries(global_config, timeline_value):
        period_type = entry.get("value")
        if not isinstance(period_type, str) or not period_type or period_type in seen:
            continue
        comparable = compare_timeline(entry, refresh, global_config, current)
        if comparable is None:
            continue
        seen.add(period_type)
        compares.append({"period_type": period_type, "timeline": comparable.to_dict()})
    return current.to_dict(), compares
