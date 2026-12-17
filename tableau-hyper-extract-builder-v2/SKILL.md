---
name: tableau-hyper-extract-builder-v2
description: Builds an Apache Ossie semantic layer and Tableau data sources from a project's own inputs -- a .env (database or files), a table list, an ERD, and a BRD and/or KPI dictionary (plus an optional data dictionary). It writes the Ossie YAML model, a Semantic_Layer.md with a diagram, and SQL for each dataset. Then it builds either semantic-layer views in the database (live .tds/.tdsx on the views) or a direct .hyper extract from the same SQL. Every KPI becomes both a SQL metric and a Tableau calculated field. For a data-source-only request it hands off the .tdsx and offers two Claude artifact pages: a KPI dashboard and a semantic-layer explorer. For a dashboard request it hands off to tableau-development-v2 and publishes nothing. Use this when the user wants a semantic layer, Ossie / OSI model, KPI layer, semantic views, a Tableau data source or .hyper extract from tables plus an ERD/BRD/KPI list, or a dashboard built on those -- even if they don't say "semantic layer".
---

# Tableau Hyper Extract Builder v2 -- semantic layer first

**Generic by design.** Nothing in this skill is specific to one project. Every name, key, join, KPI and
filter comes from the project's own files: `.env`, the table list, the ERD, the BRD and/or KPI
dictionary, and an optional data dictionary. Never hardcode a project's table or column names in the
scripts. Project-specific judgment goes into two JSON files in the project folder,
`semantic_config.json` and `overrides.json`, which you write with the user (see step 4).

What v2 adds over v1:

1. An **Apache Ossie semantic model** (`<name>.ossie.yaml`), built from the BRD, the KPIs and the ERD,
   and validated against the Ossie JSON schema.
2. **Semantic_Layer.md**, with a rendered diagram (`Semantic_Layer.png`), a Mermaid version and tables
   of datasets, joins, KPIs and data sources.
3. Before any data source is built, **ask the user** which kind they want:
   - **semantic-layer views:** one `CREATE VIEW` per dataset in the database, with a live
     `.tds`/`.tdsx` on the views;
   - **direct Hyper:** a `.hyper` extract loaded by running the same SQL, with no database changes.
4. **One star per fact table.** Each fact plus the dimensions it reaches many-to-one becomes its own
   data source. Totals never fan out across facts (v1 joined every table into one tree, which repeats
   rows when there are two facts).
5. Every KPI is written once and becomes both an **Ossie SQL metric** and a **Tableau calculated
   field** inside its star.
6. **Data source only:**
   - check the Tableau MCP connection and hand off the `.tdsx`. Do not publish it: the Tableau MCP
     publishes workbooks only;
   - offer two **Claude artifact pages**: a KPI dashboard and a semantic-layer explorer.
7. **Dashboard:** publish nothing. Hand the data sources and semantic plan to
   `tableau-development-v2`.

All scripts are in `scripts/` and run from any folder (`python <skill>/scripts/<x>.py --help`).
Write intermediate files into a work folder (e.g. `<project>/semantic_build/`), not into the skill.

## The flow

### 1. Discover the inputs

```
python scripts/discover_inputs.py --folder <project> -o <work>/inputs.json
```

The script classifies files by name and content:
- `.env`
- the table list
- the ERD: a structured sheet, or a picture or PDF
- the BRD: .docx, .pdf, .md or .txt
- the KPI dictionary
- the data dictionary

It also finds relationship and KPI sheets inside other workbooks, e.g. a "Relationships" sheet in the
table list. It exits with code 2 if `.env` or the table list is missing: ask the user for them. Never
guess.

Then parse each input into JSON:

```
python scripts/parse_table_list.py <tablelist> -o <work>/tablelist.json
python scripts/parse_erd.py <erd file> [--sheet <sheet>] -o <work>/erd.json
python scripts/parse_data_dictionary.py <data dictionary> -o <work>/dd.json        # optional
python scripts/parse_kpis.py <kpi dictionary> [--sheet <sheet>] -o <work>/kpis.json   # if there is one
python scripts/introspect_schema.py --env <project>/.env --table-list <tablelist> -o <work>/schema.json
```

- **The parsers locate the right sheet and header row themselves.** Each scans every sheet and the
  first rows for a header that matches its aliases (see `references/*-format.md`). Rows marked out of
  scope in the table list are excluded and reported.
- **A picture or PDF ERD:** read it with `Read` and write `erd.json` by hand, in the format of
  `references/erd-format.md`.
- **A BRD:** run `python scripts/extract_brd.py <brd> -o <work>/brd_extract.md --candidates
  <work>/kpis_candidates.json`. Read the dump, then write `kpis.json`. Use the candidates if a KPI
  table was found; otherwise write the KPIs from the prose, in the format of
  `references/kpi-input-formats.md`. A BRD is also the source for the model's description, business
  rules (time windows, snapshot rules, exclusions), targets and directions.
- **`introspect_schema.py` reads columns and types only:** a 200-row sample from the database, or the
  CSV headers.

### 2. Ask what is being built

Ask the user one question before building anything:

> **Data source only, or a dashboard too?**

The answer decides step 8. Don't ask again later.

### 3. Build the semantic layer (first pass)

```
python scripts/build_semantic_layer.py --schema <work>/schema.json --table-list <work>/tablelist.json \
    --erd <work>/erd.json [--data-dictionary <work>/dd.json] [--kpis <work>/kpis.json] \
    [--overrides <project>/overrides.json] [--config <project>/semantic_config.json] \
    --name <model_name> [--views-schema <schema>] [--dialect postgres|sqlserver|oracle|sqlite] \
    --out-dir <work>/semantic
```

It writes:
- `<name>.ossie.yaml`
- `<name>_semantic_views.sql`
- `<name>_dataset_queries.sql`
- `semantic_plan.json` (read by every later script)
- `KPI_semantic_report.md`

How it decides:

- **Facts:** a table-list `table_type` naming fact, transaction, snapshot, event, movement or ledger,
  or `"fact": true` in the config. Otherwise inferred from the join graph.
- **Joins:** kept fact-first, and only while every directed path between two tables stays unique.
  Joins left out are listed in the plan and the report. Many-to-many joins are skipped with a note.
- **Dataset columns:** each dataset is one SELECT over one table. It holds the table's own columns,
  plus lookup columns a KPI needs (named `<lookup>_<column>`, LEFT JOINed), plus derived columns.
- **KPIs:** become SQL metrics.
  - A formula written in Tableau or SQL style is parsed.
  - Free text is marked **needs_review**.
  - A KPI that uses two facts becomes a model metric, `AGG(dataset.metric)`.
  - Every dataset also gets a `<dataset>_record_count` metric.
- **Time and snapshots:** each dataset's time field is taken from the config, from a single date
  column, or from a date column whose name looks like a transaction or snapshot date. Snapshot
  (semi-additive) datasets are recognised by date names such as `as_of` or `snapshot`, or by their
  grain text.

### 4. Resolve the KPIs that need review

This is the judgment step. Read `KPI_semantic_report.md`, plus the BRD and KPI definitions, and write
the answers into the project's own files.

**`overrides.json`** -- per KPI id. Each entry can set:
- `sql_expression`, which is the usual fix. Use the dataset's column names. Write a lookup column as
  `table.column`, e.g. `item_master.standard_cost`, which adds the join. Model metrics use
  `AGG(dataset.metric_name)`.
- `dataset`, `time_field`, `snapshot`
- `direction` (`higher_is_better` / `lower_is_better` / `neutral`), `datatype`, `format`
- `tableau_formula`, which wins over the translated one
- `note`, for a KPI deliberately left out, with the reason

A key starting with `_` is a **helper metric**: it has no KPI id and exists so model metrics can
combine it. For example, `"_USAGE_12M": {"name": ..., "sql_expression": ..., "dataset": ...}`.

**`semantic_config.json`** -- the model and dataset choices:

```json
{
  "model": {"description": "...", "instructions": "...", "synonyms": ["..."], "examples": ["..."]},
  "views_schema": "<schema for the views>",
  "view_prefix": "v_",
  "datasets": {
    "<table>": {
      "fact": true,
      "time_field": "<date column>",
      "snapshot": true,
      "description": "...",
      "exclude_columns": ["..."],
      "enrich": [{"table": "<lookup table>", "columns": ["<col>", "..."]}],
      "derived": [
        {"name": "<col>", "sql": "<expression on this table's columns>", "datatype": "real"},
        {"name": "<col>", "sql_raw": "<SQL with {base}, {table}, {schema}, {table:<other>}>", "datatype": "integer"}
      ]
    }
  },
  "filters": [
    {"label": "Reference date", "time": true},
    {"label": "<BRD filter name>", "table": "<table>", "column": "<column>"}
  ]
}
```

**`filters`** -- the dashboard filters the BRD asks for, usually a "Filters" line per dashboard.
- Map each business term to a column. For example, "Plant" may be `warehouse.location`, and "Category
  type" may be `item_category.category_type`.
- `"time": true` means each fact's own time field: the reference date, or the snapshot date for stock
  data.
- Keep the BRD's wording as the `label`. The dashboard shows it as the filter's title.
- A term with no matching column is left out with a note. Tell the user which ones.

**`dashboards`** -- the dashboards the BRD defines, e.g. a "Dashboards" section with one table per
dashboard. Build **only what the BRD lists**; never add an analysis it doesn't ask for. Per dashboard:
- `id`, `name`, `purpose`, the BRD's `kpis` (ids as written), and `visuals` taken from its "Visuals"
  line.
- **`tiles`:** a KPI card per dashboard KPI.
- **`bars`:** `"metrics"` × `"by"`, e.g. "value by category type, plant and warehouse".
- **`share`:** % of total, e.g. "ABC value share".
- **`top`:** `"n"`, e.g. "top 10 items by value".
- **`trend`:** monthly, e.g. "month-on-month trend", "accuracy trend".
- **`time_bars`:** monthly bars coloured by a dimension, e.g. "inflow vs outflow by month and
  transaction type".

Dimensions are written as `"table.column"`. Metrics are KPI ids, or helper metrics from
`overrides.json` such as a signed quantity for inflow vs outflow. A visual the vocabulary can't
express (status matrix, calendar, heat map, item table) goes in `"not_built"` with the reason. It is
then shown on the dashboard as "Not shown yet", never replaced by something else.

```json
"dashboards": [{"id": "D1", "name": "...", "purpose": "...", "kpis": ["K-01", "K-02"],
  "visuals": [{"type": "tiles"},
              {"type": "bars", "title": "Value by region", "metrics": ["K-02"], "by": ["customer.region"]},
              {"type": "share", "metrics": ["K-02"], "by": ["product.abc_class"]},
              {"type": "top", "metrics": ["K-02"], "by": ["product.product_name"], "n": 10},
              {"type": "trend", "metrics": ["K-02"]}],
  "not_built": [{"visual": "Heat map", "why": "..."}]}]
```

When dashboards are defined, the semantic layer also produces the **KPI summary table**
(`<name>_kpi_mart.sql`, the view `v_kpi_mart`, and `kpi_mart` in the plan). It is one table:
- **Rows:** one per dataset × month × the dimension columns the dashboards and filters use.
- **Columns:** every KPI split into additive parts (sums, counts). A distinct count carries its key
  column instead.

Tableau rebuilds each KPI from its parts. So KPIs from different fact tables, including cross-fact
ratios such as turnover, DIO, scrap rate and accuracy, sit on one data source, and the filters work
on all of them. Snapshot KPIs read the latest month-end in view: overall on a card, per month on a
trend. A KPI with MEDIAN or a distinct count of an expression can't be split; it is listed under
`kpi_mart.left_out`.

Derived columns hold business rules that a KPI would otherwise repeat: rolling-window flags, type
flags, totals of parts. `sql_raw` is for subqueries. `{table}` is the dataset's own table, fully
qualified. `{base}` is its alias in the SELECT.

Show the user what you decided, especially any KPI left out, then re-run step 3 until the report
reads well. Some KPIs may stay unresolved, e.g. thresholds at a different grain, or ones that need a
level-of-detail expression. Leave those with a `note` and tell the user; don't force them in.

### 5. Validate

```
python scripts/validate_semantic_model.py <work>/semantic/<name>.ossie.yaml [--json <work>/semantic/validation.json]
```

The validator checks:
- the bundled Ossie JSON schema (`assets/ossie/ossie-schema.json`, version 0.3.0.dev0)
- unique names and primary keys
- that each dataset metric uses only its own fields
- relationship columns and arity
- cycles and ambiguous join paths
- that every `AGG()` reference exists
- SQL syntax, if `sqlglot` is installed

If a checkout of apache/ossie is present, also pass `--official <ossie>/validation/validate.py`. Fix
every error before going on.

### 6. Diagram: Semantic_Layer.md

```
python scripts/semantic_diagram.py --plan <work>/semantic/semantic_plan.json \
    --model <work>/semantic/<name>.ossie.yaml --out-dir <work>/semantic [--title "..."]
```

It writes:
- `Semantic_Layer.png`: facts on top, dimensions below, labelled joins, KPIs listed in each box
- `Semantic_Layer.md`: the image, a Mermaid version, and tables of datasets, relationships, KPI
  metrics, KPIs not in the model and data sources

Look at the PNG with `Read` before showing it to the user.

### 7. Ask: semantic views or direct Hyper?

Ask before building any data source:

> **Build the data source on semantic-layer views in the database, or as a direct Hyper extract?**

**Semantic-layer views.** These change the database, so show the SQL and ask first.

1. Show `<name>_semantic_views.sql`: its schema and view names, and that it only creates views.
2. Dry-run it, which runs everything inside a transaction and rolls back:
   ```
   python scripts/apply_sql.py --env <project>/.env --sql <work>/semantic/<name>_semantic_views.sql --dry-run --check
   ```
3. Only after the user says yes, create the views:
   ```
   python scripts/apply_sql.py --env <project>/.env --sql <work>/semantic/<name>_semantic_views.sql --yes --check
   ```
   If the user says no, or the source is files, stop here or offer direct Hyper instead.
4. Build the live data sources on the views:
   ```
   python scripts/build_semantic_datasource.py --plan <work>/semantic/semantic_plan.json \
       --env <project>/.env --mode views --out-dir <work>/datasources [--overrides <project>/overrides.json]
   ```

**Direct Hyper.** The database is not changed.

```
python scripts/build_semantic_datasource.py --plan <work>/semantic/semantic_plan.json \
    --env <project>/.env --mode hyper --out-dir <work>/datasources [--overrides <project>/overrides.json] \
    [--facts f1,f2] [--page-size 20000]
```

The same dataset SELECTs (also saved as `<name>_dataset_queries.sql`) are run and written into a
`.hyper`, one per star. Database tables are read in pages ordered by primary key, and a failed page is
retried on a new connection, so a slow link or a pooler time limit doesn't sink a big extract.
Expect a large table over a slow link to take minutes: run it in the background.

Both modes write, per fact, into `<out-dir>/<fact>/`:
- `<name>_<fact>.tds` and `.tdsx` (and `.hyper`)
- `calcs.json`
- `KPI_calculated_fields.md`
- a log

They also write:
- `kpi_values.json` beside each data source: today's value of each KPI, measured with aggregate SQL. The
  workbook uses it to show numbers in K / Mn / Bn and percentages. Skip it with `--no-values`.
- `datasources.json`: a summary of all the data sources.
- `kpi_mart/` **when the plan has dashboards**: the KPI summary table as its own data source. It is
  `v_kpi_mart` in views mode, a `.hyper` in Hyper mode, every KPI is a calculated field, and its
  `semantic_plan.json` points the dashboards and filters at the summary table's columns. Build only
  this one with `--facts kpi_mart`. Over a slow link it is the slow part: the demo's 133k rows took
  about 20 minutes.

What goes into each star:
- The calculated fields are the star's own KPIs, translated from the metric SQL. Model metrics whose
  parts all live in this star are included too.
- **Cross-fact KPIs can't be calculated inside one star.** They stay in the Ossie model and the
  artifact pages; in Tableau they need blending or a workbook-level calc. Tell the user which ones.
- Read each log and `KPI_calculated_fields.md`, and pass on anything skipped.

### 8a. Data source only: hand off, then offer the artifact pages

1. **Tableau Cloud / Server.**
   - If a Tableau MCP is connected, call its `list-projects` (or `list-datasources`) to confirm the
     connection, and tell the user which site it reaches.
   - **Don't publish the data source.** The Tableau MCP publishes workbooks only, not `.tdsx`.
   - Hand off the `.tdsx` files and their paths. The user can publish them from Tableau Desktop
     (Server > Publish Data Source).
2. **Ask whether to create the Claude artifact pages.** On a yes:
   ```
   python scripts/build_kpi_snapshot.py --plan <work>/semantic/semantic_plan.json --env <project>/.env \
       --out-dir <work>/artifacts [--max-dims 4] [--months 24]
   python scripts/render_artifact_pages.py --snapshot <work>/artifacts/kpi_snapshot.json \
       --plan <work>/semantic/semantic_plan.json --model <work>/semantic/<name>.ossie.yaml \
       --out-dir <work>/artifacts [--title "..."]
   ```
   - `build_kpi_snapshot.py` only reads. It runs every metric's SQL, inlining the dataset SELECTs so
     no views are needed, and works out:
     - the value, read at the latest snapshot for semi-additive KPIs;
     - a monthly trend, using each month's last snapshot for stock KPIs;
     - breakdowns by the star's text dimensions.
   - Every query it ran goes into `kpi_queries.sql`, and tidy CSVs are written too.
   - `render_artifact_pages.py` writes two self-contained pages:
     - **`KPI_Dashboard.html`:** KPI tiles by group, a trend line, breakdown bars, and each KPI's
       definition and SQL.
     - **`Semantic_Layer_Explorer.html`:** the diagram, searchable datasets/fields/metrics,
       cross-dataset KPIs, relationships, data sources and open items.
3. Publish each page as a Claude artifact. Call the artifacts `guide` first, then `publish_files`
   with the HTML file, title and icon. Say that the numbers are a snapshot taken when the page was
   made.

### 8b. Dashboard: publish nothing

Don't publish anything and don't build the artifact pages. Hand off to `tableau-development-v2` with:
- the data source folder(s)
- `semantic_plan.json`
- the Ossie YAML

When the BRD defines dashboards, run tableau-development-v2's
`build_workbook.py --datasource <out>/kpi_mart/<name>_kpi_mart.tdsx --brd-dashboards`. It builds one
Tableau dashboard per BRD dashboard, with exactly the KPIs, visuals and filters the BRD lists, and
reports what can't be shown yet. Otherwise that skill reads the KPI definitions, directions and
snapshot fields, plus the BRD filters and `kpi_values.json`, from a star data source. Either way,
filters cover the whole dashboard and numbers show in K / Mn / Bn.

## Rules

- **Generic only.** Don't add project names to the scripts. Project choices go in
  `semantic_config.json` and `overrides.json`, in the project folder.
- **Database writes only after an explicit yes.**
  - `apply_sql.py` refuses to run without `--yes`.
  - Dry runs and SELECTs are fine.
  - `build_semantic_datasource.py`, `build_kpi_snapshot.py` and `introspect_schema.py` only read.
- **Credentials stay in `.env`.** They are never written into a `.tds`; Tableau asks for the
  password.
- **Speak plainly about limits:**
  - cross-fact KPIs aren't inside one star;
  - KPIs left as `needs_review` aren't anywhere until someone writes their SQL;
  - artifact numbers are a snapshot.

## Scripts

| Script | Does |
|---|---|
| `discover_inputs.py` | find and classify the project's input files |
| `parse_table_list.py`, `parse_erd.py`, `parse_data_dictionary.py`, `parse_kpis.py`, `extract_brd.py` | inputs to JSON (`sheet_finder.py` locates sheets and header rows) |
| `introspect_schema.py` | columns and types of each table (DB sample or CSV) |
| `build_semantic_layer.py` | Ossie YAML, views SQL, dataset queries, semantic_plan.json, KPI report |
| `kpi_sql.py`, `kpi_lang.py`, `kpi_common.py` | KPI formula parser; SQL and Tableau printers |
| `validate_semantic_model.py` | schema and structure checks (+ official validator) |
| `semantic_diagram.py` | Semantic_Layer.png + Semantic_Layer.md |
| `apply_sql.py` | run the views SQL in one transaction (`--dry-run`, `--yes`, `--check`) |
| `build_semantic_datasource.py` | one data source per fact star (views or hyper mode) with KPI calcs |
| `translate_kpis.py`, `inject_calcs.py`, `preview_kpis.py` | KPI to Tableau calc, inject into `.tds`, preview |
| `build_kpi_snapshot.py` | KPI values, trends, breakdowns for the artifact pages |
| `render_artifact_pages.py` | KPI_Dashboard.html + Semantic_Layer_Explorer.html |
| `build_tds.py`, `build_tdsx.py`, `build_hyper.py`, `db_connect.py`, `load_source.py`, ... | v1 building blocks, reused |
| `build_live_tds.py`, `run_build.py` | the v1 flows (one joined live `.tds`; full extract), still available |

References:
- `references/semantic-layer.md`: Ossie mapping, stars, snapshots, limits
- `references/kpi-input-formats.md`, `references/kpi-to-tableau-formulas.md`
- `references/erd-format.md`, `references/table-list-format.md`, `references/env-format.md`
- `references/data-dictionary-format.md`

Tests: `python -m pytest tests -q`.
