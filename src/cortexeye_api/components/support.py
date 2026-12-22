"""Small, shared helpers for kpi-data validation components."""

from __future__ import annotations

import random
from typing import Any

from ..results import CheckResult


def candidate_filter_values(
    values: list[Any],
    limit: int = 4,
    *,
    rng: random.Random | None = None,
) -> list[Any]:
    """Return up to ``limit`` distinct, randomly selected selectable values."""
    if limit <= 0:
        return []
    cleaned: list[Any] = []
    for value in values:
        if value is None:
            continue
        if isinstance(value, str):
            text = value.strip()
            if not text or text.upper() == "NA":
                continue
        if value not in cleaned:
            cleaned.append(value)
    if len(cleaned) <= limit:
        return cleaned
    return (rng or random).sample(cleaned, limit)


_LENIENT_CHECK_NAMES = frozenset(
    {"compare_periods_present", "compare_period_keys", "compare_timeline_matches_period"}
)


def _is_lenient_check(name: str, also: frozenset[str]) -> bool:
    if name in _LENIENT_CHECK_NAMES or name in also:
        return True
    return name.startswith("compare_period[") and not name.endswith("_numeric")


def downgrade_compare_failures(checks: list[CheckResult], *also: str) -> list[CheckResult]:
    """Downgrade compare-period *coverage* failures to warnings for filtered slices.

    Non-numeric values (``compare_period[...]_numeric``) are never downgraded.
    """
    extra = frozenset(also)
    result: list[CheckResult] = []
    for check in checks:
        if check.status == "fail" and _is_lenient_check(check.name, extra):
            result.append(CheckResult(check.name, "warn", check.detail))
        else:
            result.append(check)
    return result
