# Semantic layer: how v2 maps a project onto Apache Ossie

## Ossie in one paragraph

Apache Ossie (incubating; this skill pins spec `0.3.0.dev0`, schema in `assets/ossie/`) describes a
semantic model as YAML. The model holds:
- **datasets**: a table or SQL source, a primary key, fields and dataset metrics;
- **relationships**: `from` (many side) to `to` (one side), on matching columns;
- **model metrics**: metrics across datasets, written with `AGG(dataset.metric)`;
- **ai_context**: instructions, synonyms, examples.

Rules the validator enforces:
- `extended_metadata` is strict. A metric may carry only `desired_direction`, `hidden` and
  `group_labels`. A field may carry only `default_aggregation`, `default_time_granularity`, `hidden`
  and `group_labels`. Anything else goes into `ai_context`, which is free-form.
- A dataset metric may use only its own fields.
- Fields and metrics share one namespace per dataset.
- An ambiguous directed join path is an error.

## How the project's inputs map

| Input | Becomes |
|---|---|
| table list row | a dataset: name, description (business name, grain), primary key, fact or dimension |
| ERD relationship | a relationship (many to one); `one_to_many` is reversed; many-to-many is skipped |
| data dictionary row | field display name and description |
| KPI (dictionary or BRD) | a dataset metric (one dataset) or model metric (several); direction, group, unit, target in metadata / ai_context |
| semantic_config.json | model description/instructions, time fields, snapshot flags, lookup columns, derived columns |
| overrides.json | per-KPI SQL and choices, helper metrics |

## One SELECT per dataset

Each dataset's source is one SELECT over its own table. It holds:
- the table's own columns;
- lookup columns, LEFT JOINed through the relationships and named `<lookup>_<column>`;
- derived columns.

Lookup columns are added only where a KPI or the config needs them. That keeps dataset metrics
inside their own dataset, as Ossie requires.

The same SELECT is used in three places:
- `CREATE VIEW <views_schema>.v_<table>`, for the semantic-layer data source;
- the extract query for direct Hyper;
- the source of `build_kpi_snapshot.py`.

So all three agree by construction.

## Stars, and why

Joining every table into one tree, as v1 did, repeats fact rows when two facts share a dimension: a
balance row is repeated once per transaction of the same item. v2 builds one star per fact: the fact
plus every dimension it reaches many-to-one, joined with LEFT joins. Each star becomes its own Tableau
data source.

Facts come from the table list's `table_type` or the config. If neither says, a table that is never
on the "one" side of a join is taken as a fact.

**Cross-fact KPIs**, such as turnover (usage ÷ stock value), are model metrics. They are computed
correctly in the Ossie model and in the artifact pages, but in Tableau they need data blending or a
workbook built on two data sources. The data-source log names each one.

## Snapshot (semi-additive) data

Snapshot data is a stock table with one row per item per date. Adding it up across dates is wrong.
Each such dataset carries `snapshot: true` and its `time_field`, and metric `ai_context` says to read
one date at a time.
- `build_kpi_snapshot.py` reads the value at the latest date, and the trend at each month's last date.
- In Tableau, put the snapshot date on a filter or the view (the dashboard skill does this).

## Rolling windows

Write "last 12 months" as a **derived flag** in the config, not inside each KPI. For example, a
`sql_raw` column `CASE WHEN {base}.<date> > (SELECT MAX(<date>) FROM {table}) - 365 THEN 1 ELSE 0
END`. KPIs then multiply by the flag.

Anchor the window on the data's latest date, not on today, so demo data and late loads still give
numbers. Use today's date only if the BRD says so.

## What is left to a person

A KPI stays `needs_review` until someone writes its SQL in `overrides.json`. Typical cases:
- a KPI defined at another grain, e.g. "items whose stock is below their reorder level", which needs
  stock summed per item and then compared;
- a distribution, e.g. "stock age profile", which is a breakdown and not one number.

Model these as a view or a Tableau level-of-detail calc in the dashboard, and record the decision as
a `note`.

## Dashboard filters

The BRD's filters ("Filters: reference date, plant, warehouse, category ...") go in
`semantic_config.json` under `filters`. The plan resolves each one per fact star:
- A dimension column is used by every star that reaches its table.
- `"time": true` becomes each fact's own time field, flagged when it is a snapshot date.
- A filter no star can reach is left out with a note.

tableau-development-v2 turns them into dashboard-wide filters, captioned with the BRD's labels.
