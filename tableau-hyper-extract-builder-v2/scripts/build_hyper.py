#!/usr/bin/env python3
"""
Build a Tableau Hyper extract (.hyper) containing one or more tables, with
optional derived (calculated) columns and full logging via build_log.BuildLog.

Passes, in this order, because a derived column can depend on another
table's data (a cross-table aggregate) so every base table needs to be
loaded before any derived column is computed:

  1. Load every manifest table into a DataFrame. One table's failure (a
     missing file, a bad query) is caught and logged; it does not stop the
     others.
  2. Apply derived_columns.json (see apply_derived_columns.py) against the
     full set of loaded DataFrames.
  2.5. Plan ASSUMED PRIMARY KEY/FOREIGN KEY constraints from the ERD (see
     key_constraints.py) -- every table stays separate; these constraints
     are what let Tableau build the relationships itself when it opens the
     file, so a hand-written join .tds isn't relied on for that anymore.
  3. Write every table (source + derived columns), with those constraints,
     into the .hyper file via raw SQL CREATE TABLE (the typed catalog API
     can't express them), and write <output>.schema.json alongside it
     (per-table column metadata) -- build_tds.py reads this to generate a
     .tds with the ERD's joins, now backed by real key metadata.

Manifest JSON, one of two shapes per table:
  File source:
    "orders": {"file": "orders.csv"}
    "customers": {"file": "data.xlsx", "sheet": "Customers"}
  DB source (requires an env file):
    "orders": {"query": "SELECT * FROM orders"}

Usage:
    python build_hyper.py --manifest tables.json -o output.hyper --log output.log.txt
    python build_hyper.py --manifest tables.json -o output.hyper --log output.log.txt \\
        --env db.env --derived-columns derived_columns.json --existing-columns existing_columns.json
"""
import argparse
import json
import sys

from schema_utils import infer_table_definition, coerce_value, load_source_file, try_parse_dates, sanitize_identifier
from build_log import BuildLog
import key_constraints


def build(manifest, output_path, log, env_file=None, derived_specs=None, existing_columns=None, erd=None):
    """Mutates `log` (a BuildLog) throughout. Returns nothing -- read results
    off `log` afterward."""
    import pandas as pd
    from tableauhyperapi import HyperProcess, Telemetry, Connection, CreateMode, Inserter, TableDefinition, TableName, Nullability

    derived_specs = derived_specs or []
    existing_columns = existing_columns or {}

    # ---- pass 1: load every table ----
    # A connection failure here is foundational (every query-based table would fail
    # identically), so it's caught once up front rather than letting each table's
    # attempt raise the same low-level exception -- and critically, it's *caught*,
    # not left to propagate, so a bad password still produces a clean log entry per
    # affected table instead of an unhandled traceback with no log written at all.
    needs_db = any("query" in spec for spec in manifest.values())
    db_conn = None
    db_connect_error = None
    if needs_db:
        if not env_file:
            db_connect_error = "manifest has DB query table(s) but no env file was given"
        else:
            try:
                import db_connect
                db_type, cfg = db_connect.load_env(env_file)
                db_conn = db_connect.connect(db_type, cfg)
            except Exception as e:
                db_connect_error = f"could not connect to database: {e}"

    dfs = {}
    source_col_counts = {}
    try:
        for table_name, spec in manifest.items():
            try:
                if "file" in spec:
                    df = load_source_file(spec["file"], spec.get("sheet"))
                    if isinstance(df, dict):
                        raise ValueError(
                            f"'{spec['file']}' has multiple sheets; specify which one with "
                            f"a 'sheet' key. Sheets found: {list(df.keys())}"
                        )
                elif "query" in spec:
                    if db_connect_error:
                        raise ValueError(db_connect_error)
                    df = pd.read_sql(spec["query"], db_conn)
                else:
                    raise ValueError(f"spec needs either 'file' or 'query': {spec}")
                df = try_parse_dates(df)
                dfs[table_name] = df
                source_col_counts[table_name] = len(df.columns)
                for col in df.columns:
                    log.add_existing_column(
                        table_name, str(col),
                        existing_columns.get(table_name, {}).get(str(col)),
                    )
            except Exception as e:
                log.add_table_result(table_name, "error", message=str(e))
    finally:
        if db_conn is not None:
            db_conn.close()

    # ---- pass 2: derived columns ----
    derived_ok_counts = {}
    if derived_specs:
        import apply_derived_columns
        for r in apply_derived_columns.apply_all(dfs, derived_specs):
            table = r["table"]
            if r["status"] == "ok":
                derived_ok_counts[table] = derived_ok_counts.get(table, 0) + 1
                detail_note = None
                if r.get("distinct_groups") is not None:
                    detail_note = f"{r['rows_affected']} rows, {r['distinct_groups']} distinct groups"
                    detail_note += " (broadcast confirmed)" if r.get("duplicated") else " (1:1, no broadcast)"
                    if r.get("note"):
                        detail_note += f"; {r['note']}"
                log.add_derived_column(table, r["column"], r["grain"], r["definition"], "ok", detail_note=detail_note)
            else:
                log.add_derived_column(table, r["column"], r.get("grain"), r.get("definition"), "error", message=r["message"])

    # ---- pass 2.5: plan ASSUMED PRIMARY KEY / FOREIGN KEY constraints ----
    # Every table stays separate, per spec. Real key constraints embedded in
    # the .hyper are what let Tableau (2021.4+) build the relationships
    # itself from the file, and are very likely what a plain classic-join
    # .tds was missing before -- with no key metadata at all on the
    # underlying tables, Tableau's migration had nothing to validate a
    # join's cardinality against. See references/tds-xml-format.md.
    key_plan = {}
    if erd and len(dfs) > 1:
        key_plan = key_constraints.plan_key_constraints(dfs, erd)

    # ---- pass 3: write to Hyper ----
    # Table creation goes through raw SQL (not catalog.create_table()) so
    # ASSUMED PRIMARY KEY/FOREIGN KEY constraints can be declared -- the
    # typed API has no way to express them. Also collects schema_out --
    # per-table Hyper table name, row count, and column metadata (Tableau
    # datatype/role/type) -- written as <output>.schema.json alongside the
    # .hyper, which build_tds.py reads to generate the .tds.
    schema_out = {}
    with HyperProcess(telemetry=Telemetry.DO_NOT_SEND_USAGE_DATA_TO_TABLEAU) as hyper:
        with Connection(endpoint=hyper.endpoint, database=output_path,
                         create_mode=CreateMode.CREATE_AND_REPLACE) as connection:
            connection.catalog.create_schema("Extract")

            # Referenced (dimension) tables must exist before a table with a
            # foreign key pointing at them can be created.
            for table_name in key_constraints.topological_order(dfs, key_plan):
                df = dfs[table_name]
                try:
                    clean_name = sanitize_identifier(table_name)
                    _, columns_meta = infer_table_definition(df, table_name)
                    table_plan = key_plan.get(table_name)
                    pk_col = table_plan["primary_key"] if table_plan else None

                    connection.execute_command(
                        key_constraints.create_table_sql(clean_name, columns_meta, table_plan)
                    )
                    columns = [
                        TableDefinition.Column(
                            col["name"], col["hyper_type"],
                            Nullability.NOT_NULLABLE if col["name"] == pk_col else Nullability.NULLABLE,
                        )
                        for col in columns_meta
                    ]
                    table_def = TableDefinition(table_name=TableName("Extract", clean_name), columns=columns)

                    with Inserter(connection, table_def) as inserter:
                        for row in df.itertuples(index=False):
                            coerced = [
                                coerce_value(value, columns_meta[i]["hyper_type"])
                                for i, value in enumerate(row)
                            ]
                            inserter.add_row(coerced)
                        inserter.execute()

                    status = "warning" if len(df) == 0 else "ok"
                    message = "table has 0 rows" if len(df) == 0 else None
                    log.add_table_result(
                        table_name, status, row_count=len(df),
                        source_cols=source_col_counts[table_name],
                        derived_cols=derived_ok_counts.get(table_name, 0),
                        message=message,
                    )
                    schema_out[table_name] = {
                        "hyper_table_name": table_def.table_name.name.unescaped,
                        "row_count": len(df),
                        "columns": [
                            {k: str(v) for k, v in col.items() if k != "hyper_type"}
                            for col in columns_meta
                        ],
                    }
                    print(f"  wrote table '{table_name}' -> {len(df)} rows, {len(columns_meta)} columns", file=sys.stderr)
                except Exception as e:
                    log.add_table_result(table_name, "error", message=str(e))

    schema_path = output_path + ".schema.json"
    with open(schema_path, "w") as f:
        json.dump(schema_out, f, indent=2)

    log.set_output_path(output_path)
    return schema_out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", required=True, help="JSON manifest mapping table name -> source spec")
    ap.add_argument("-o", "--output", required=True, help="Output .hyper file path")
    ap.add_argument("--log", required=True, help="Output log file path")
    ap.add_argument("--env", help="env file for DB-sourced tables (queries)")
    ap.add_argument("--derived-columns", help="derived_columns.json path")
    ap.add_argument("--existing-columns", help="JSON {table: {column: description}} from the data dictionary")
    ap.add_argument("--erd-json", help="erd.json -- enables ASSUMED PRIMARY KEY/FOREIGN KEY constraints")
    ap.add_argument("--source-description", default=None, help="Human-readable source description for the log header")
    args = ap.parse_args()

    with open(args.manifest) as f:
        manifest = json.load(f)

    derived_specs = None
    if args.derived_columns:
        with open(args.derived_columns) as f:
            derived_specs = json.load(f)

    existing_columns = None
    if args.existing_columns:
        with open(args.existing_columns) as f:
            existing_columns = json.load(f)

    erd = None
    if args.erd_json:
        with open(args.erd_json) as f:
            erd = json.load(f)

    log = BuildLog()
    log.set_source(args.source_description or ("database" if args.env else "files"))
    if erd:
        log.set_erd_relationships(erd["relationships"])
    else:
        log.set_erd_missing()  # run_build.py overrides this when it has ERD info; standalone CLI use has none

    build(manifest, args.output, log, env_file=args.env, derived_specs=derived_specs,
          existing_columns=existing_columns, erd=erd)

    log.write(args.log)
    print(f"Extract written to {args.output}")
    print(f"Log written to {args.log}")


if __name__ == "__main__":
    main()
