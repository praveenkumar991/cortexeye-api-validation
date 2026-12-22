# CortexEye API Validation

Dynamic API sanity and validation framework for CortexEye clients.

## Goal

Validate what the CortexEye UI shows through the same backend APIs, without hardcoded dates, filters, KPIs, or client data.

- Discover config live: `application_configs`, `filter_configurations/canvas`, `kpi-list`, `cross-filter`.
- Build `kpi-data` payloads for components (`tiles`, `line-chart`) from live data.
- Validate responses, compare tiles totals against line-chart daily sums, and produce CLI + JSON + interactive HTML reports.
- Reuse the same framework for more components (grid, widget, map, etc.) and more clients.

## Principles

- **Dynamic** — currency, time periods, compare options, dimensions/filters, KPI catalog, and filter option values come from live APIs.
  - Compare periods come from `applicable_timelines[].comparable_timeline` and are resolved by their configured labels/values (`LY`/`LLY`/`1 year ago`/`2 years ago`/`Previous ...`/plan label/`plan_types`); `custom`/unknown entries are skipped.
  - Week/date ranges come from `years_start_date`, `last_refresh_data`, `start_of_week`, and `plan_types`.
  - Filter dimensions and attributes come from `filter_configurations/canvas`; display-only rows with `extra.type` (e.g. images) are excluded.
- **Component-first** — `tiles`, `line-chart`, `widgets`, `grid`, and visualisations (`bar-chart`, `combo-chart`, `heat-map`, `split-stack`) now; map next.
  - KPI selection is component-aware: `tiles`, `line-chart`, `widgets`, and charts exclude `Planned Metrics` (unused) and `Weather Metrics` (map only); `map` will include weather KPIs.
  - `all-kpis` therefore tests only the applicable dashboard KPIs in CNA/AllSaints, not weather/planned KPIs.
- **Widgets** — uses the tiles payload shape (`component: "tiles"`) with **1–4 KPIs per request**; baseline sends 4 KPIs, `all-kpis` splits the catalog into batches of up to 4, filtered uses 4 KPIs, and all-filters uses 4 KPIs + all filter attributes. For every widget request, a separate tiles `kpi-data` request is made with the **same KPIs, timeline, compare periods and selected filters**, and every KPI value (timeline + compare periods) is compared; mismatches fail with both values shown.
- **Visualisations** — `bar-chart`, `combo-chart` (`component: "bar-chart"`, 2 KPIs), `heat-map`, and `split-stack` (`component: "split-stack"`).
  - Chart payloads are built dynamically from client config: hierarchy levels from client cascaded filters (the filter dimension behind `product_hierarchy`/`store_hierarchy` comes from the profile's `hierarchy_dimensions`), split key randomly selected from `application_configs.splits` (one random split per run, reused across its scenarios), filters from client `filter_configurations/canvas`, currency/timeline/periods from `application_configs`. Split-stack only sends KPIs whose `kpi-list` metadata `splits` includes the selected split key (profile KPI exclusions still apply).
  - Each chart response is validated for chart shape/aggregation keys/KPIs/numerics and compared against a separate tiles `kpi-data` request with the **same KPIs, filters, aggregation levels, timeline and query params**. Value mismatches fail with row/period/chart/tiles details.
  - Filters are random: `filtered` picks a random enabled filter attribute (cascaded or custom) and random option; empty-slice responses retry up to 3 random selections and otherwise warn.
- **Grid (pivot)** — `grid` with max 4 row fields, max 3 column fields, KPIs only in values, all enabled hierarchy/custom/time fields usable as rows/columns/filters. Fields come from client filter config + shared time hierarchy fields (`Season`, `Quarter`, `Month`, `Fiscal Week`, `Fiscal Date`). Scenarios: `baseline`, `all-kpis`, `filtered`, `all-filters`, random grids (`grid-random`, always run), and `grid-sweep` field-role coverage matrix. Validates shape, grid metadata, aggregation keys, KPI numerics, calculation math (deviations, contributions), and compares every row/period/KPI against tiles with same filters/pivot/display metadata.
- **Auth stays manual** — provide a token via a gitignored token file or env; expired tokens fail fast with a clear message.
- **Clean** — small modules, typed boundaries, unit tests, no captured client fixtures required for tests.

## Layout

```
src/cortexeye_api/
  config.py           loads clients/<client>/profile.json, token loading
  api_client.py       auth headers, JWT expiry check, transport retries, ApiResponse
  timelines.py        week/date + compare period derivation from application_configs
  filters.py          cross_filters and option request bodies from filter_configurations
  discovery.py        live config, KPI catalog, cross-filter option fetching
  results.py          check/scenario/report models + CLI formatting
  html_report.py      self-contained interactive HTML report
  validators/         contract checks (shape, echo, numeric) and invariants (compare periods, filter effect)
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

Client profile fields (example):

```json
{
  "name": "cna",
  "hosts": {
    "prod": "https://cna.cortexeye.iaproducts.ai",
    "uat": "https://cna.uat.cortexeye.iaproducts.ai",
    "devs": "https://cna.devs.cortexeye.iaproducts.ai"
  },
  "application_code": "8",
  "timeline_type": "std",
  "screen_name": "Overview",
  "verify_tls": false,
  "kpi_category_exclusions": {
    "default": ["Weather Metrics", "Planned Metrics"],
    "map": ["Planned Metrics"]
  },
  "hierarchy_dimensions": {"product": "product", "store": "store"}
}
```

`hierarchy_dimensions` is optional and defaults to `product`/`store`; set it when a client names those filter dimensions differently. `hosts` keys are matched in lowercase against `--env`.

To add a client, create `clients/<client>/profile.json`; no code changes are needed. Set `CORTEXEYE_CLIENTS_DIR` to load profiles from another directory.

## Setup

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

## Usage

Save a fresh Firebase JWT to `auth/cna.token` (gitignored) or set `CORTEXEYE_TOKEN`.

```powershell
# Run all components with the three quick sanity scenarios and write reports
.\.venv\Scripts\python.exe -m cortexeye_api --client cna --env prod --token-file auth\cna.token

# Choose components / scenarios
.\.venv\Scripts\python.exe -m cortexeye_api --client cna --env prod --token-file auth\cna.token --component tiles,line-chart
.\.venv\Scripts\python.exe -m cortexeye_api --client cna --env prod --token-file auth\cna.token --scenarios baseline,filtered

# Optional all-filters payload check (single request with all filter attributes + KPIs)
.\.venv\Scripts\python.exe -m cortexeye_api --client cna --env prod --token-file auth\cna.token --scenarios all-filters
```

Reports are written to `reports/run_<timestamp>.json` and `reports/report.html` (override with `--html-report`; skip with `--no-save-report`).

Scenarios (`tiles`, `line-chart`, and `widgets`):

- `baseline` — 1 KPI (first from `kpi-list`), derived timeline + compare periods, no filters applied.
- `all-kpis` — all component-applicable KPIs from `kpi-list` (excludes planned and, except for `map`, weather); baseline KPI consistency is cross-checked.
- `filtered` — one randomly selected live cascaded filter option; checks the value changes/narrows vs baseline.
- `all-filters` — **single** `kpi-data` request containing all product cascaded, store cascaded, and custom non-cascaded filter attributes plus all applicable KPIs; verifies payload completeness and validates the response like `all-kpis`. For widgets, the KPI subset is the widget maximum of 4 KPIs.

### Validation rules

- Tiles: HTTP status, response shape, `total_count`, requested KPIs echoed, no unexpected KPIs, numeric finite values, compare periods aligned/numeric, `compare_timeline` consistency, `kpi_formula_description` metadata.
- Line-chart: all tiles checks plus per-row KPI consistency, week bounds/start weekday, contiguous daily coverage, and allowed metadata keys (`events` list).
- Missing plan-target values are allowed for plan periods; sparse `null` values in compare periods and daily rows are **warnings**. Non-finite/invalid values fail.
- Filtered slices are validated leniently: missing compare periods and sparse slices warn; HTTP errors, bad shapes, missing required KPIs and non-finite values fail.
- Cross-component: tiles totals vs line-chart summed rows for the baseline KPI (timeline + compare periods). A KPI that is `null` on both sides counts as a match; `null` on one side fails.

## Known limitations

- Only the season-to-date (`std`) timeline is computed automatically; other `applicable_timelines` values need additional range calculations.
- Compare-period rules are inferred from configured labels/values (`LY`, `LLY`, `1 year ago`, `Previous ...`, plan labels); unknown options are skipped and listed in the report under `discovery.skipped_compare_periods`. Any label starting with `previous`/`prior`/`prev` (or short label like `PW`) is treated as "the equally long window immediately before the current one".
- Year shifts (`LY`, `LLY`) align by fiscal week index plus the day offset inside that week, so the weekday only stays aligned when fiscal years start on the same weekday. In a 53-week fiscal year, week 53 of a 52-week target year runs into the following fiscal year.
- Default runs are `baseline,all-kpis,filtered`; `all-filters` is available via `--scenarios all-filters` as a single-request payload completeness + response check.
- Line-chart `date_id` validation assumes daily granularity (`mode: ["date_id"]`).

## Checks

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m ruff check .
```
