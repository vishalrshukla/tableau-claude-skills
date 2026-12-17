#!/usr/bin/env python3
"""
Parse tablelist.* -- the list of tables to include in the data source.

.txt: one table name per line (blank lines and lines starting with # skipped).
.csv/.xlsx: an alias-matched table-name column, found on whichever sheet and
header row has one (title rows and summary sheets above it are fine; see
sheet_finder.py), plus optional columns:
  - schema: the table's schema, when tables come from more than one
  - in scope / include: rows marked No / False / Exclude are left out
  - business name, table type, grain, primary key, description: carried
    through for the semantic layer and the build log
  - file / sheet: which source file (and sheet) a table comes from, for
    SOURCE_TYPE=files (default "<FILES_DIR>/<table_name>.<ext>")
  - query: a custom SQL query for that table, for SOURCE_TYPE=database
    (default "SELECT * FROM <schema>.<table_name>")

See references/table-list-format.md.

Usage:
    python parse_table_list.py tablelist.xlsx [--sheet NAME] -o tablelist.json
"""
import argparse
import json
import sys

from sheet_finder import cell, locate_table, truthy

ALIASES = {
    "table": ["table", "table_name", "tables", "tablename", "table name", "object_name", "entity"],
    "schema": ["schema", "schema_name", "db_schema", "database_schema", "owner"],
    "in_scope": ["in_scope", "in scope", "include", "included", "selected", "use", "in_extract", "required"],
    "business_name": ["business_name", "display_name", "caption", "friendly_name", "label"],
    "table_type": ["table_type", "type", "kind", "table_kind", "role"],
    "grain": ["grain", "granularity", "level"],
    "primary_key": ["primary_key", "primary_key_db", "pk", "key", "keys", "unique_key"],
    "description": ["description", "purpose", "reason_purpose", "reason", "notes", "comment"],
    "file": ["file", "filename", "source_file", "source"],
    "sheet": ["sheet", "sheet_name", "tab"],
    "query": ["query", "sql", "custom_query"],
}
NAME_ALIASES = ALIASES["table"]


def _blank_entry(name):
    return {"table": name, "schema": None, "business_name": None, "table_type": None, "grain": None,
            "primary_key": None, "description": None, "file": None, "sheet": None, "query": None}


def parse_table_list_full(path, sheet=None):
    """Returns {"tables": [...], "excluded": [...], "sheet": name or None, "columns": {canonical: header}}."""
    lower = path.lower()
    if lower.endswith(".txt"):
        entries = []
        with open(path, encoding="utf-8") as f:
            for line in f:
                name = line.strip()
                if not name or name.startswith("#"):
                    continue
                entries.append(_blank_entry(name))
        if not entries:
            raise ValueError(f"no table names found in {path}")
        return {"tables": entries, "excluded": [], "sheet": None, "columns": {"table": "(one per line)"}}

    if lower.endswith(".json"):
        # this parser's own output (a list of entries), so every later step can take either form
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        entries = data["tables"] if isinstance(data, dict) else data
        return {"tables": [{**_blank_entry(e["table"]), **e} for e in entries], "excluded": [], "sheet": None,
                "columns": {"table": "(json)"}}

    if not lower.endswith((".xlsx", ".xlsm", ".xls", ".csv")):
        raise ValueError(f"Unsupported table list file type: {path}")

    df, found_sheet, cols = locate_table(path, ALIASES, required=["table"], sheet=sheet,
                                         prefer_sheet_words=("table", "list", "scope"))
    entries, excluded = [], []
    for _, row in df.iterrows():
        name = cell(row, cols["table"])
        if not name or name.startswith("#") or name.lower() in ("total", "totals"):
            continue
        e = _blank_entry(name)
        for k in ALIASES:
            if k not in ("table", "in_scope"):
                e[k] = cell(row, cols[k])
        if e["primary_key"] and e["primary_key"].strip("() ").lower() in ("none", "none declared", "n/a", "-"):
            e["primary_key"] = None
        scope = truthy(cell(row, cols["in_scope"])) if cols["in_scope"] else None
        (excluded if scope is False else entries).append(e)

    if not entries:
        raise ValueError(f"no table names found in {path}" + (f" ({len(excluded)} marked out of scope)" if excluded else ""))
    return {"tables": entries, "excluded": excluded, "sheet": found_sheet,
            "columns": {k: v for k, v in cols.items() if v}}


def parse_table_list_file(path, sheet=None):
    """Back-compatible: the list of in-scope table entries."""
    return parse_table_list_full(path, sheet)["tables"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("table_list_file")
    ap.add_argument("--sheet", default=None)
    ap.add_argument("-o", "--output", default="tablelist.json")
    args = ap.parse_args()

    try:
        result = parse_table_list_full(args.table_list_file, args.sheet)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)

    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(result["tables"], f, indent=2)

    print(f"Parsed {len(result['tables'])} table(s) from sheet {result['sheet']!r}: "
          f"{[e['table'] for e in result['tables']]}")
    if result["excluded"]:
        print(f"Left out (marked out of scope): {[e['table'] for e in result['excluded']]}")
    print(f"Written to {args.output}")


if __name__ == "__main__":
    main()
