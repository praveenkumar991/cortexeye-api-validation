import json
from pathlib import Path
from typing import Any

import pytest

from cortexeye_api import runner
from cortexeye_api.api_client import ApiResponse
from cortexeye_api.components import TilesComponent, WidgetsComponent
from cortexeye_api.config import Client
from cortexeye_api.results import CheckResult
from cortexeye_api.runner import build_cross_checks, main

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

GET_PAYLOADS = {
    "application_configs": {
        "data": [
            {"name": "global_config", "data": GLOBAL_CONFIG},
            {"name": "basic_config", "data": {"user_defaults": {"default_currency_code": "XXX"}}},
            {
                "name": "last_refresh_data",
                "data": {"current_week": 202610, "last_refresh_date": "2026-03-09"},
            },
        ]
    },
    "filter_configurations": {
        "data": [
            {
                "columnName": "grp_code",
                "label": "Group",
                "dimension": "article",
                "category": "article",
                "level": 1,
                "displayOrder": 1,
            }
        ]
    },
    "kpi-list": {"data": {"Sales": {"sales": {}, "quantity": {}}}},
}

PROFILE = Client(
    name="demo",
    env="prod",
    base_url="https://demo.example",
    application_code="7",
    screen_name="Dashboard",
)


def _ok(payload: Any) -> ApiResponse:
    return ApiResponse(status_code=200, elapsed_ms=1.0, payload=payload, text=json.dumps(payload))


def _kpi_data_response(body: dict[str, Any]) -> ApiResponse:
    kpis = body["kpis"]
    periods = [item["period_type"] for item in body["filters"]["compare_timelines"]]
    filtered = any(
        item.get("values") and item.get("attribute_name") != "active"
        for block in [*body["cross_filters"]["cascaded"], *body["cross_filters"]["non_cascaded"]]
        for item in block.get("filters", [])
    )
    value = 40.0 if filtered else 100.0
    timeline = {kpi: value + index for index, kpi in enumerate(kpis)}
    previous = {kpi: value - 10 + index for index, kpi in enumerate(kpis)}
    return _ok(
        {
            "data": [
                {
                    "timeline": timeline,
                    "compare_timeline": dict(previous),
                    "compare_timelines": {period: dict(previous) for period in periods},
                },
                {"kpi_formula_description": {kpi: {"description": kpi, "formula": kpi} for kpi in kpis}},
            ],
            "total_count": 1,
        }
    )


class _FakeTransport:
    """Context-manager stand-in for CortexEyeClient with canned endpoints."""

    def __init__(self, *, fail_kpi_data: bool = False) -> None:
        self.client = PROFILE
        self.token_expiry = None
        self.fail_kpi_data = fail_kpi_data
        self.calls: list[tuple[str, str]] = []

    def __enter__(self) -> "_FakeTransport":
        return self

    def __exit__(self, *exc_info: object) -> bool:
        return False

    def get(self, path: str, **kwargs: Any) -> ApiResponse:
        self.calls.append(("GET", path))
        return _ok(next(payload for key, payload in GET_PAYLOADS.items() if key in path))

    def post(self, path: str, body: dict[str, Any], **kwargs: Any) -> ApiResponse:
        self.calls.append(("POST", path))
        if path.endswith("cross-filter"):
            return _ok({"data": {"grp_code": ["alpha", "beta"]}})
        if self.fail_kpi_data:
            return ApiResponse(status_code=503, elapsed_ms=1.0, payload=None, text="unavailable")
        return _kpi_data_response(body)


def _patch_cli(monkeypatch: pytest.MonkeyPatch, **transport_options: Any) -> _FakeTransport:
    transport = _FakeTransport(**transport_options)
    monkeypatch.setattr(runner, "resolve_client", lambda name, env: PROFILE)
    monkeypatch.setattr(runner, "load_token", lambda client, token_file=None: "opaque-token")
    monkeypatch.setattr(runner, "CortexEyeClient", lambda profile, token: transport)
    return transport


def _paths(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **transport_options: Any) -> list[str]:
    _patch_cli(monkeypatch, **transport_options)
    return [
        "--client",
        "demo",
        "--component",
        "tiles,widgets",
        "--scenarios",
        "baseline,all-kpis,filtered",
        "--report-dir",
        str(tmp_path / "json"),
        "--html-report",
        str(tmp_path / "html" / "report.html"),
    ]


def test_cli_run_writes_json_and_html_reports(monkeypatch, tmp_path) -> None:
    args = _paths(monkeypatch, tmp_path)
    assert main(args) == 0
    transport = runner.CortexEyeClient(PROFILE, "opaque-token")
    assert all(method == "GET" for method, _ in transport.calls[:3])
    posts = [path for method, path in transport.calls if method == "POST"]
    assert all(path.endswith(("kpi-data", "cross-filter")) for path in posts)
    assert sum(path.endswith("cross-filter") for path in posts) == 1
    json_files = list((tmp_path / "json").glob("run_*.json"))
    assert len(json_files) == 1
    report = json.loads(json_files[0].read_text(encoding="utf-8"))
    assert report["status"] == "pass"
    assert [component["component"] for component in report["components"]] == ["tiles", "widgets"]
    assert all(component["status"] == "pass" for component in report["components"])
    assert [check["name"] for check in report["cross_checks"]] == [
        "widgets_vs_tiles[timeline]",
        "widgets_vs_tiles[compare_timelines.ly]",
    ]
    assert report["discovery"]["skipped_compare_periods"] == ["custom"]
    assert report["discovery"]["compare_periods"] == ["ly"]
    html_path = tmp_path / "html" / "report.html"
    assert html_path.read_text(encoding="utf-8").startswith("<!DOCTYPE html>")


def test_cli_returns_1_when_a_check_fails(monkeypatch, tmp_path) -> None:
    args = _paths(monkeypatch, tmp_path, fail_kpi_data=True)
    assert main([*args[:6], "--component", "tiles", "--scenarios", "baseline", *args[6:]]) == 1
    report = json.loads(next(tmp_path.glob("json/run_*.json")).read_text(encoding="utf-8"))
    assert report["status"] == "fail"
    assert report["components"][0]["scenarios"][0]["checks"][0]["name"] == "http_status"


def test_cli_no_save_report_writes_nothing(monkeypatch, tmp_path) -> None:
    args = _paths(monkeypatch, tmp_path)
    assert main([*args, "--no-save-report"]) == 0
    assert list(tmp_path.iterdir()) == []


def test_cli_returns_2_for_setup_and_discovery_errors(monkeypatch, tmp_path) -> None:
    args = _paths(monkeypatch, tmp_path)
    assert main([*args, "--scenarios", "unknown", "--no-save-report"]) == 2
    assert main([*args, "--component", "nope", "--no-save-report"]) == 2
    assert main([*args, "--timeline", "rolling", "--no-save-report"]) == 2

    def missing_client(name: str, env: str) -> Client:
        raise ValueError(f"Unknown client '{name}'")

    monkeypatch.setattr(runner, "resolve_client", missing_client)
    assert main([*args, "--no-save-report"]) == 2


def test_cli_returns_2_when_reports_cannot_be_written(monkeypatch, tmp_path) -> None:
    args = _paths(monkeypatch, tmp_path)
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    assert main([*args, "--report-dir", str(blocker / "json")]) == 2


def test_cross_checks_only_compare_components_that_ran() -> None:
    transport = _FakeTransport()
    discovery = runner.Discovery(transport)
    tiles = TilesComponent(transport, discovery)
    widgets = WidgetsComponent(transport, discovery)
    tiles.run_baseline()
    widgets.run_baseline()
    checks = build_cross_checks([tiles, widgets])
    assert [check.name for check in checks] == [
        "widgets_vs_tiles[timeline]",
        "widgets_vs_tiles[compare_timelines.ly]",
    ]
    assert all(check.status == "pass" for check in checks)
    assert build_cross_checks([tiles]) == []
    assert build_cross_checks([]) == []
    widgets_only = [WidgetsComponent(transport, runner.Discovery(transport))]
    assert build_cross_checks(widgets_only) == []


def test_cross_checks_report_value_differences() -> None:
    class _Tiles:
        name = "tiles"
        baseline_kpi = "sales"
        baseline_values = {"timeline": 100.0, "compare_timelines": {"ly": 90.0}}

    class _Widgets:
        name = "widgets"
        baseline_kpi = "sales"
        baseline_values = {"timeline": 105.0, "compare_timelines": {"ly": 85.0}}

    checks = build_cross_checks([_Tiles(), _Widgets()])  # type: ignore[arg-type]
    assert checks == [
        CheckResult("widgets_vs_tiles[timeline]", "fail", "sales: expected=100.0 actual=105.0"),
        CheckResult(
            "widgets_vs_tiles[compare_timelines.ly]",
            "fail",
            "sales: expected=90.0 actual=85.0",
        ),
    ]
