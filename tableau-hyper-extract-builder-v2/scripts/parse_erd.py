#!/usr/bin/env python3
"""
Parse an ERD file (CSV or Excel) describing joins between tables into a
normalized list of relationships. Tables/relationships are used for
cross-checking tablelist.* and for documenting relationships in the build
log -- a .hyper extract carries no join metadata, so this is never used to
build a join tree (contrast with the tds-building skill this one started
from).

Expected shape (flexible on column names -- see references/erd-format.md):
one row per join, with a "from" table+column, a "to" table+column, an
optional join type, and optional cardinality/description columns.

Usage:
    python parse_erd.py <erd_file.csv|.xlsx> [--sheet SHEET_NAME] -o erd.json

Output JSON:
{
  "tables": ["orders", "customers", ...],
  "relationships": [
    {"from_table": "orders", "from_column": "customer_id",
     "to_table": "customers", "to_column": "id",
     "join_type": "inner", "cardinality": "many-to-one",
     "description": null}
  ]
}
"""
import argparse
import json
import sys
import pandas as pd

from sheet_finder import locate_table

# Column-name aliases we'll recognize, in priority order. Real-world ERD
# exports rarely agree on naming, so we match loosely (case/space/underscore
# insensitive) rather than forcing the user to reformat their file.
ALIASES = {
    "from_table": ["from_table", "table_from", "table1", "parent_table", "left_table", "table_a", "from", "source_table", "many_table", "fact_table"],
    "from_column": ["from_column", "column_from", "column1", "parent_column", "parent_key", "left_column", "column_a", "field_a", "field1", "from_field", "from_key", "foreign_key", "fk_column", "source_column"],
    "to_table": ["to_table", "table_to", "table2", "child_table", "right_table", "table_b", "to", "target_table", "one_table", "lookup_table", "dimension_table"],
    "to_column": ["to_column", "column_to", "column2", "child_column", "child_key", "right_column", "column_b", "field_b", "field2", "to_field", "to_key", "referenced_column", "pk_column", "target_column"],
    "join_type": ["join_type", "join", "jointype", "type"],
    "cardinality": ["cardinality", "relationship_type", "rel_type", "relationship"],
    "description": ["description", "desc", "notes", "comment", "description_data_check"],
}

VALID_JOIN_TYPES = {"inner", "left", "right", "full", "left outer", "right outer", "full outer"}
JOIN_TYPE_NORMALIZE = {
    "left outer": "left", "right outer": "right", "full outer": "full",
    "outer": "full", "inner join": "inner", "left join": "left",
    "right join": "right", "full join": "full",
}


from sheet_finder import normalize_key  # noqa: E402  (brackets dropped: "From Table (many)" -> from_table)


def find_column(columns_normalized, aliases):
    for alias in aliases:
        if alias in columns_normalized:
            return columns_normalized[alias]
    return None


def load_table(path, sheet=None):
    if path.lower().endswith((".xlsx", ".xls")):
        return pd.read_excel(path, sheet_name=sheet if sheet else 0)
    return pd.read_csv(path)


def parse_erd_dataframe(df):
    """Core parsing logic, importable for run_build.py. Returns the result
    dict, or raises ValueError with a message naming what went wrong."""
    columns_normalized = {normalize_key(c): c for c in df.columns}

    resolved = {}
    missing = []
    for canonical, aliases in ALIASES.items():
        col = find_column(columns_normalized, aliases)
        if col is None and canonical not in ("join_type", "cardinality", "description"):
            missing.append(canonical)
        resolved[canonical] = col

    if missing:
        raise ValueError(
            f"could not find columns for: {missing}. Actual columns in file: {list(df.columns)}. "
            "Either rename columns in the ERD file, or add the real header names to the "
            "ALIASES dict in parse_erd.py and re-run."
        )

    relationships = []
    tables = set()
    for _, row in df.iterrows():
        from_table = str(row[resolved["from_table"]]).strip()
        to_table = str(row[resolved["to_table"]]).strip()
        if not from_table or from_table == "nan" or not to_table or to_table == "nan":
            continue  # skip blank rows

        join_type_raw = str(row[resolved["join_type"]]).strip().lower() if resolved["join_type"] and pd.notna(row[resolved["join_type"]]) else "inner"
        join_type = JOIN_TYPE_NORMALIZE.get(join_type_raw, join_type_raw)
        if join_type not in {"inner", "left", "right", "full"}:
            print(f"WARNING: unrecognized join_type '{join_type_raw}' for {from_table}->{to_table}, defaulting to 'inner'", file=sys.stderr)
            join_type = "inner"

        rel = {
            "from_table": from_table,
            "from_column": str(row[resolved["from_column"]]).strip(),
            "to_table": to_table,
            "to_column": str(row[resolved["to_column"]]).strip(),
            "join_type": join_type,
            "cardinality": str(row[resolved["cardinality"]]).strip() if resolved["cardinality"] and pd.notna(row[resolved["cardinality"]]) else None,
            "description": str(row[resolved["description"]]).strip() if resolved["description"] and pd.notna(row[resolved["description"]]) else None,
        }
        relationships.append(rel)
        tables.add(from_table)
        tables.add(to_table)

    if not relationships:
        raise ValueError("no valid relationship rows found in ERD file.")

    return {"tables": sorted(tables), "relationships": relationships}


def parse_erd_file(path, sheet=None):
    """Finds the relationships table on whichever sheet / header row has one
    (an ERD sheet inside tablelist.xlsx works too)."""
    required = ["from_table", "from_column", "to_table", "to_column"]
    df, _sheet, _cols = locate_table(path, ALIASES, required=required, sheet=sheet,
                                     prefer_sheet_words=("relation", "erd", "join"))
    return parse_erd_dataframe(df)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("erd_file")
    ap.add_argument("--sheet", default=None, help="Sheet name, if the ERD is a specific tab in a multi-sheet workbook")
    ap.add_argument("-o", "--output", default="erd.json")
    args = ap.parse_args()

    try:
        result = parse_erd_file(args.erd_file, args.sheet)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)

    with open(args.output, "w") as f:
        json.dump(result, f, indent=2)

    print(f"Parsed {len(result['relationships'])} relationship(s) across {len(result['tables'])} table(s): {result['tables']}")
    print(f"Written to {args.output}")


if __name__ == "__main__":
    main()
