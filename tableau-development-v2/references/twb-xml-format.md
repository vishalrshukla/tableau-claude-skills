# The workbook XML: what was verified, and how

Read this before changing `scripts/twb_builder.py`. The short version: **copy XML from a real Tableau-authored
workbook, then open the result in Tableau.** A published schema alone is not enough (see "The 26.1 dead end").

## Format written: version 18.1

```xml
<workbook source-build="0.0.0 (0000.0.0.0)" source-platform="win" version="18.1" xmlns:user="...">
  <document-format-change-manifest>
    <SheetIdentifierTracking /> <SortTagCleanup /> <WindowsPersistSimpleIdentifiers />
  </document-format-change-manifest>
  <preferences> ... </preferences>
  <datasources> <datasource caption=".." inline="true" name="federated.<28 chars>" version="18.1"> ... </datasource> </datasources>
  <worksheets> <worksheet name=".."> layout-options, table(view, style, panes, rows, cols), simple-id </worksheet> ... </worksheets>
  <windows source-height="30"> <window class="worksheet" name=".."> cards, simple-id </window> ... </windows>
</workbook>
```

18.1 is what Tableau Desktop itself writes today (the `Superstore.twbx` shipped with Tableau 2026.1 and 2026.2 is
`version="18.1"`), it opens in Tableau 2018.1 and later, and it is the same version the data-source skills stamp on
their `.tds`. The manifest lists only the plain-named features the file uses, as Tableau lists them in its own
files: `SheetIdentifierTracking` (the `simple-id` elements), `SortTagCleanup` (`computed-sort`),
`WindowsPersistSimpleIdentifiers`. No `_.fcp.*` feature-flag elements are written; without those flags Tableau
reads the classic join tree in the data source exactly as it reads a `.tds`.

## The 26.1 dead end (why there is no "modern" format option)

Tableau published an official schema (github.com/tableau/tableau-document-schemas, Feb 2026) and a README that
recommends writing `version="26.1"` with a single `<ManifestByVersion />` element. A workbook written that way
passed that schema, **but Tableau Desktop 2026.2 refused to open it.** Its own loader validates against a newer,
stricter schema and logged (abridged):

```
Error(62,54):  missing required attribute 'number'                (on <worksheet>)
Error(100,34): missing required attribute 'type'                  (on <mark>)
Error(110,17): missing elements in content model
               '(((layout-options?)|(repository-location?)),table,simple-id,worksheet-number)'
```

None of `number`, `type` or `worksheet-number` are in the published 2026.1 or 2026.2 schemas, and even Tableau's
own shipped 2026.2 sample is still written as 18.1. So the modern layout depends on undocumented requirements;
the legacy layout does not. The lesson generalises: **the published schema is a floor, not proof.**

## Where each shape came from (all read directly from real files)

Files: `C:\Program Files\Tableau\Tableau 2026.x\help\Workbooks\en_US\Superstore.twbx` and `World Indicators.twbx`
(extract the `.twb` with any zip tool).

| Shape | Source |
|---|---|
| worksheet skeleton, `datasource-dependencies`, `column-instance`, `computed-sort`, `slices`, `aggregation` | Superstore: `CustomerRank`, `Sales by Segment` |
| Text-mark KPI, `cell` and `table-div` style rules | Superstore: `Total Sales` |
| Top N `groupfilter` (`end="top"`, `order`, `level-members`) | World Indicators: `Economy` |
| `mark-labels-show` pane style | Superstore: `CustomerRank` |
| worksheet `window` with `cards`/`strip`/`card` | both workbooks |
| extract connection with a relative `dbname="Data/..."` | World Indicators datasource |
| `Year-Trunc`/`Month-Trunc`/`Week-Trunc` (`tyr`/`tmn`/`twk`) | both workbooks |

`Quarter-Trunc` (`tqr`) and `Day-Trunc` (`tdy`) were not present in those samples; they follow the same pattern
and were confirmed by opening a sheet of each in Tableau (pills read `QUARTER(..)` and `DAY(..)`).

## Field pills (column-instance names)

`[<prefix>:<field name>:<suffix>]`. Suffix: `nk` nominal, `ok` ordinal, `qk` quantitative.

| Used for | derivation | prefix |
|---|---|---|
| dimension | `None` | `none` |
| SUM / AVG of a measure | `Sum` / `Avg` | `sum` / `avg` |
| aggregate calculated KPI (already aggregated) | `User` | `usr` |
| continuous year, quarter, month, week, day | `Year-Trunc`, `Quarter-Trunc`, `Month-Trunc`, `Week-Trunc`, `Day-Trunc` | `tyr`, `tqr`, `tmn`, `twk`, `tdy` |

Each worksheet's `datasource-dependencies` lists the columns it uses **plus the fields any calculated column's
formula references, transitively** (Tableau does the same), and each calculated column repeats its
`<calculation formula=..>`.

## Embedding the data source

`workbook_datasource()` copies the `.tds` `<datasource>` element: renamed to `federated.<hash>` (deterministic from
the data source), `formatted-name` dropped, the `.tds`-level manifest dropped; connection, join tree, `<cols>`, all
columns and the KPI calculations are untouched.

**Feature-flag pairs (data sources saved by Tableau Desktop only).** Such files hold alternates named
`_.fcp.<Feature>.true...<name>` and `_.fcp.<Feature>.false...<name>` (elements, and a few attributes): a reader with
the feature on takes the `.true` one, with it off the `.false` one. The workbook written here declares none of those
features, so `flatten_feature_flags()` keeps each `.false` alternate under its plain name and drops each `.true`
one, which is what a legacy reader would have taken. It does nothing to data sources that contain no such
elements. Verified on Tableau's `Sample - Superstore.tds`: the flattened workbook opens in Tableau 2026.2 and renders
real data. The legacy `<layout dim-percentage measure-percentage>` attributes this leaves behind are not in the
2026.1 schema, so `validate_twb.py` ignores exactly those two messages (as it does for the missing `explain-data`). Files the data source needs (the `.hyper` extract, CSVs) go into the
`.twbx` under the same relative paths a `.tdsx` uses (`Data/Datasources/...`); a loose `.tds` next to its extract
gets them copied in and repointed. Passwords are never in the `.tds`, so none are in the workbook.

## Verification ladder

1. **Unit tests** (`python -m unittest discover -s tests`): structure, naming, determinism, cross-references.
2. **`validate_twb.py`** (runs inside `build_workbook.py`): Tableau's published 2026.1 schema plus cross-reference
   checks (every pill defined, every sheet has a window, ids unique, formulas only name existing fields). The schema
   needs two companion files for the `user:` and `xml:` namespaces it imports without locating (`assets/schemas`),
   and one expected message is ignored: the 2026.1 schema makes `<explain-data>` mandatory, and an 18.1 workbook
   legitimately has none.
3. **`verify_in_tableau.py`**: opens it in the installed Tableau Desktop and reads the log.

Tableau's log is `Documents\My Tableau Repository\Logs\log.txt` (under `OneDrive\Documents` when Documents is
synced), JSON lines. Useful events: `end-workspace.open-workbook` (loaded; about 2 s), `detailed-error-msg`
(rejected; `v.details` lists every schema error with line and column of the `.twb`), then Tableau closes itself.
A rejection can take about a minute to surface. A successful load keeps the window open.

## What has been seen rendering in Tableau Desktop 2026.2

KPI card with the number from a bundled extract; horizontal bars sorted with value labels; Top N on an aggregate
KPI (ranked by its formula) and on a base measure; a FIXED LOD KPI (as `Avg.`); month, quarter, year, week and day
trend sheets (line for month/week/day, labelled columns for year/quarter); and a 48-sheet workbook loading in
under two seconds. Also a Tableau-saved data source (Sample - Superstore over an Excel file): KPI card
(Profit Ratio 0.1256), Sales by Category, Sales by Order Date (Month) and Profit Ratio by Region, all built from fields
that exist only in the metadata block. Dashboards: optional (`--dashboard`), one fixed-size dashboard of KPI cards and charts. Not rendered: connection types other than a bundled
Hyper extract, an Excel file, and a live PostgreSQL definition (the live one was loaded, not queried).

## Known limits

- One data source per workbook; at most one dashboard (no filter zones); no stories, parameters, actions.
- Dashboard XML: `<dashboards>` follows `</worksheets>`; the dashboard window comes first in `<windows>` with
  `maximized='true'` and a `<viewpoint>` per sheet zone. The layout is a `layout-basic` zone holding a vertical
  `layout-flow`, whose rows are horizontal `layout-flow` zones carrying `fixed-size`/`is-fixed='true'`. Without
  those two attributes Tableau ignores unequal row heights. The structure is copied from a workbook verified in
  Tableau Desktop 2026.2.
- The joined data source may still show Tableau's join/migration notice on its data-source page (a property of the
  classic join tree the data-source skills write, not of this skill); worksheets are unaffected.
- Sheet names are limited to 60 characters and stripped of `[]:*?/\<>|"`; collisions get `(2)`.
- A `.tds` with neither `<column>` definitions nor `<metadata-records>` (a bare connection, or a relationships-model
  file that leaves the schema to Tableau) cannot be read: there is no field list.
- A loose `.tds` referring to an Excel (or other non-extract, non-CSV) file by path does not get the file packaged;
  a `.tdsx` that contains it does.
- The `Profit (bin)`-style field in Tableau's sample data source shows a red "!" because it depends on a workbook
  parameter that does not exist in a standalone data source; that is in Tableau's own file, not something built here.

## Extending

Add the new shape to `twb_builder.py` **from a real workbook**, add a test that pins it, run
`build_workbook.py` on the fixture (`tests/fixtures.py` makes a data source with a bundled extract, no database
needed), then `verify_in_tableau.py`. Only then describe it as working.

## KPI cards (verified in Tableau 2026.3)

- The number is a **mark label** (`<customized-label>` with a 20 pt bold run, plus `mark-labels-show`
  in the pane style), not large cell text. Either way, a value wider than its space renders as `######`.
  Keep cards at least about 330 px wide on a 1400 px dashboard, i.e. four per row.
- **Latest-snapshot filter:** a categorical Top 1 filter on the snapshot date, ordered by `MAX([date])`.
  It is the same `<groupfilter function='end'>` XML as the Top N comparison filter, and the date is
  listed in `<slices>`.

## Dashboard filters (verified in Tableau 2026.3)

**Categorical filters.** Use an identical `<filter class="categorical" ... filter-group="N">` with a
`level-members` groupfilter on every worksheet, plus a `type-v2='filter'` zone. Its `name` is one of
those worksheets, its `param` is the field instance and its `mode` is `checkdropdown`. Changing it on
the dashboard filters all the sheets.

**Date filters.** A per-sheet `filter-group` was **not** shared for a date field. Tableau showed it as
"Apply to: Only this worksheet", whatever the mode, derivation or context flag. When set to "All using
this data source" in Tableau and re-saved, Tableau writes it **once**:
- in `<shared-views><shared-view name='<datasource>'>` between `</datasources>` and `<worksheets>`;
- with its own `<datasources>`, `<datasource-dependencies>` and the `<filter>` (`context='true'` kept);
- with no filter on the worksheets themselves, which only keep the field in `<slices>` and their
  dependencies.

The builder writes exactly that.

**Latest snapshot.** Use a workbook calculated column, `[date] = {FIXED : MAX([date])}`, and a
categorical filter `member="true"` on it. With the date filter in context, FIXED gives the latest
date within the selection.

**Number formats with units.** Put `default-format` on the KPI column in the embedded data source,
e.g. `n#,##0,,.0Mn;-#,##0,,.0Mn` or `n#,##0,.0K;-#,##0,.0K`. Each `,` after the digits divides by
1,000, and the letters after the decimals are a literal suffix. It shows on cards, axes and labels.

## BRD dashboards on the KPI summary table (verified in Tableau 2026.3)

- **Several dashboards** go in one `<dashboards>`. Only the first dashboard's window has
  `maximized='true'`; a sheet used by several dashboards is one worksheet.
- **Share of total:** a calculated column `[KPI] / TOTAL([KPI])` formatted `p0.0%`, with the dimension
  on **Columns**. Tableau's default addressing ("table across") then gives each member's share, with
  no table-calc XML. Checked on the retail test: Electronics 82.9%.
- **Monthly bars coloured by a dimension:** `<encodings><color column='[ds].[none:dim:nk]' /></encodings>`
  on a `Bar` mark, with the month on Columns.
- **Widths:** pin every zone in a row (`fixed-size` / `is-fixed='true'`); otherwise Tableau squeezes
  some.
- **Snapshot KPIs on the summary table:** formulas use
  `SUM(IF [period] = {INCLUDE : MAX(IF [fact] = "<snapshot dataset>" THEN [period] END)} THEN [part] END)`.
  INCLUDE is evaluated at the view's level of detail, so a card gets the latest month-end and a monthly
  trend gets each month's own month-end.
