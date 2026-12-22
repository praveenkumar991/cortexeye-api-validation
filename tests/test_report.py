import json

from cortexeye_api.html_report import render_html, write_html_report
from cortexeye_api.results import (
    CheckResult,
    ComponentResult,
    RunReport,
    ScenarioResult,
    worst_status,
)
from cortexeye_api.runner import build_parser, parse_components


def _report() -> RunReport:
    scenario = ScenarioResult(
        name="all-filters",
        checks=[CheckResult("filter_options", "pass", "3 attributes <ok>")],
        duration_ms=12.0,
        details=[
            {
                "dimension": "dimension_a",
                "attribute": "layer_1",
                "filter_type": "cascaded",
                "option_count": 3,
                "selected_value": "north",
                "baseline_value": 100.0,
                "filtered_value": 40.0,
                "changed": True,
                "status": "pass",
                "detail": "",
            }
        ],
    )
    return RunReport(
        client="demo",
        env="prod",
        generated_at="2026-01-01T00:00:00+00:00",
        token_expires_at="2026-01-01T01:00:00+00:00",
        discovery={"currency_code": "XXX", "dimensions": ["dimension_a"]},
        components=[ComponentResult(component="tiles", scenarios=[scenario])],
        cross_checks=[CheckResult("tiles_vs_line_chart[timeline]", "pass", "sales: 100 == 100")],
    )


def test_render_html_contains_interactive_sections_and_escapes() -> None:
    html = render_html(_report())
    assert "CortexEye API Validation" in html
    assert "statusFilter" in html
    assert "all-filters" in html
    assert "layer_1" in html
    assert "tiles_vs_line_chart[timeline]" in html
    assert "&lt;ok&gt;" in html
    assert "<script>alert" not in html


def test_render_html_is_self_contained() -> None:
    html = render_html(_report()).lower()
    for external in ("http://", "https://", "src=", "<link", "@import", "url(", "fetch("):
        assert external not in html
    assert html.count("<script>") == 1
    assert "<style>" in html


def test_render_html_escapes_dynamic_values_in_text_and_attributes() -> None:
    hostile = 'x" onmouseover="alert(1)<script>'
    scenario = ScenarioResult(
        name=hostile,
        checks=[CheckResult(hostile, "warn", f"<img src=x onerror=alert(1)>{hostile}")],
        request={"note": "</pre><script>alert(1)</script>"},
        details=[{"dimension": hostile, "attribute": "<b>&", "status": "warn"}],
    )
    report = RunReport(
        client=hostile,
        env="<env>",
        generated_at="t",
        token_expires_at=None,
        discovery={"dimensions": [hostile], "timeline": {"start": 1}},
        components=[ComponentResult(component=hostile, scenarios=[scenario])],
    )
    html = render_html(report)
    assert "<script>alert(1)</script>" not in html
    assert '<img src=x onerror=alert(1)>' not in html
    assert "&lt;img src=x onerror=alert(1)&gt;" in html
    assert "&lt;/pre&gt;&lt;script&gt;" in html
    assert "onmouseover=&quot;alert(1)" in html
    assert "&lt;env&gt;" in html
    assert "&lt;b&gt;&amp;" in html
    assert "s.dataset.component === tab.dataset.component" in html


def test_render_html_shows_the_keys_each_detail_row_carries() -> None:
    scenario = ScenarioResult(
        name="all-kpis",
        checks=[CheckResult("widget_kpi_batches", "warn", "x")],
        details=[
            {"chunk": 1, "kpis": ["a", "b"], "kpi_count": 2, "status": "pass", "detail": "ok"},
            {"chunk": 2, "kpis": ["c"], "kpi_count": 1, "status": "warn", "detail": "sparse"},
        ],
    )
    report = RunReport(
        client="demo",
        env="prod",
        generated_at="t",
        token_expires_at=None,
        discovery={},
        components=[ComponentResult(component="widgets", scenarios=[scenario])],
    )
    html = render_html(report)
    assert "<th>chunk</th><th>kpis</th><th>kpi_count</th><th>detail</th>" in html
    assert '<td class="num">1</td>' in html
    assert "[&quot;a&quot;, &quot;b&quot;]" in html
    assert html.count('class="detail-row"') == 2
    assert 'detail-row" data-status="warn"' in html


def test_render_html_counts_checks_and_scenarios() -> None:
    html = render_html(_report())
    assert '<div class="value">1 / 0 / 0</div>' in html
    assert '<div class="value">2 / 0 / 0</div>' in html
    assert "Cross-component checks" in html
    assert 'data-component="tiles"' in html
    assert 'data-status="pass"' in html
    assert '<span class="badge pass">PASS</span>' in html


def test_render_html_marks_cross_checks_failed() -> None:
    report = _report()
    report.cross_checks = [CheckResult("cross", "fail", "values differ")]
    html = render_html(report)
    assert '<h2>Cross-component checks <span class="badge fail">FAIL</span></h2>' in html
    assert 'CortexEye API Validation <span class="badge fail">FAIL</span>' in html
    assert '<div class="label">Overall</div>\n      <div class="value">FAIL</div></div>' in html


def test_write_html_report_writes_file(tmp_path) -> None:
    path = tmp_path / "nested" / "report.html"
    assert write_html_report(_report(), path) == str(path)
    assert path.read_text(encoding="utf-8").startswith("<!DOCTYPE html>")


def test_worst_status_orders_pass_warn_fail() -> None:
    assert worst_status([]) == "pass"
    assert worst_status(["pass", "pass"]) == "pass"
    assert worst_status(["pass", "warn"]) == "warn"
    assert worst_status(["warn", "fail", "pass"]) == "fail"
    assert worst_status(["unknown"]) == "pass"


def test_report_status_aggregates_components_and_cross_checks() -> None:
    passing = ScenarioResult(name="baseline", checks=[CheckResult("http_status", "pass", "HTTP 200")])
    warning = ScenarioResult(name="all-kpis", checks=[CheckResult("sparse", "warn", "nulls")])
    failing = ScenarioResult(name="filtered", checks=[CheckResult("http_status", "fail", "HTTP 500")])
    assert (passing.status, warning.status, failing.status) == ("pass", "warn", "fail")
    tiles = ComponentResult(component="tiles", scenarios=[passing, warning])
    widgets = ComponentResult(component="widgets", scenarios=[failing])
    assert (tiles.status, widgets.status) == ("warn", "fail")

    def report(components: list[ComponentResult], cross_checks: list[CheckResult]) -> RunReport:
        return RunReport(
            client="demo",
            env="prod",
            generated_at="t",
            token_expires_at=None,
            discovery={},
            components=components,
            cross_checks=cross_checks,
        )

    assert report([tiles, widgets], []).status == "fail"
    assert report([tiles], []).status == "warn"
    assert report([tiles], [CheckResult("cross", "fail", "x")]).status == "fail"
    assert report([ComponentResult("tiles", [passing])], []).status == "pass"
    assert report([], []).status == "pass"


def test_report_save_round_trips_and_format_labels_statuses(tmp_path) -> None:
    report = _report()
    path = report.save(tmp_path)
    assert json.loads(path.read_text(encoding="utf-8")) == report.to_dict()
    assert path.name.startswith("run_") and path.name.endswith(".json")
    assert report.save(tmp_path, "custom.json").name == "custom.json"
    assert report.to_dict()["components"][0]["status"] == "pass"
    assert "details" in report.to_dict()["components"][0]["scenarios"][0]

    text = report.format()
    assert "=== tiles [PASS] ===" in text
    assert "[PASS] tiles.all-filters (12 ms)" in text
    assert "  PASS filter_options: 3 attributes <ok>" in text
    assert "details: 1 rows (pass=1 warn=0 fail=0)" in text
    assert "=== cross-component checks ===" in text
    assert "RESULT: PASS" in text

    report.components[0].scenarios[0].checks.append(CheckResult("late", "fail", "x"))
    assert "=== tiles [FAIL] ===" in report.format()
    assert "RESULT: FAIL" in report.format()


def test_parse_components() -> None:
    assert parse_components("all") == [
        "tiles",
        "line-chart",
        "widgets",
        "bar-chart",
        "combo-chart",
        "heat-map",
        "split-stack",
        "grid",
    ]
    assert parse_components("line-chart") == ["line-chart"]
    assert parse_components("line-chart,tiles") == ["line-chart", "tiles"]
    assert parse_components("widgets") == ["widgets"]
    assert parse_components("bar-chart,heat-map") == ["bar-chart", "heat-map"]
    assert parse_components("grid") == ["grid"]


def test_default_scenarios_are_quick_sanity() -> None:
    args = build_parser().parse_args([])
    assert args.scenarios == "baseline,all-kpis,filtered"
    assert args.component == "all"
    try:
        parse_components("unknown")
    except ValueError as exc:
        assert "Unknown component" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_cli_help_is_generated_from_the_component_registry() -> None:
    help_text = build_parser().format_help()
    assert "split-stack" in help_text
    assert "prod/uat/devs" not in help_text
