# data_dictionary.* format and the derived_columns.json hand-off

`data_dictionary.*` (`.csv`/`.xlsx`, parsed by `scripts/parse_data_dictionary.py`)
does two things: documents existing columns, and defines new (calculated)
ones. **It never filters columns** -- every raw source column passes through
into the extract regardless of whether it's listed here.

| Canonical | Aliases |
|---|---|
| table_name | table, table_name, tablename |
| column_name | column, column_name, field, field_name |
| description | description, definition, desc, meaning |
| formula | formula, logic, calculation, expression, derivation |
| grain | grain, granularity, level, aggregation_level |

A row **with** a formula defines a new column to add. A row **without** one
documents an existing column -- its description goes straight into the build
log, nothing to compute. A row naming a table that isn't in `tablelist.*` is
skipped with a warning (no table gets created beyond the table list).

Example:
```csv
table_name,column_name,description,formula,grain
orders,order_id,Primary key,,
orders,total_amount,,price times quantity,row
customers,lifetime_value,,Sum of this customer's order totals (orders.total_amount),customer
orders,customer_avg_order_value,,Average order total for this customer repeated on every one of their order rows,customer broadcast onto order rows
```

## Turning a formula into derived_columns.json

Formulas are **plain English on purpose** -- this keeps the data dictionary
readable by whoever wrote it, instead of forcing them into a formula
grammar. That means there's one step a script can't safely automate: reading
each formula and deciding what it actually means. Do this yourself, the same
way you'd hand-author `erd.json` for a PDF/image ERD -- read
`data_dictionary.json` (the output of `parse_data_dictionary.py`), and for
every row where `is_new` is true, write one entry into `derived_columns.json`.
Then run `run_build.py --derived-columns derived_columns.json`.

Two `kind`s cover every real case:

### `row_expr` -- computed from other columns in the same row

Use this when the formula only refers to columns already in the same table,
row by row (a price times a quantity, a date difference, a concatenation).
```json
{"table": "orders", "column": "total_amount", "kind": "row_expr",
 "expr": "price * quantity",
 "definition": "price times quantity", "grain": "row"}
```
`expr` is evaluated with pandas' `DataFrame.eval()` against that table's own
columns (including any earlier-listed new column in the same table -- list
dependencies before the columns that use them). Keep it to arithmetic and
comparisons over real column names; if the formula needs something `eval()`
can't express (a lookup in another table, a multi-step aggregation), it's
not a `row_expr` -- it's an `aggregate` below, or, rarely, something to flag
back to whoever wrote the data dictionary as ambiguous.

### `aggregate` -- computed by grouping one table and mapping onto another (or the same) table

This one shape covers all three grain situations you'll actually see:

**Same-table window** (a value repeated per group within the table it's
added to, e.g. "this order's share of the customer's total"):
```json
{"table": "orders", "column": "pct_of_customer_total", "kind": "aggregate",
 "source_table": "orders", "group_by": "customer_id",
 "agg_column": "total_amount", "agg_func": "sum",
 "join_key_on_target": "customer_id", "broadcast": true,
 "definition": "this order's share of the customer's order total",
 "grain": "customer, broadcast onto order rows"}
```

**Cross-table, landing at the target's own (coarser) grain** -- no
duplication, because the target table is already one row per key:
```json
{"table": "customers", "column": "lifetime_value", "kind": "aggregate",
 "source_table": "orders", "group_by": "customer_id",
 "agg_column": "total_amount", "agg_func": "sum",
 "join_key_on_target": "customer_id", "broadcast": false,
 "definition": "sum of this customer's order totals",
 "grain": "customer (matches customers' own grain)"}
```

**Cross-table, broadcast onto a finer table** -- e.g. a customer-level
average placed on every one of that customer's order rows:
```json
{"table": "orders", "column": "customer_avg_order_value", "kind": "aggregate",
 "source_table": "orders", "group_by": "customer_id",
 "agg_column": "total_amount", "agg_func": "mean",
 "join_key_on_target": "customer_id", "broadcast": true,
 "definition": "average order total for this customer",
 "grain": "customer, broadcast onto order rows"}
```

Fields: `source_table` is grouped by `group_by` and `agg_column` is
aggregated with `agg_func` (one of `sum`/`mean`/`count`/`min`/`max`/
`nunique`/`median`); the result is mapped onto `table` via
`join_key_on_target`, a column that must already exist there (raw or an
earlier-listed derived column) -- multi-hop joins through an intermediate
table aren't supported, so if the target table doesn't directly carry the
key, that's worth flagging rather than working around. `broadcast` is your
stated read of whether the result repeats across multiple rows of `table`;
the build empirically double-checks this (comparing rows affected to
distinct groups) and notes in the log if what actually happened doesn't
match what was declared -- so it's fine to be unsure, just state your best
read of the grain.

`source_table == table` always means `broadcast: true` -- an aggregate can't
reduce its own table's row count, so grouping a table and adding the result
back to itself is definitionally a repeat-per-group operation.

### `row_expr` across tables: `joins`

Some row-level formulas need a column that lives on a *different* table --
e.g. "available quantity times standard cost" where the cost sits on a
dimension table, not the fact table. Add `joins`: each entry left-joins
columns from another table onto the target before evaluating `expr`. The
join key must be unique on the other side (a real dimension PK, e.g.
`item_id` on `item_master`) -- this is refused rather than silently fanning
out the target table's row count if it isn't:
```json
{"table": "inventory_balance", "column": "inventory_value", "kind": "row_expr",
 "joins": [{"table": "item_master", "left_key": "item_id",
            "right_key": "item_id", "columns": ["standard_cost"]}],
 "expr": "available_qty * standard_cost",
 "definition": "available inventory value at standard cost", "grain": "row"}
```

## When a data dictionary is really a KPI/measures list

Some data dictionaries (e.g. a "KPI Dictionary" tab) define business metrics
directly rather than one row per table+column -- typically with a formula
that's a whole-extract or filtered aggregate (`SUM(x)`, `COUNT(DISTINCT x)
WHERE ...`, a ratio of two aggregates) rather than something with an obvious
single target table. **Don't force these into `row_expr`/`aggregate`** --
those two mechanisms only cover row-safe, ungrouped-or-simply-grouped
calculations that stay correct under any Tableau filter. A ratio or grand
total pre-computed once at build time and frozen into every row would be
actively wrong the moment someone filters the data in Tableau, which defeats
the point of the grain-safety this build log is trying to provide.

For each KPI: if it reduces to a `row_expr` (with `joins` if needed) or a
simple single-column `aggregate` with no WHERE-filter and no combining of
two aggregates, materialize it that way. Otherwise, log it as documented but
not materialized -- pass `run_build.py --documented-kpis kpis.json` with:
```json
[{"kpi_id": "INV006", "name": "Reserved Inventory %",
  "formula": "SUM(reserved_qty)/SUM(available_qty)*100",
  "definition": "Share of available inventory that is reserved",
  "grain": "Snapshot (whole extract, or per whatever Tableau view slices it by)",
  "required_fields": "reserved_qty, available_qty",
  "reason": "ratio of two aggregates -- build as a Tableau calculated field so it recomputes correctly under any filter/grouping, instead of freezing one global value into every row"}]
```
This still fully documents the logic and grain the log is meant to capture
-- it just doesn't pretend a build-time constant is the same thing as a
live calculated field.

## Why granularity gets logged so explicitly

A calculated column that's secretly at a coarser grain than the table it
lives in is a classic Tableau footgun: `SUM()` it naively in a view and
you'll double- or triple-count it once rows fan out per group. The build log
states the actual grain of every new column, and whether the build confirmed
duplication happened, specifically so nobody has to rediscover this the hard
way from a wrong-looking dashboard number.
