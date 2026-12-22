import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from cortexeye_api.config import (
    DEFAULT_HIERARCHY_DIMENSIONS,
    clients_dir,
    list_clients,
    load_token,
    resolve_client,
)
from cortexeye_api.timelines import (
    RefreshInfo,
    Timeline,
    build_timeline_payload,
    comparable_period_types,
    fiscal_year_start,
    parse_years_back,
    previous_period_timeline,
    shifted_timeline,
    skipped_comparable_entries,
    week_id_for_date,
)

GLOBAL_CONFIG = {
    "start_of_week": "Th",
    "plan_types": ["planned"],
    "years_start_date": {
        "2023": {"start_of_day": 2, "start_of_month": 2},
        "2024": {"start_of_day": 29, "start_of_month": 1},
        "2025": {"start_of_day": 27, "start_of_month": 1},
        "2026": {"start_of_day": 5, "start_of_month": 2},
    },
    "applicable_timelines": [
        {
            "label": "Season till Date",
            "value": "std",
            "comparable_timeline": [
                {"label": "LY", "value": "ly"},
                {"label": "LLY", "value": "lly"},
                {"label": "Target", "value": "planned"},
            ],
        }
    ],
}


def test_fiscal_year_start_uses_zero_based_month() -> None:
    assert fiscal_year_start(GLOBAL_CONFIG["years_start_date"], 2026) == date(2026, 3, 5)
    assert fiscal_year_start(GLOBAL_CONFIG["years_start_date"], 2025) == date(2025, 2, 27)
    assert fiscal_year_start(GLOBAL_CONFIG["years_start_date"], 2024) == date(2024, 2, 29)


def test_build_timeline_payload_derives_weeks_and_dates() -> None:
    refresh = RefreshInfo(
        current_week=202641,
        last_refresh_date=date(2026, 12, 15),
        last_refresh_week=202640,
    )
    timeline, compares = build_timeline_payload(refresh, GLOBAL_CONFIG)
    assert timeline == {
        "start_week_id": 202601,
        "end_week_id": 202641,
        "start_date_id": "2026-03-05",
        "end_date_id": "2026-12-15",
    }
    assert compares == [
        {
            "period_type": "ly",
            "timeline": {
                "start_week_id": 202501,
                "end_week_id": 202541,
                "start_date_id": "2025-02-27",
                "end_date_id": "2025-12-09",
            },
        },
        {
            "period_type": "lly",
            "timeline": {
                "start_week_id": 202401,
                "end_week_id": 202441,
                "start_date_id": "2024-02-29",
                "end_date_id": "2024-12-10",
            },
        },
        {
            "period_type": "planned",
            "timeline": {
                "start_week_id": 202601,
                "end_week_id": 202641,
                "start_date_id": "2026-03-05",
                "end_date_id": "2026-12-15",
            },
        },
    ]


def test_comparable_period_types_follow_config() -> None:
    assert comparable_period_types(GLOBAL_CONFIG) == ["ly", "lly", "planned"]
    custom = {
        "plan_types": ["planned"],
        "applicable_timelines": [
            {
                "value": "std",
                "comparable_timeline": [
                    {"value": "planned"},
                    {"value": "custom"},
                    {"value": "ly"},
                ],
            }
        ],
    }
    assert comparable_period_types(custom) == ["planned", "ly"]


def test_build_timeline_payload_uses_configured_compare_order() -> None:
    refresh = RefreshInfo(current_week=202641, last_refresh_date=date(2026, 12, 15))
    custom = {
        **GLOBAL_CONFIG,
        "applicable_timelines": [
            {
                "value": "std",
                "comparable_timeline": [
                    {"label": "Target", "value": "planned"},
                    {"label": "LY", "value": "ly"},
                ],
            }
        ],
    }
    _, compares = build_timeline_payload(refresh, custom)
    assert [item["period_type"] for item in compares] == ["planned", "ly"]


def test_build_timeline_payload_rejects_unknown_timeline() -> None:
    refresh = RefreshInfo(current_week=202641, last_refresh_date=date(2026, 12, 15))
    with pytest.raises(ValueError, match="Timeline 'nope' not found"):
        build_timeline_payload(refresh, GLOBAL_CONFIG, timeline_value="nope")
    other = {
        **GLOBAL_CONFIG,
        "applicable_timelines": [
            {"value": "std", "comparable_timeline": []},
            {"value": "wtd", "comparable_timeline": []},
        ],
    }
    with pytest.raises(ValueError, match="not computed yet"):
        build_timeline_payload(refresh, other, timeline_value="wtd")


def test_unknown_comparable_period_is_skipped_not_raised() -> None:
    refresh = RefreshInfo(current_week=202641, last_refresh_date=date(2026, 12, 15))
    custom = {
        **GLOBAL_CONFIG,
        "applicable_timelines": [
            {
                "value": "std",
                "comparable_timeline": [
                    {"label": "Mystery", "value": "mystery_period"},
                    {"label": "Custom", "value": "custom"},
                ],
            }
        ],
    }
    timeline, compares = build_timeline_payload(refresh, custom)
    assert timeline["start_date_id"] == "2026-03-05"
    assert compares == []
    assert skipped_comparable_entries(custom) == ["mystery_period", "custom"]


def test_comparable_rules_are_derived_from_config_labels_not_hardcoded_values() -> None:
    refresh = RefreshInfo(current_week=202641, last_refresh_date=date(2026, 12, 15))
    config = {
        **GLOBAL_CONFIG,
        "plan_types": ["budget"],
        "plan_label": "Budget",
        "applicable_timelines": [
            {
                "value": "std",
                "comparable_timeline": [
                    {"label": "1 year ago", "short_label": "1YA", "value": "prior_year"},
                    {"label": "Previous Week", "short_label": "PW", "value": "prev_block"},
                    {"label": "Budget", "short_label": "Budget", "value": "annual_budget"},
                    {"label": "Custom", "short_label": "Custom", "value": "custom"},
                ],
            }
        ],
    }
    timeline, compares = build_timeline_payload(refresh, config)
    assert [item["period_type"] for item in compares] == [
        "prior_year",
        "prev_block",
        "annual_budget",
    ]
    assert compares[0]["timeline"] == {
        "start_week_id": 202501,
        "end_week_id": 202541,
        "start_date_id": "2025-02-27",
        "end_date_id": "2025-12-09",
    }
    assert compares[1]["timeline"]["start_date_id"] < timeline["start_date_id"]
    assert compares[1]["timeline"]["end_date_id"] < timeline["end_date_id"]
    assert compares[2]["timeline"] == timeline


def test_plan_label_from_config_matches_even_when_value_is_custom() -> None:
    refresh = RefreshInfo(current_week=202641, last_refresh_date=date(2026, 12, 15))
    config = {
        **GLOBAL_CONFIG,
        "plan_types": [],
        "plan_label": "Target",
        "applicable_timelines": [
            {
                "value": "std",
                "comparable_timeline": [
                    {"label": "Target", "short_label": "Target", "value": "my_target_value"}
                ],
            }
        ],
    }
    timeline, compares = build_timeline_payload(refresh, config)
    assert [item["period_type"] for item in compares] == ["my_target_value"]
    assert compares[0]["timeline"] == timeline


def test_alt_label_style_resolves_year_offsets() -> None:
    refresh = RefreshInfo(current_week=202641, last_refresh_date=date(2026, 12, 15))
    config = {
        **GLOBAL_CONFIG,
        "applicable_timelines": [
            {
                "value": "std",
                "comparable_timeline": [
                    {"label": "2 years ago", "short_label": "2YA", "value": "lly"},
                    {"label": "LLY", "short_label": "LLY", "value": "last_last_year"},
                ],
            }
        ],
    }
    _, compares = build_timeline_payload(refresh, config)
    assert [item["period_type"] for item in compares] == ["lly", "last_last_year"]
    expected_lly = {
        "start_week_id": 202401,
        "end_week_id": 202441,
        "start_date_id": "2024-02-29",
        "end_date_id": "2024-12-10",
    }
    assert compares[0]["timeline"] == expected_lly
    assert compares[1]["timeline"] == expected_lly


def test_previous_year_labels_resolve_as_year_shift() -> None:
    refresh = RefreshInfo(current_week=202641, last_refresh_date=date(2026, 12, 15))
    config = {
        **GLOBAL_CONFIG,
        "applicable_timelines": [
            {
                "value": "std",
                "comparable_timeline": [
                    {"label": "Previous Year", "short_label": "PY", "value": "prev_year"},
                    {"label": "X", "short_label": "PY", "value": "short_py"},
                ],
            }
        ],
    }
    _, compares = build_timeline_payload(refresh, config)
    assert [item["period_type"] for item in compares] == ["prev_year", "short_py"]
    expected = {
        "start_week_id": 202501,
        "end_week_id": 202541,
        "start_date_id": "2025-02-27",
        "end_date_id": "2025-12-09",
    }
    assert compares[0]["timeline"] == expected
    assert compares[1]["timeline"] == expected


def test_fiscal_year_start_requires_year_entry() -> None:
    with pytest.raises(KeyError):
        fiscal_year_start(GLOBAL_CONFIG["years_start_date"], 2030)


def test_resolve_client_profiles(tmp_path, monkeypatch) -> None:
    clients = tmp_path / "clients"
    (clients / "demo").mkdir(parents=True)
    (clients / "demo" / "profile.json").write_text(
        json.dumps(
            {
                "hosts": {
                    "prod": "https://demo.example",
                    "uat": "https://demo.uat.example",
                },
                "application_code": "42",
                "timeline_type": "std",
                "screen_name": "Demo",
                "verify_tls": False,
                "kpi_category_exclusions": {
                    "default": ["Weather Metrics", "Planned Metrics"],
                    "map": ["Planned Metrics"],
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("CORTEXEYE_CLIENTS_DIR", str(clients))
    assert list_clients() == ["demo"]
    client = resolve_client("demo", "prod")
    assert client.base_url == "https://demo.example"
    assert client.application_code == "42"
    assert client.timeline_type == "std"
    assert client.screen_name == "Demo"
    assert client.kpi_category_exclusions["default"] == (
        "Weather Metrics",
        "Planned Metrics",
    )
    assert client.kpi_category_exclusions["map"] == ("Planned Metrics",)
    with pytest.raises(ValueError):
        resolve_client("unknown", "prod")
    with pytest.raises(ValueError):
        resolve_client("demo", "staging")


def test_client_profiles_live_in_client_folders() -> None:
    assert list_clients()


def test_auth_files_are_gitignored() -> None:
    ignore_file = Path(".gitignore").read_text(encoding="utf-8")
    assert "auth/*.token" in ignore_file
    assert "reports/*" in ignore_file


def _write_profile(clients: Path, name: str, **overrides) -> None:
    (clients / name).mkdir(parents=True)
    profile = {"hosts": {"prod": "https://demo.example"}, "application_code": "42", **overrides}
    (clients / name / "profile.json").write_text(json.dumps(profile), encoding="utf-8")


def test_hierarchy_dimensions_default_to_product_and_store_and_can_be_overridden(
    tmp_path, monkeypatch
) -> None:
    clients = tmp_path / "clients"
    _write_profile(clients, "plain")
    _write_profile(clients, "renamed", hierarchy_dimensions={"product": "article"})
    _write_profile(clients, "broken", hierarchy_dimensions=["product"])
    monkeypatch.setenv("CORTEXEYE_CLIENTS_DIR", str(clients))
    assert resolve_client("plain").hierarchy_dimensions == DEFAULT_HIERARCHY_DIMENSIONS
    assert resolve_client("renamed").hierarchy_dimensions == {
        "product": "article",
        "store": "store",
    }
    with pytest.raises(ValueError, match="hierarchy_dimensions"):
        resolve_client("broken")


def test_shipped_profiles_resolve_for_every_host_without_code_changes() -> None:
    names = list_clients()
    assert names
    for name in names:
        profile = json.loads((clients_dir() / name / "profile.json").read_text(encoding="utf-8"))
        for env in profile["hosts"]:
            client = resolve_client(name, env)
            assert set(client.hierarchy_dimensions) == {"product", "store"}
            assert all(isinstance(value, str) and value for value in client.hierarchy_dimensions.values())
            assert client.screen_name
            assert client.timeline_type
            assert client.kpi_category_exclusions
            assert client.base_url.startswith("https://")


MIDWEEK_YEARS = {
    "2025": {"start_of_day": 3, "start_of_month": 0},  # Friday 2025-01-03
    "2026": {"start_of_day": 1, "start_of_month": 0},  # Thursday 2026-01-01
}


def test_year_shift_keeps_week_index_and_in_week_day_offset_when_year_starts_differ() -> None:
    # Week 12 of 2026 starts on 2026-03-19 and the refresh is one day later;
    # the matching 2025 week starts on 2025-03-21, so the shifted end is one day after that.
    refresh = RefreshInfo(current_week=202612, last_refresh_date=date(2026, 3, 20))
    shifted = shifted_timeline(refresh, MIDWEEK_YEARS, 1)
    assert shifted == Timeline(
        start_week_id=202501,
        end_week_id=202512,
        start_date_id="2025-01-03",
        end_date_id="2025-03-22",
    )
    assert shifted_timeline(refresh, MIDWEEK_YEARS, 0).end_date_id == "2026-03-20"


def test_year_shift_handles_a_leap_day_fiscal_start() -> None:
    years = {
        "2024": {"start_of_day": 29, "start_of_month": 1},
        "2023": {"start_of_day": 1, "start_of_month": 2},
    }
    refresh = RefreshInfo(current_week=202402, last_refresh_date=date(2024, 3, 14))
    shifted = shifted_timeline(refresh, years, 1)
    assert shifted == Timeline(
        start_week_id=202301,
        end_week_id=202302,
        start_date_id="2023-03-01",
        end_date_id="2023-03-15",
    )


def test_previous_period_is_the_adjacent_window_and_can_cross_a_fiscal_year() -> None:
    years = MIDWEEK_YEARS
    current = Timeline(202602, 202607, "2026-01-08", "2026-02-11")
    previous = previous_period_timeline(current, years)
    assert previous == Timeline(
        start_week_id=202548,
        end_week_id=202601,
        start_date_id="2025-12-04",
        end_date_id="2026-01-07",
    )
    assert date.fromisoformat(previous.end_date_id) + timedelta(days=1) == date.fromisoformat(
        current.start_date_id
    )


def test_previous_period_before_the_first_configured_year_is_rejected() -> None:
    current = Timeline(202502, 202507, "2025-01-09", "2025-02-12")
    with pytest.raises(ValueError, match="Cannot derive previous-period week ids"):
        previous_period_timeline(current, MIDWEEK_YEARS)


def test_week_id_for_date_uses_the_latest_fiscal_start_on_or_before_the_date() -> None:
    years = MIDWEEK_YEARS
    assert week_id_for_date(years, date(2025, 12, 31)) == 202552
    assert week_id_for_date(years, date(2026, 1, 1)) == 202601
    assert week_id_for_date(years, date(2025, 1, 2)) is None
    assert week_id_for_date(years, date(2025, 1, 9)) == 202501


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        ({"value": "2 years ago"}, 2),
        ({"label": "Last Year"}, 1),
        ({"short_label": "ly"}, 1),
        ({"value": "lly"}, 2),
        ({"label": "1 Year Ago"}, 1),
        ({"label": "Prior Year"}, 1),
        ({"label": "0 years ago"}, None),
        ({"label": "yoy"}, None),
        ({"value": 2026}, None),
        ({"value": "rolling"}, None),
    ],
)
def test_parse_years_back_understands_labels_but_ignores_unknown_text(
    entry: dict, expected: int | None
) -> None:
    assert parse_years_back(entry) == expected


def test_load_token_reports_an_unreadable_token_file(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("CORTEXEYE_TOKEN", raising=False)
    directory = tmp_path / "demo.token"
    directory.mkdir()
    with pytest.raises(FileNotFoundError, match="Cannot read token file"):
        load_token("demo", directory)
