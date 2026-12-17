# From KPI logic to Tableau calculated fields

## What `translate_kpis.py` converts on its own

| KPI logic (SQL-style) | Tableau |
|---|---|
| `SUM(a * b)` | `SUM([a] * [b])` |
| `COUNT(DISTINCT id)` | `COUNTD([id])` |
| `COUNT(*)` | `SUM(1)` |
| `AGG(x) WHERE cond` | `AGG(IF cond THEN x END)`, applied to every aggregate in the formula |
| `expr WHERE cond` (no aggregate) | `IF cond THEN expr END` |
| `AGG(x) GROUP BY d` | `{FIXED [d] : AGG([x])}` |
| `date_a - date_b` | `DATEDIFF('day', [date_b], [date_a])` |
| `date_a + 30` | `DATEADD('day', 30, [date_a])` |
| `CASE WHEN ... END` | `IF ... ELSEIF ... END` |
| `COALESCE(a, b)` | `IFNULL(a, b)` |
| `AVERAGE`, `STDDEV`, `CEIL`, `LENGTH`, `CURRENT_DATE` | `AVG`, `STDEV`, `CEILING`, `LEN`, `TODAY()` |
| `IN (...)`, `BETWEEN`, `IS NULL` | Tableau equivalents |
| another KPI by id or exact name | that KPI's calculated field |

Formulas already written in Tableau syntax (`[Field]`, `IF/THEN/END`,
`{FIXED ...}`) pass through the same checks. Field names match loosely
(`Available Qty` = `available_qty`).

## What it sends to `needs_review`

Free-text logic ("Reorder breach SKUs / stocked SKUs * 100"), `HAVING`,
`ORDER BY`, `CAST`/`::`, subqueries, unknown functions, a `WHERE` condition
that contains an aggregate, and formulas Tableau would reject because a raw
field sits next to an aggregate (`SUM([a]) / [b]`). The report lists why, and
for free text it suggests which KPIs the phrases might refer to. You resolve
each one by writing a `tableau_formula` in `overrides.json`.

## Writing a `tableau_formula` yourself

- **All-or-nothing aggregation.** Inside one formula every field is aggregated
  or none is. `SUM([qty]) / SUM([cap])` is fine; `SUM([qty]) / [cap]` is not.
  Compare a row-level field to an aggregate only inside an `IF` inside an aggregate.
- **Conditional measures**: `SUM(IF cond THEN x END)`; conditional distinct
  counts: `COUNTD(IF cond THEN [id] END)`.
- **Ratios and percentages** follow the source: if the dictionary multiplies
  by 100, so does the formula. Division by zero gives Null in Tableau, so no guard is needed.
- **Reference other KPIs** as `[KPI Name]`; do not copy their formulas.
- **Thresholds and unknown "N"s**: create a `constants` entry (a calculated
  field holding the value, e.g. 30). Tableau parameters live in workbooks, not
  in data sources, so they cannot be used here. State the assumed value in the
  note and in your summary to the user.
- **Dates**: for snapshot tables compare against the snapshot date field
  (`as_of_date`), not `TODAY()`, unless the logic says "today".

## Grain and fan-out: check before trusting a number

The data source is a join, so attributes of a lookup table repeat on every fact row.

- **Item-level attributes averaged over fact rows** (`AVG(lead_time_days)`,
  `AVG(standard_cost)`) are weighted by how many fact rows each item has. If
  the KPI means "per item", average an item-level value:
  `AVG({FIXED [item_id] : MAX([lead_time_days])})`.
- **Item threshold vs. quantity** (`available_qty < reorder_level`) compares one
  stock row (item x warehouse x bin x batch) with an item-wide threshold. That
  can flag nearly every item. If the KPI means total stock per item, compare
  `{FIXED [item_id] : SUM([available_qty])}` with the threshold.
- **Snapshot tables** hold one row set per snapshot date; summing across dates
  double counts. Check `COUNT(DISTINCT as_of_date)` and, if more than one,
  filter to a date or use the latest.
- **Joins that repeat rows** (a many-side table joined in) inflate `SUM`s; use
  `COUNTD` for counts and check totals with `preview_kpis.py`.
- **Ambiguous names**: a column present in several joined tables (`item_id`)
  resolves to the first table in the join, which is the fact table when the
  ERD starts from it. The report notes each such case.

When you keep the source's literal logic but the grain issue could change the
answer, implement it as written and put the caveat in `note`; do not silently
change what the business wrote.

## Reading a BRD

Read the whole extract. KPIs hide in tables, bullets, and sentences such as
"must show...", "calculated as...", "share of...", "number of distinct...",
"target", "threshold", "alert when". For each one capture: name, the exact
logic in the BRD's words (`definition`), the section (`source_ref`), and a
formula. Decide from the BRD:

- **Numerator, denominator, filters, time basis, unit** (percent vs ratio). If
  the BRD is silent, pick the conventional reading, say so in `notes`, and list
  it in your summary.
- **Data it needs that the data source does not have** (consumption, forecast,
  targets). Leave the KPI without a formula, list the missing field in
  `required_fields`, and tell the user which table or column is needed.
- **Dimensions** ("by warehouse") are how the KPI is sliced in a view, not
  part of the calculated field, unless the BRD wants a fixed-level value.
- **Non-KPIs** (layout, access, refresh schedule) are not calculated fields.
