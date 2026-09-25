#!/usr/bin/env python3
"""
Parse tablelist.* -- the list of tables to include in the extract.

.txt: one table name per line (blank lines and lines starting with # skipped).
.csv/.xlsx: an alias-matched name column, plus optional override columns:
  - file / sheet: which source file (and sheet, for Excel) a table's data
    comes from, for SOURCE_TYPE=files. When omitted, run_build.py falls back
    to the naming convention "<FILES_DIR>/<table_name>.<ext>".
  - query: a custom SQL query for that table, for SOURCE_TYPE=database. When
    omitted, run_build.py falls back to "SELECT * FROM <table_name>".

See references/table-list-format.md.

Usage:
    python parse_table_list.py tablelist.csv -o tablelist.json
"""
import argparse
import json
import sys
import pandas as pd

NAME_ALIASES = ["table", "table_name", "tables", "tablename"]
FILE_ALIASES = ["file", "filename", "source_file", "source"]
SHEET_ALIASES = ["sheet", "sheet_name", "tab"]
QUERY_ALIASES = ["query", "sql", "custom_query"]


def normalize_key(s):
    return str(s).strip().lower().replace(" ", "_").replace("-", "_")


def find_column(columns_normalized, aliases):
    for alias in aliases:
        if alias in columns_normalized:
            return columns_normalized[alias]
    return None


def parse_table_list_file(path, sheet=None):
    lower = path.lower()
    if lower.endswith(".txt"):
        entries = []
        with open(path, encoding="utf-8") as f:
            for line in f:
                name = line.strip()
                if not name or name.startswith("#"):
                    continue
                entries.append({"table": name, "file": None, "sheet": None, "query": None})
        if not entries:
            raise ValueError(f"no table names found in {path}")
        return entries

    if lower.endswith((".xlsx", ".xls")):
        df = pd.read_excel(path, sheet_name=sheet if sheet else 0)
    elif lower.endswith(".csv"):
        df = pd.read_csv(path)
    else:
        raise ValueError(f"Unsupported table list file type: {path}")

    columns_normalized = {normalize_key(c): c for c in df.columns}
    name_col = find_column(columns_normalized, NAME_ALIASES)
    if name_col is None:
        raise ValueError(
            f"could not find a table-name column in {path}. Actual columns: {list(df.columns)}. "
            f"Expected one of: {NAME_ALIASES}"
        )
    file_col = find_column(columns_normalized, FILE_ALIASES)
    sheet_col = find_column(columns_normalized, SHEET_ALIASES)
    query_col = find_column(columns_normalized, QUERY_ALIASES)

    entries = []
    for _, row in df.iterrows():
        name = str(row[name_col]).strip()
        if not name or name == "nan":
            continue
        entries.append({
            "table": name,
            "file": str(row[file_col]).strip() if file_col and pd.notna(row[file_col]) else None,
            "sheet": str(row[sheet_col]).strip() if sheet_col and pd.notna(row[sheet_col]) else None,
            "query": str(row[query_col]).strip() if query_col and pd.notna(row[query_col]) else None,
        })

    if not entries:
        raise ValueError(f"no table names found in {path}")
    return entries


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("table_list_file")
    ap.add_argument("--sheet", default=None)
    ap.add_argument("-o", "--output", default="tablelist.json")
    args = ap.parse_args()

    try:
        entries = parse_table_list_file(args.table_list_file, args.sheet)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)

    with open(args.output, "w") as f:
        json.dump(entries, f, indent=2)

    print(f"Parsed {len(entries)} table(s): {[e['table'] for e in entries]}")
    print(f"Written to {args.output}")


if __name__ == "__main__":
    main()
