---
name: tableau-development-v2
description: Reads a Tableau data source (.tds or .tdsx, for example one built by the tableau-datasource-builder skills) and does two things. Task 1 lists every KPI in it (calculated KPI fields, or plain measures when there are none) in an interactive web page plus a Markdown checklist, together with the dimensions to compare them across, the date fields for trends, and the best-fit chart type for each, so the user can choose. Task 2 builds a Tableau workbook (.twbx) with one worksheet per chosen KPI card, comparison chart and trend chart, and optionally a dashboard that lays them out. v2 also reads the semantic layer from tableau-hyper-extract-builder-v2 (semantic_plan.json beside each per-fact data source) for KPI ids, definitions, direction and snapshot dates, and is the next step when that skill was asked for a dashboard. Use this whenever the user wants to see, list or pick the KPIs in a Tableau data source, wants worksheets, charts, a workbook or a .twbx made from a .tds/.tdsx or from its KPI calculated fields, mentions "Tableau development", a KPI catalog, comparative or trend analysis of KPIs, or asks what to build in Tableau next after a data source is ready, even if they never say "catalog" or "workbook". Not for building the data source itself; that is the datasource-builder skills.
---

# Tableau development v2

Turn a finished Tableau data source into a workbook the user chose the contents of.

- **Task 1 - Catalog.** Show every KPI on screen with the analyses available for it (comparison across
  dimensions, trend over time) and the chart type that fits best. The user picks.
- **Task 2 - Workbook.** Build a `.twbx` with a worksheet for each KPI and analysis picked.

This skill only *reads* the data source. It never edits it, and it does not touch any other skill.
**It never publishes anything.** It hands back a `.twbx`.

## Coming from tableau-hyper-extract-builder-v2

That skill builds one data source per fact table: one star each. Each lands in its own folder,
`<datasources>/<fact>/`. Next to each `.tdsx` it leaves:
- `calcs.json`
- `kpis.json`
- `semantic_plan.json`

This skill picks those up by itself. From `semantic_plan.json`, the catalog gets:
- KPI ids, definitions, **direction** (higher or lower is better) and **group**;
- which date fields are **snapshot dates**. The date note then states it as fact, not a guess.

Build **one workbook per star**. A workbook here holds one data source.

**Cross-fact KPIs aren't in any star.** For example: turnover = usage from transactions ÷ value from
balances. They are listed in that skill's data-source log and in the semantic model. Tell the user
they need a blend or a workbook on two data sources. That second kind of workbook isn't built here.

**Dashboards the BRD defines (preferred when the plan has them).** Run:

```
python scripts/build_workbook.py --datasource <datasources>/kpi_mart/<name>_kpi_mart.tdsx --brd-dashboards
```

It builds one Tableau dashboard per BRD dashboard from the plan's `dashboards`, on the KPI summary data
source, which holds every KPI including cross-fact ratios. Each dashboard has:
- the title and the BRD's purpose;
- the BRD's filters;
- a KPI tile per BRD KPI;
- the BRD's visuals: bars by dimension, % share of total, top N, monthly trend, and monthly bars
  coloured by a dimension.

**Build nothing the BRD doesn't list.** KPIs that aren't in the semantic model yet, and visuals that
can't be built (status matrix, calendar, heat map), are listed on the dashboard as "Not shown yet" and
in the build report. Tell the user which they are.

When the user asked for a dashboard and the plan has no BRD dashboards, follow these steps:
1. Run Task 1 for each star.
2. Let the user choose.
3. Build each workbook with `--dashboard`.

Use `python` on Windows, `python3` elsewhere; scripts live in this skill's `scripts/` folder (use absolute paths).
Needs Python 3.9+ and `lxml`. The optional Tableau check needs Tableau Desktop on Windows.

## Before you start

1. **Find the data source.** The input is a `.tds` or `.tdsx`, usually the output of `tableau-datasource-builder`,
   `-v2` or `tableau-hyper-extract-builder`. If the user only has ERDs, CSVs or a KPI dictionary, build the data
   source with those skills first; this skill has nothing to read without it.
2. **Know what makes a good KPI source.** KPIs are the *calculated fields* inside the data source (v2 writes them
   from a KPI dictionary or BRD). If there are none, the catalog falls back to the plain numeric measures and says
   so. That is a usable start, but tell the user the real KPI definitions come from the v2 skill.
3. A data source that lists no fields (a bare connection) cannot be read; the script says so. Rebuild it with the
   data-source skill.
4. **Data sources saved by Tableau Desktop** (for example Tableau's own Sample - Superstore) are read too: fields
   they keep only in `<metadata-records>` are added, and their `_.fcp.*` feature-flag pairs are flattened to the
   legacy layout when embedded. One limit: a loose `.tds` that points at an Excel or other data file by path does
   not get that file packaged into the workbook (extracts and CSV folders are); the script prints a note. Keep the
   file where Tableau can find it, or use a `.tdsx` that contains it.

## Task 1: build the catalog

```
python scripts/build_catalog.py --datasource <file.tdsx> [--out-dir <dir>] [--open]
```

Writes three files next to the data source (or into `--out-dir`):

| File | Purpose |
|---|---|
| `<name>_KPI_Catalog.html` | **Recommended way to choose.** Tick KPIs, dimensions, date fields; pick chart types; download the selection |
| `<name>_KPI_Catalog.md` | Same content as a checklist, for people who prefer text or a diff-able file |
| `<name>_kpi_catalog.json` | What the builder reads; also holds the data source fingerprint |

**Suggest the web page** and say why: choosing needs checkboxes and a live worksheet count, which Markdown can't
give. Offer the Markdown file as the plain-text alternative. Open the page for the user (`--open`, or show the
path). Then, in chat, give a short summary: how many KPIs, the dimensions and date fields found, and every
`note:` the script printed (for example the base-measure fallback, or documented KPIs that are not in the data
source). Do not paste the whole catalog into chat.

Data sources with a `calcs.json`, `kpis.json` or `documented_kpis.json` next to them get their KPI ids and
definitions from those files automatically (see `references/kpi-detection.md`).

## Getting the user's selection

Three equivalent routes; use whichever the user takes:

1. **Downloaded JSON** from the web page (`kpi_selection.json`). It lands in the browser's download folder, which
   inside the Claude desktop app is the project folder, otherwise usually Downloads; look in both when they say
   they saved it. Pass it with `--selection`. Or they use **Copy selection** and paste the JSON into chat; save
   that text to a file yourself and pass it.
2. **Ticked Markdown**: they change `[ ]` to `[x]` in the `.md` catalog. Pass the `.md` with `--selection`.
3. **Chat**: "KPIs INV001 and INV006, compare by category and warehouse, monthly trend". Map that to
   `--kpis`, `--dimensions`, `--trend field:grain`. Field names match loosely (`category_name`, `Category Name`).

If the choice would create a very large workbook (over about 60 worksheets), say so and offer to trim it. If the
user gave KPIs but no dimensions or dates, the recommended ones are a sensible default; tell them which you used.

## Task 2: build the workbook

```
python scripts/build_workbook.py --datasource <file.tdsx> --selection kpi_selection.json
python scripts/build_workbook.py --datasource <file.tdsx> --kpis INV001,INV006 --dimensions category_name --trend as_of_date:month
```

Options worth knowing: `--no-card`, `--no-comparison`, `--no-trend`, `-o <path>.twbx`, `--keep-twb`.

**Dashboard.** Add `--dashboard "<title>" [--dashboard-subtitle "<date basis or note>"]`. The
workbook then also gets a dashboard sheet that opens first:
- the title and subtitle;
- rows of KPI cards, four to a row. Narrower cards show `######`, because a large total such as
  428,488,422.83 no longer fits;
- up to eight charts, two to a row: one trend and one comparison per KPI, in KPI order.

The layout copies a structure that was opened and checked in Tableau Desktop 2026.2: a fixed width
of 1400 px, a vertical flow of horizontal rows, and pinned row heights. All worksheets stay
available as tabs.

**Snapshot data.** When the semantic plan marks a date as a snapshot date, the cards and comparison
sheets read only the latest snapshot. They filter on a workbook calculated field, *Latest snapshot* =
`[date] = {FIXED : MAX([date])}`, and their titles say "(latest snapshot)". Without this, a card adds
every snapshot together: on the demo, on-hand quantity read 24.9M (four month-ends) instead of 5.9M.
Trend sheets keep one point per period.

**Dashboard filters (from the BRD).** The semantic plan's `filters` become dashboard-wide quick filters
in a row under the title, labelled with the BRD's names. Override them with `--filters
field1,field2` or turn them off with `--filters none`.
- **Categorical filters:** the same filter, with the same filter-group, on every sheet.
- **Date filters:** one data-source-wide filter, multi-select.
  - **Snapshot date:** it is a context filter, so the cards show the latest snapshot *within the
    selected dates*. On the demo, selecting Aug–Sep shows 511.4M inventory value, the BRD's September
    figure.
  - **Other dates:** a list of months.

**Number formats.** KPIs are shown in K / Mn / Bn / Tn, using the size measured in
`kpi_values.json`, written by tableau-hyper-extract-builder-v2. For flow KPIs, the unit is chosen from
the largest monthly value, so chart axes read well. Rates are shown as percentages, days as whole
numbers. A percent or currency format already on the field is kept. Without `kpi_values.json`,
numbers keep Tableau's default format.

Use the subtitle to say how stock is read, e.g. "Cards and bars show the latest month-end snapshot;
trends show each month-end".

What each selected KPI gets: a **KPI card** (the number), one **comparison** sheet per chosen dimension (sorted bars,
optional Top N), and one **trend** sheet per chosen date field at the chosen grain. Sheets are named
`<KPI id> <KPI name> ...`, so they sort by KPI in Tableau's tab bar.

The output is `<name>_Workbook.twbx` plus `<name>_Workbook_build_report.md` (worksheet list, notes, how to open).
The data source, KPI calculated fields, and any packaged extract or CSVs are embedded in the `.twbx`, so the
workbook opens on its own. The build validates the XML against Tableau's official schema and its own
cross-reference checks, and refuses to write a workbook that fails.

## Verify in Tableau (optional, needs the user's OK)

Validation is syntactic. Tableau's own loader is stricter, and the only real proof is opening the file:

```
python scripts/verify_in_tableau.py <workbook>.twbx
```

It launches the newest installed Tableau Desktop for a few seconds (a window appears), reads Tableau's log for the
verdict, and closes only the instance it started. It refuses to run if Tableau is already open. Ask before running
it, because it opens a window on the user's screen. If you did not run it, say the workbook was validated but not
opened in Tableau; do not imply it was. Never claim a check you did not run.

## What to tell the user afterwards

- Where the `.twbx` and the report are, and how many worksheets were built.
- If the data source is a live database: Tableau asks for the password on open (none is stored), and the sheets
  fill in after sign-in.
- Anything the script noted: Top N skipped, KPIs with cautions (below), fallbacks.
- Whether it was opened in Tableau (previous section) or only validated.

## Judgment calls to make and flag

These come from how KPIs behave in a joined data source; the details and reasoning are in
`references/kpi-detection.md` and `references/chart-selection.md`.

- **FIXED level-of-detail KPIs** are shown as an average across the rows in each mark, which is exact only at the
  level the KPI was defined at. The catalog flags these; repeat the caution when the user picks one.
- **Snapshot dates** (`as_of_date`, `snapshot_date`): totals add up across snapshots inside a period, so a monthly
  sum of a stock measure can be inflated. The catalog warns; suggest Day grain or a latest-snapshot filter when
  the KPI is a stock quantity.
- **Identifier dimensions** (`warehouse_id`) appear when they are the only handle for an entity; they default to
  Top 10. That is a guess, since the number of members is unknown; the user can clear it.
- **Base-measure fallback**: without KPI calculated fields, "KPIs" are just summed or averaged measures. Say so.
- A chart-type default that looks wrong for a specific KPI is worth overriding (`comparison_chart` /
  `trend_chart` in the selection, or the per-KPI drop-downs on the page) rather than accepting silently.

## When something goes wrong

| Symptom | Cause and fix |
|---|---|
| "lists no fields" | The `.tds` is a bare connection. Rebuild it with the data-source skill |
| "made from a different version of the data source" | The data source changed after the catalog was built. Re-run `build_catalog.py` and select again |
| "unknown KPI id(s)" | Ids come from the catalog; the message lists the valid ones |
| Validation failed | Nothing is written. Read the listed errors; they name the sheet and the field |
| Tableau shows a join or migration notice | Expected for the classic joined data source the datasource skills write; the sheets still work |
| Tableau will not open the file | Run `verify_in_tableau.py` for the exact error, then see `references/twb-xml-format.md` |

## Extending this skill safely

Tableau's file format is unforgiving and its own loader is stricter than the published schema. Before adding a
new chart type, mark, filter or workbook element, copy its XML from a real Tableau-authored workbook (Tableau
Desktop ships `Superstore.twbx` under `help\Workbooks`), add it to `twb_builder.py`, run the tests, and open the
result in Tableau (`verify_in_tableau.py`). Guessing the XML from memory is how a plausible-looking file that
Tableau rejects gets shipped. `references/twb-xml-format.md` records what has been verified.

## Files

- `scripts/build_catalog.py` (Task 1), `scripts/build_workbook.py` (Task 2), `scripts/validate_twb.py`,
  `scripts/verify_in_tableau.py`
- Library: `tds_reader.py`, `analyze.py`, `chart_rules.py`, `selection.py`, `twb_builder.py`, `render_catalog.py`, `common.py`
- `assets/catalog_template.html`, `assets/schemas/` (Tableau's official workbook schema, Apache-2.0; see `NOTICE.md`)
- `references/kpi-detection.md`, `chart-selection.md`, `selection-format.md`, `twb-xml-format.md`
- `tests/`: `python -m unittest discover -s tests` from this folder (41 offline tests; the data-source-skill
  outputs and the Tableau-saved case are tested separately, so a change to one cannot silently alter the other)
