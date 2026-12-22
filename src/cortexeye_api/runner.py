"""CLI runner for CortexEye API validation."""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .api_client import AuthError, CortexEyeClient, TransportError
from .components import (
    BarChartComponent,
    ComboChartComponent,
    GridComponent,
    HeatMapComponent,
    KpiDataComponent,
    LineChartComponent,
    SplitStackComponent,
    TilesComponent,
    WidgetsComponent,
)
from .config import load_token, resolve_client
from .discovery import Discovery, DiscoveryError
from .html_report import write_html_report
from .results import CheckResult, ComponentResult, RunReport, ScenarioResult
from .timelines import DEFAULT_TIMELINE, skipped_comparable_entries
from .validators import CONSISTENCY_REL_TOL, check_value_consistency

COMPONENTS: dict[str, type[KpiDataComponent]] = {
    "tiles": TilesComponent,
    "line-chart": LineChartComponent,
    "widgets": WidgetsComponent,
    "bar-chart": BarChartComponent,
    "combo-chart": ComboChartComponent,
    "heat-map": HeatMapComponent,
    "split-stack": SplitStackComponent,
    "grid": GridComponent,
}
ALL_SCENARIOS = tuple(
    dict.fromkeys(
        scenario
        for component in COMPONENTS.values()
        for scenario in component.SCENARIOS
    )
)
DEFAULT_SCENARIOS = ("baseline", "all-kpis", "filtered")


def parse_scenarios(raw: str) -> list[str]:
    names = [part.strip() for part in raw.split(",") if part.strip()]
    if not names:
        raise ValueError("No scenarios specified")
    unknown = [name for name in names if name not in ALL_SCENARIOS]
    if unknown:
        raise ValueError(
            f"Unknown scenario(s): {', '.join(unknown)}. Known: {', '.join(ALL_SCENARIOS)}"
        )
    return names


def parse_components(raw: str) -> list[str]:
    names = [part.strip() for part in raw.split(",") if part.strip()]
    if not names:
        raise ValueError("No components specified")
    if names == ["all"]:
        return list(COMPONENTS)
    expanded: list[str] = []
    for name in names:
        if name == "all":
            for key in COMPONENTS:
                if key not in expanded:
                    expanded.append(key)
            continue
        if name not in COMPONENTS:
            raise ValueError(
                f"Unknown component(s): {name}. Known: {', '.join(COMPONENTS)}, all"
            )
        if name not in expanded:
            expanded.append(name)
    return expanded


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cortexeye-api",
        description="Dynamic sanity and validation for CortexEye APIs",
    )
    parser.add_argument("--client", default="cna", help="Client profile name (default: cna)")
    parser.add_argument(
        "--env",
        default="prod",
        help="Environment key from the client profile hosts mapping (default: prod)",
    )
    parser.add_argument(
        "--token-file", default=None, help="Path to token file (default: auth/<client>.token)"
    )
    parser.add_argument(
        "--component",
        default="all",
        help=(
            f"Component(s): {', '.join([*COMPONENTS, 'all'])}, "
            "or comma-separated (default: all)"
        ),
    )
    parser.add_argument(
        "--timeline",
        default=None,
        help="Timeline type value from application_configs applicable_timelines (default: client profile)",
    )
    parser.add_argument(
        "--scenarios",
        default=",".join(DEFAULT_SCENARIOS),
        help=(
            "Comma-separated scenarios: "
            f"{','.join(ALL_SCENARIOS)} (default quick sanity: {','.join(DEFAULT_SCENARIOS)})"
        ),
    )
    parser.add_argument("--report-dir", default="reports", help="Directory for JSON reports")
    parser.add_argument(
        "--html-report",
        default="reports/report.html",
        help="Path for the interactive HTML report (default: reports/report.html)",
    )
    parser.add_argument("--no-save-report", action="store_true", help="Do not write report files")
    return parser


def _compare_baseline_values(
    label: str,
    left: KpiDataComponent,
    right: KpiDataComponent,
) -> list[CheckResult]:
    kpi = left.baseline_kpi
    left_values = left.baseline_values
    right_values = right.baseline_values
    if not kpi or not isinstance(left_values, dict) or not isinstance(right_values, dict):
        return []
    comparisons: list[tuple[str, object, object]] = [
        ("timeline", left_values.get("timeline"), right_values.get("timeline"))
    ]
    for period, left_value in (left_values.get("compare_timelines") or {}).items():
        right_compare = (right_values.get("compare_timelines") or {}).get(period)
        comparisons.append((f"compare_timelines.{period}", left_value, right_compare))
    checks: list[CheckResult] = []
    for field, left_value, right_value in comparisons:
        checks.append(
            check_value_consistency(
                f"{label}[{field}]",
                left_value,
                right_value,
                kpi=kpi,
                rel_tol=CONSISTENCY_REL_TOL,
            )
        )
    return checks


def build_discovery_summary(discovery: Discovery) -> dict[str, Any]:
    """Snapshot of the live config the run was built from."""
    app_config = discovery.application_config()
    kpi_catalog = discovery.kpis()
    filter_catalog = discovery.filters()
    timeline, compares = discovery.timeline()
    dimensions = filter_catalog.dimensions()
    return {
        "currency_code": app_config.currency_code,
        "current_week": app_config.last_refresh.current_week,
        "last_refresh_date": app_config.last_refresh.last_refresh_date.isoformat(),
        "kpi_count": len(kpi_catalog.keys_for_component("tiles")),
        "kpi_total_count": len(kpi_catalog.all_keys),
        "kpi_categories": len(kpi_catalog.categories),
        "filter_rows": len(filter_catalog.rows),
        "dimensions": dimensions,
        "cascaded_filters": {
            dimension: len(filter_catalog.cascaded_attributes(dimension))
            for dimension in dimensions
        },
        "non_cascaded": len(filter_catalog.non_cascaded_attributes()),
        "timeline_type": discovery.timeline_value,
        "timeline": timeline,
        "compare_periods": [item["period_type"] for item in compares],
        "skipped_compare_periods": skipped_comparable_entries(
            app_config.global_config,
            discovery.timeline_value or DEFAULT_TIMELINE,
        ),
    }


def build_cross_checks(components: list[KpiDataComponent]) -> list[CheckResult]:
    by_name = {item.name: item for item in components}
    tiles = by_name.get("tiles")
    line_chart = by_name.get("line-chart")
    widgets = by_name.get("widgets")
    checks: list[CheckResult] = []
    if tiles is not None and line_chart is not None:
        checks.extend(_compare_baseline_values("tiles_vs_line_chart", tiles, line_chart))
    if tiles is not None and widgets is not None:
        checks.extend(_compare_baseline_values("widgets_vs_tiles", tiles, widgets))
    return checks


def run_components(
    client: CortexEyeClient,
    discovery: Discovery,
    component_names: list[str],
    scenarios: list[str],
) -> tuple[list[KpiDataComponent], list[ComponentResult]]:
    """Run every scenario for every component; return the instances and their results."""
    instances: list[KpiDataComponent] = []
    results: list[ComponentResult] = []
    for component_name in component_names:
        component = COMPONENTS[component_name](client, discovery)
        scenario_results: list[ScenarioResult] = []
        supported = set(component.SCENARIOS)
        scenario_names = [name for name in scenarios if name in supported]
        for always in getattr(component, "ALWAYS_SCENARIOS", ()):
            if always not in scenario_names:
                scenario_names.append(always)
        for scenario_name in scenario_names:
            print(f"[run] {component_name}.{scenario_name} ...", flush=True)
            result = component.run_scenario(scenario_name)
            print(
                f"[done] {component_name}.{scenario_name}: "
                f"{result.status.upper()} ({result.duration_ms:.0f} ms)",
                flush=True,
            )
            scenario_results.append(result)
        instances.append(component)
        results.append(ComponentResult(component=component_name, scenarios=scenario_results))
    return instances, results


def save_reports(report: RunReport, report_dir: str, html_path: str) -> bool:
    try:
        json_path = report.save(Path(report_dir))
        html_report_path = write_html_report(report, Path(html_path))
    except OSError as exc:
        print(f"ERROR: could not write report files: {exc}", file=sys.stderr)
        return False
    print(f"\njson report saved: {json_path}")
    print(f"html report saved: {html_report_path}")
    return True


def run(args: argparse.Namespace) -> int:
    try:
        component_names = parse_components(args.component)
        scenarios = parse_scenarios(args.scenarios)
        client_profile = resolve_client(args.client, args.env)
        token = load_token(client_profile.name, args.token_file)
    except (ValueError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    try:
        with CortexEyeClient(client_profile, token) as client:
            discovery = Discovery(client, timeline_value=args.timeline)
            discovery_summary = build_discovery_summary(discovery)
            component_instances, component_results = run_components(
                client, discovery, component_names, scenarios
            )
            report = RunReport(
                client=client_profile.name,
                env=client_profile.env,
                generated_at=datetime.now(tz=UTC).isoformat(timespec="seconds"),
                token_expires_at=client.token_expiry.isoformat() if client.token_expiry else None,
                discovery=discovery_summary,
                components=component_results,
                cross_checks=build_cross_checks(component_instances),
            )
    except (AuthError, TransportError, DiscoveryError, ValueError, KeyError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    print(report.format())
    if not args.no_save_report and not save_reports(report, args.report_dir, args.html_report):
        return 2
    return 0 if report.status != "fail" else 1


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
