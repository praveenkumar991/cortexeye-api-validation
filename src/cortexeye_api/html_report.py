"""Simple self-contained interactive HTML report."""

from __future__ import annotations

import html
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .results import (
    STATUS_LABELS,
    CheckResult,
    ComponentResult,
    RunReport,
    ScenarioResult,
    worst_status,
)


def _e(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def _status_counts(statuses: Iterable[str]) -> dict[str, int]:
    counts: dict[str, int] = dict.fromkeys(("pass", "warn", "fail"), 0)
    for status in statuses:
        counts[status] = counts.get(status, 0) + 1
    return counts


def _badge(status: str) -> str:
    return f'<span class="badge {_e(status)}">{_e(STATUS_LABELS.get(status, status))}</span>'


def _check_rows(checks: list[CheckResult]) -> str:
    rows = []
    for check in checks:
        rows.append(
            f'<tr class="check-row" data-status="{_e(check.status)}">'
            f'<td>{_badge(check.status)}</td>'
            f'<td class="mono">{_e(check.name)}</td>'
            f'<td>{_e(check.detail)}</td></tr>'
        )
    return "".join(rows) if rows else '<tr><td colspan="3">No checks</td></tr>'


def _checks_table(checks: list[CheckResult]) -> str:
    return (
        '<table class="checks"><thead><tr><th style="width:80px">Status</th>'
        '<th style="width:260px">Check</th><th>Detail</th></tr></thead>'
        f'<tbody>{_check_rows(checks)}</tbody></table>'
    )


def _detail_cell(value: Any) -> str:
    is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
    css_class = ' class="num"' if is_number else ""
    rendered = json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value
    return f"<td{css_class}>{_e('' if rendered is None else rendered)}</td>"


def _details_table(details: list[dict[str, Any]], search_id: str) -> str:
    """Render detail rows with columns taken from the keys the rows actually carry."""
    columns: list[str] = []
    for row in details:
        columns.extend(key for key in row if key != "status" and key not in columns)
    header = "".join(f"<th>{_e(column)}</th>" for column in columns)
    rows = []
    for row in details:
        row_status = row.get("status", "pass")
        cells = "".join(_detail_cell(row.get(column)) for column in columns)
        rows.append(
            f'<tr class="detail-row" data-status="{_e(row_status)}">'
            f'<td>{_badge(row_status)}</td>{cells}</tr>'
        )
    return (
        '<div class="details-block">'
        '<div class="details-toolbar">'
        f'<input type="search" class="search-input" data-target="{_e(search_id)}" '
        'placeholder="Search rows...">'
        f'<span class="muted">{len(details)} rows</span></div>'
        f'<div class="table-wrap" id="{_e(search_id)}">'
        f'<table class="details-table"><thead><tr><th>Status</th>{header}</tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table></div></div>'
    )


def _scenario_card(component: str, scenario: ScenarioResult) -> str:
    request_json = _e(json.dumps(scenario.request or {}, indent=2, ensure_ascii=False))
    response_json = _e(json.dumps(scenario.response or {}, indent=2, ensure_ascii=False))
    details_html = ""
    if scenario.details:
        search_id = f"search-{component}-{scenario.name}".replace(" ", "-")
        details_html = _details_table(scenario.details, search_id)
    return (
        f'<details class="scenario" open data-status="{_e(scenario.status)}">'
        '<summary>'
        f'{_badge(scenario.status)} '
        f'<span class="scenario-name">{_e(component)}.{_e(scenario.name)}</span>'
        f'<span class="muted">{scenario.duration_ms:.0f} ms</span>'
        '</summary>'
        '<div class="scenario-body">'
        f'{_checks_table(scenario.checks)}'
        f'{details_html}'
        '<div class="io-grid">'
        f'<details><summary>Request summary</summary><pre>{request_json}</pre></details>'
        f'<details><summary>Response summary</summary><pre>{response_json}</pre></details>'
        '</div></div></details>'
    )


def _discovery_cards(discovery: dict[str, Any]) -> str:
    cards = []
    for key, value in discovery.items():
        rendered = json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value
        cards.append(
            f'<div class="kv"><div class="k">{_e(key)}</div>'
            f'<div class="v">{_e(rendered)}</div></div>'
        )
    return "".join(cards)


def _component_section(component: ComponentResult, active: bool) -> str:
    cards = "".join(_scenario_card(component.component, scenario) for scenario in component.scenarios)
    return (
        f'<section class="component-section{" active" if active else ""}" '
        f'data-component="{_e(component.component)}">'
        f'<h2>{_e(component.component)} {_badge(component.status)}</h2>{cards}</section>'
    )


def render_html(report: RunReport) -> str:
    """Render a self-contained interactive HTML page for a completed run."""
    scenarios = [scenario for component in report.components for scenario in component.scenarios]
    checks = [check for scenario in scenarios for check in scenario.checks]
    all_checks = [*checks, *report.cross_checks]
    counts = _status_counts(check.status for check in all_checks)
    scenario_counts = _status_counts(scenario.status for scenario in scenarios)
    status = report.status
    token_expires_at = report.token_expires_at or ""
    discovery_cards_html = _discovery_cards(report.discovery or {})
    component_names = [component.component for component in report.components]
    tabs = "".join(
        f'<button class="tab{" active" if index == 0 else ""}" data-component="{_e(name)}">'
        f'{_e(name)}</button>'
        for index, name in enumerate(component_names)
    )
    sections = "".join(
        _component_section(component, index == 0) for index, component in enumerate(report.components)
    )
    cross_html = ""
    if report.cross_checks:
        cross_html = (
            '<section class="panel"><h2>Cross-component checks '
            f'{_badge(worst_status(check.status for check in report.cross_checks))}</h2>'
            f'{_checks_table(report.cross_checks)}</section>'
        )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>CortexEye API Validation Report</title>
<style>
:root {{ --bg:#f5f7fb; --card:#ffffff; --border:#dfe3ec; --text:#1f2430; --muted:#6b7280;
  --pass:#137333; --pass-bg:#e6f4ea; --warn:#8a5a00; --warn-bg:#fff4d6;
  --fail:#b3261e; --fail-bg:#fde8e7; --accent:#2457d6; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; font-family:Segoe UI, Roboto, Arial, sans-serif; background:var(--bg);
  color:var(--text); font-size:13px; }}
header {{ background:#111827; color:#fff; padding:18px 24px; }}
header h1 {{ margin:0 0 4px; font-size:18px; }}
header .sub {{ color:#cbd5e1; font-size:12px; }}
main {{ padding:18px 24px 40px; max-width:1500px; margin:0 auto; }}
.cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:10px;
  margin-bottom:14px; }}
.card {{ background:var(--card); border:1px solid var(--border); border-radius:8px; padding:10px 12px; }}
.card .label {{ color:var(--muted); font-size:11px; text-transform:uppercase; letter-spacing:.03em; }}
.card .value {{ font-size:20px; font-weight:600; margin-top:2px; }}
.badge {{ display:inline-block; padding:2px 7px; border-radius:999px; font-size:10.5px;
  font-weight:700; letter-spacing:.03em; }}
.badge.pass {{ color:var(--pass); background:var(--pass-bg); }}
.badge.warn {{ color:var(--warn); background:var(--warn-bg); }}
.badge.fail {{ color:var(--fail); background:var(--fail-bg); }}
.panel {{ background:var(--card); border:1px solid var(--border); border-radius:8px;
  padding:12px 14px; margin-bottom:14px; }}
.panel h2 {{ margin:0 0 8px; font-size:14px; }}
.kv-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(210px,1fr)); gap:8px; }}
.kv {{ background:#fafbff; border:1px solid var(--border); border-radius:6px; padding:7px 9px; }}
.kv .k {{ color:var(--muted); font-size:10.5px; text-transform:uppercase; }}
.kv .v {{ margin-top:2px; font-family:Consolas, monospace; font-size:11.5px; word-break:break-word; }}
.tabs {{ display:flex; gap:6px; margin:12px 0; flex-wrap:wrap; }}
.tab {{ border:1px solid var(--border); background:var(--card); padding:7px 14px;
  border-radius:6px; cursor:pointer; font-weight:600; color:var(--text); }}
.tab.active {{ background:var(--accent); border-color:var(--accent); color:#fff; }}
.component-section {{ display:none; }}
.component-section.active {{ display:block; }}
.component-section h2 {{ display:flex; gap:8px; align-items:center; font-size:15px; margin:6px 0 10px; }}
details.scenario {{ background:var(--card); border:1px solid var(--border); border-radius:8px;
  margin-bottom:10px; }}
details.scenario > summary {{ padding:10px 12px; cursor:pointer; display:flex; gap:10px;
  align-items:center; list-style:none; user-select:none; }}
details.scenario > summary::-webkit-details-marker {{ display:none; }}
details.scenario > summary::before {{ content:"▸"; color:var(--muted); }}
details.scenario[open] > summary::before {{ content:"▾"; }}
.scenario-name {{ font-weight:600; }}
.muted {{ color:var(--muted); font-size:11.5px; }}
.scenario-body {{ padding:0 12px 12px; }}
table {{ width:100%; border-collapse:collapse; }}
th, td {{ text-align:left; padding:5px 7px; border-bottom:1px solid var(--border); vertical-align:top; }}
th {{ font-size:10.5px; text-transform:uppercase; letter-spacing:.03em; color:var(--muted);
  background:#f8f9fc; }}
.mono {{ font-family:Consolas, monospace; font-size:11.5px; }}
.num {{ text-align:right; font-variant-numeric:tabular-nums; }}
.io-grid {{ display:grid; grid-template-columns:1fr 1fr; gap:8px; margin-top:8px; }}
.io-grid details {{ border:1px solid var(--border); border-radius:6px; padding:6px 8px;
  background:#fbfcff; }}
pre {{ margin:6px 0 0; font-size:11px; overflow:auto; max-height:240px;
  font-family:Consolas, monospace; }}
.details-block {{ margin-top:10px; border-top:1px solid var(--border); padding-top:8px; }}
.details-toolbar {{ display:flex; gap:8px; align-items:center; margin-bottom:6px; }}
.search-input, select {{ border:1px solid var(--border); border-radius:5px; padding:5px 8px;
  font-size:12px; background:#fff; }}
.table-wrap {{ max-height:420px; overflow:auto; border:1px solid var(--border); border-radius:6px; }}
@media (max-width:800px) {{ .io-grid {{ grid-template-columns:1fr; }} }}
</style>
</head>
<body>
<header>
  <h1>CortexEye API Validation {_badge(status)}</h1>
  <div class="sub">client={_e(report.client)} · env={_e(report.env)} · generated={_e(report.generated_at)}
    · token_expires={_e(token_expires_at)}</div>
</header>
<main>
  <div class="cards">
    <div class="card"><div class="label">Overall</div>
      <div class="value">{_e(STATUS_LABELS.get(status, status))}</div></div>
    <div class="card"><div class="label">Components</div><div class="value">{len(component_names)}</div></div>
    <div class="card"><div class="label">Scenarios</div>
      <div class="value">{scenario_counts["pass"]} / {scenario_counts["warn"]} / {scenario_counts["fail"]}</div>
      <div class="muted">pass / warn / fail</div></div>
    <div class="card"><div class="label">Checks</div>
      <div class="value">{counts["pass"]} / {counts["warn"]} / {counts["fail"]}</div>
      <div class="muted">pass / warn / fail</div></div>
    <div class="card"><div class="label">Token expiry</div>
      <div class="value" style="font-size:12px">{_e(token_expires_at or "n/a")}</div></div>
  </div>

  <section class="panel">
    <h2>Discovery</h2>
    <div class="kv-grid">{discovery_cards_html}</div>
  </section>

  {cross_html}

  <div class="tabs">{tabs}</div>
  <div class="toolbar panel" style="display:flex; gap:10px; align-items:center; flex-wrap:wrap">
    <label for="statusFilter"><b>Status filter</b></label>
    <select id="statusFilter">
      <option value="all">All statuses</option>
      <option value="fail">Failures only</option>
      <option value="warn">Warnings only</option>
      <option value="pass">Passed only</option>
    </select>
    <button class="tab" id="expandAll" type="button">Expand all</button>
    <button class="tab" id="collapseAll" type="button">Collapse all</button>
  </div>

  {sections}
</main>
<script>
(function () {{
  var tabs = document.querySelectorAll('.tab[data-component]');
  var sections = document.querySelectorAll('.component-section');
  tabs.forEach(function (tab) {{
    tab.addEventListener('click', function () {{
      tabs.forEach(function (t) {{ t.classList.remove('active'); }});
      sections.forEach(function (s) {{ s.classList.remove('active'); }});
      tab.classList.add('active');
      sections.forEach(function (s) {{
        if (s.dataset.component === tab.dataset.component) {{ s.classList.add('active'); }}
      }});
    }});
  }});
  var statusFilter = document.getElementById('statusFilter');
  function applyStatusFilter() {{
    var value = statusFilter.value;
    document.querySelectorAll('.check-row, .detail-row').forEach(function (row) {{
      row.style.display = (value === 'all' || row.dataset.status === value) ? '' : 'none';
    }});
  }}
  if (statusFilter) statusFilter.addEventListener('change', applyStatusFilter);
  document.querySelectorAll('.search-input').forEach(function (input) {{
    input.addEventListener('input', function () {{
      var term = input.value.trim().toLowerCase();
      var container = document.getElementById(input.dataset.target);
      if (!container) return;
      container.querySelectorAll('tbody tr').forEach(function (row) {{
        row.style.display = (!term || row.textContent.toLowerCase().indexOf(term) !== -1) ? '' : 'none';
      }});
    }});
  }});
  var expandAll = document.getElementById('expandAll');
  var collapseAll = document.getElementById('collapseAll');
  if (expandAll) expandAll.addEventListener('click', function () {{
    document.querySelectorAll('details').forEach(function (d) {{ d.open = true; }});
  }});
  if (collapseAll) collapseAll.addEventListener('click', function () {{
    document.querySelectorAll('details.scenario').forEach(function (d) {{ d.open = false; }});
  }});
}})();
</script>
</body>
</html>
"""


def write_html_report(report: RunReport, path: Path) -> str:
    """Write the HTML report to ``path`` and return its string path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    content = render_html(report)
    path.write_text(content, encoding="utf-8")
    return str(path)
