# AGENTS.md

## Project

`cortexeye-api-validation` — dynamic API sanity and validation framework for CortexEye clients (starting with CNA).

## Layout

```
src/cortexeye_api/
  config.py           client profiles from clients/<client>/profile.json, token loading
  api_client.py       auth headers, JWT expiry check, transport retries, ApiResponse
  timelines.py        week/date + compare period derivation from application_configs
  filters.py          cross_filters and option request bodies from filter_configurations
  discovery.py        live config, KPI catalog, cross-filter option fetching
  results.py          check/scenario/report models + CLI formatting
  html_report.py      self-contained interactive HTML report
  validators/         contract checks (shape, echo, numeric) and invariants (compare periods, filter effects)
  components/         kpi_data.py base, support.py helpers,
                      tiles.py, line_chart.py, widgets.py, visualisations.py, grid.py
  runner.py           CLI runner (python -m cortexeye_api)
clients/
  cna/profile.json    CNA profile
  allsaints/profile.json  AllSaints profile
tests/                client-agnostic unit tests (synthetic data only)
auth/                 local token files (gitignored)
reports/              generated JSON + HTML reports (gitignored)
```

## Principles

- **Dynamic** — currency, timelines, compare periods, filter dimensions/attributes, KPI catalog, and filter options are discovered from live APIs at runtime. No captured client fixtures or hardcoded business data.
- **Component-first** — `tiles`, `line-chart`, `widgets`, and visualisations (`bar-chart`, `combo-chart`, `heat-map`, `split-stack`) now; grid, map later.
- **Auth stays manual** — user supplies a token via gitignored token file or `CORTEXEYE_TOKEN`; expired tokens fail fast.
- **Clean** — small focused modules, typed boundaries, synthetic unit tests only.
- **Profile-driven** — client hosts, application code, screen name, timeline type, TLS verification,
  KPI category exclusions, and chart hierarchy dimensions (`hierarchy_dimensions`) live in
  `clients/<client>/profile.json` (no code changes per client).

## Workflow

- Follow PLAN -> IMPLEMENT -> REVIEW for every change.
- Do not commit, push, or create worktrees unless explicitly asked.
- Do not add captured API fixtures; tests must use synthetic data.

## Verification

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m ruff check .
```
