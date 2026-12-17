#!/usr/bin/env python3
"""
Read the columns and types of every table in tablelist.* from the source
named in .env (a database, or CSV files), and write schema.json. No data is
kept: a database table is sampled (200 rows) only to infer types, exactly as
the live .tds build does.

schema.json:
{"source_type": "database", "db_type": "postgres", "default_schema": "sales",
 "tables": {"orders": {"schema": "sales", "columns": [
     {"name": "order_id", "original_name": "order_id", "tableau_datatype": "string",
      "role": "dimension", "type": "nominal"}, ...]}},
 "errors": {"missing_table": "relation does not exist"}}

Usage:
    python introspect_schema.py --env .env --table-list tablelist.xlsx -o schema.json [--files-dir DIR]
"""
import argparse
import warnings
import json
import os
import sys

import load_source
import parse_table_list

warnings.filterwarnings("ignore", message="pandas only supports SQLAlchemy")


def introspect(env_path, table_entries, files_dir=None):
    import build_tds

    source = load_source.load_source_config(env_path)
    out = {"source_type": source["source_type"], "db_type": source.get("db_type"),
           "default_schema": source.get("schema"), "tables": {}, "errors": {}}
    if source["source_type"] == "database":
        for e in table_entries:
            schema = e.get("schema") or source.get("schema")
            try:
                cols = build_tds.introspect_db_columns(source["db_type"], source["cfg"], schema, e["table"])
                out["tables"][e["table"]] = {"schema": schema, "columns": cols}
            except Exception as ex:  # noqa: BLE001 - reported per table, the rest still run
                out["errors"][e["table"]] = str(ex).strip().splitlines()[0][:300]
    else:
        files_dir = files_dir or source.get("files_dir") or os.path.dirname(os.path.abspath(env_path))
        out["files_dir"] = files_dir
        for e in table_entries:
            try:
                cols = build_tds.sample_csv_columns(files_dir, e.get("file") or e["table"])
                out["tables"][e["table"]] = {"schema": None, "columns": cols}
            except Exception as ex:  # noqa: BLE001
                out["errors"][e["table"]] = str(ex).strip().splitlines()[0][:300]
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", required=True)
    ap.add_argument("--table-list", required=True)
    ap.add_argument("--sheet")
    ap.add_argument("--files-dir")
    ap.add_argument("-o", "--output", default="schema.json")
    args = ap.parse_args()
    entries = parse_table_list.parse_table_list_file(args.table_list, args.sheet)
    result = introspect(args.env, entries, args.files_dir)
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
    for t, v in result["tables"].items():
        print(f"  {t}: {len(v['columns'])} columns")
    for t, msg in result["errors"].items():
        print(f"  ERROR {t}: {msg}", file=sys.stderr)
    print(f"Written to {args.output}")
    if not result["tables"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
