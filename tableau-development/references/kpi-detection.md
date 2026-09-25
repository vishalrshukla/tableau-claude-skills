# How KPIs, dimensions and date fields are identified

`scripts/analyze.py` turns the data source's fields into the catalog. Everything below is heuristic; the user has
the last word through the selection. Change a rule by editing the token sets at the top of `analyze.py`.

## Where the fields come from

`scripts/tds_reader.py` reads every `<column>` in the data source. A data source **saved by Tableau Desktop** writes a
`<column>` only for fields the author customised (renamed, hidden, re-typed, calculated); all others are described
in `<metadata-records>` (`<metadata-record class="column">` with `local-name`, `local-type`, `aggregation`,
`parent-name`, `remote-name`). Those fields are added **after** the explicit columns and never replace one:

| From the metadata record | Becomes |
|---|---|
| `local-type` string / boolean | dimension, nominal |
| `local-type` date / datetime | dimension, ordinal |
| `local-type` integer / real with `aggregation` Sum or Avg | measure, quantitative (Tableau's own default) |
| `parent-name` / `remote-name` | the field's source table and physical column |
| any other `local-type` (spatial, ...) | skipped |

A data source with no metadata block (everything the data-source skills write) is read exactly as before;
`tests/test_tableau_saved_datasource.py` pins this. Tableau's `Sample - Superstore.tds` goes from 16 fields (1 KPI,
no dates) to 28 (Order Date and Ship Date for trends; Sales, Quantity, Discount as base measures).

## KPIs

A KPI is a **numeric measure calculated field** in the data source (`<column>` with a `<calculation>` child,
`datatype` real/integer, `role` measure). The data-source skill (v2) writes these from a KPI dictionary or BRD.

Not KPIs (listed under "skipped" in the catalog JSON):

- constants such as `30` (thresholds and helper values)
- table calculations (`RUNNING_SUM`, `WINDOW_*`, `RANK`, `LOOKUP`, ...): they only work in a specific view layout
- parameters, hidden fields, non-numeric fields

If the data source has **no** KPI fields, plain numeric measures become KPIs ("Total X", or "Average X" when the
name suggests a level, such as cost, price, days, level, rate). Identifier-like and latitude/longitude fields are
excluded. `--include-base-measures` adds them even when KPI fields exist.

### How a KPI goes onto a worksheet (aggregation)

Tableau treats a calculated measure differently depending on its formula, so the formula is classified
(`common.classify_formula`, which also follows references to other calculated fields):

| Formula kind | Example | Placed as | Instance name |
|---|---|---|---|
| aggregate | `SUM([a]) / SUM([b])` | as-is (`User`) | `[usr:Calc:qk]` |
| per-row | `[a] * [b]` | `SUM` (`AVG` if it is a ratio or level) | `[sum:Calc:qk]` / `[avg:...]` |
| FIXED level of detail | `{FIXED [k] : SUM([a])}` | `AVG` (see caution) | `[avg:Calc:qk]` |
| table calc | `RUNNING_SUM(..)` | not offered | |

A ratio KPI defined as `[KPI A] / [KPI B]` is an aggregate because the KPIs it references are aggregates. Two-argument
`MIN(a, b)` / `MAX(a, b)` are scalar functions and do not make a formula an aggregate.

**Why AVG for FIXED KPIs.** Each row carries the group's value, so SUM multiplies it by the row count of the group,
while AVG returns it exactly when the view is at the KPI's level (or finer). It is still not exact for a grand
total or a coarser breakdown, so the catalog attaches a caution to every such KPI.

### KPI shape (drives the chart)

`additive` (totals, counts), `ratio` (percent format, `%` or rate/ratio/share/margin in the name, or a top-level
division of aggregates) or `level` (averages and unit values: cost, price, days, ...). See `chart-selection.md`.

### Ids, definitions, sidecar documents

Ids are `K01`, `K02`, ... in data-source order, unless a KPI document next to the data source supplies them.
Recognised files (same folder as the data source, or the working directory), matched by internal name or by name:

| File | Written by | Gives |
|---|---|---|
| `calcs.json` | tableau-datasource-builder-v2 (`translate_kpis.py`) | id (e.g. `INV001`), status, notes |
| `kpis.json` | v2 (`parse_kpis.py`) | definition, grain, notes |
| `documented_kpis.json` | tableau-hyper-extract-builder | id, definition, grain |

Entries in these files that are **not** calculated fields in the data source are listed as "documented KPIs not in
this data source" and cannot be built. Point at other files with `--kpi-info`.

## Dimensions (what a KPI can be compared across)

Candidates: `role=dimension`, datatype string/boolean/integer, not hidden, not a parameter, not an aggregate
calculation. Each gets a tier and a score:

| Tier | Score | Rule | Default |
|---|---|---|---|
| recommended | 90 | name has a low-cardinality word: category, type, status, class, region, segment, warehouse, ... | top 3 by score are pre-ticked |
| available | 60 | any other descriptive attribute | |
| available | 58 | a **foreign key that is the only handle for its entity** (`warehouse_id` with no `warehouse_name` in the data source) | Top 10 |
| available | 55 | name-like column (`item_name`, `description`): probably many members | Top 10 |
| id | 30 | identifier (`*_id`, `*_code`, `*_number`, join keys) | hidden under "Identifier columns" |

The foreign-key rule needs the data source's `<cols>` map (which table a field came from): a column is the table's
own row key when its entity words appear in the table name (`inventory_id` in `inventory_balance`), otherwise it
names a business entity. The repeated key columns a joined data source creates (`batch_id (item_batch)`) are hidden.

Top N is only a guess because the number of members is unknown from a `.tds`. The user can clear or change it.

## Date fields

Fields of datatype date/datetime. Score 50, +25 for transactional words (order, receipt, as_of, snapshot, date,
...), -20 for attribute words (expiry, manufacture, birth, effective, ...). The best is pre-ticked. A date whose
name looks like a snapshot date gets a warning: totals and counts add up across the snapshots inside a period, so a
monthly sum of a stock measure is inflated. Confirmed in testing: with three monthly snapshots of about 6,000, the
yearly total showed 16,479.
