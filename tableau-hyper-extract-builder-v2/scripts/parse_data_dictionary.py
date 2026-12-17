#!/usr/bin/env python3
"""
Parse data_dictionary.* -- documents existing columns and defines new
(calculated) ones.

A row with a non-blank formula/logic value defines a NEW column that must be
computed and added to the extract; a row without one just documents an
existing column (its description flows straight into the build log -- no
derivation needed). Every raw source column passes through regardless of
whether it's listed here; this file never filters/drops columns (see
references/data-dictionary-format.md).

Formulas are plain-English / free-form on purpose -- this script only loads
and normalizes the file. Translating each new-column row's formula into an
executable step is a separate, judgment-driven step: Claude reads the output
of this script and hand-authors derived_columns.json (see
apply_derived_columns.py), the same hand-off pattern used for PDF/image ERDs.

Usage:
    python parse_data_dictionary.py data_dictionary.csv -o data_dictionary.json
"""
import argparse
import json
import sys
import pandas as pd

from sheet_finder import locate_table, normalize_key  # noqa: F401

ALIASES = {
    "table_name": ["table", "table_name", "tablename"],
    "column_name": ["column", "column_name", "field", "field_name"],
    "description": ["description", "definition", "desc", "meaning"],
    "formula": ["formula", "logic", "calculation", "expression", "derivation"],
    "grain": ["grain", "granularity", "level", "aggregation_level"],
    "business_name": ["business_name", "display_name", "caption", "friendly_name", "label"],
    "data_type": ["data_type", "datatype", "type", "column_type"],
    "key": ["key", "key_type", "pk_fk", "constraint"],
    "references": ["references", "foreign_key_to", "fk_reference", "refers_to"],
}


def find_column(columns_normalized, aliases):
    for alias in aliases:
        if alias in columns_normalized:
            return columns_normalized[alias]
    return None


def load_table(path, sheet=None):
    if path.lower().endswith((".xlsx", ".xls")):
        return pd.read_excel(path, sheet_name=sheet if sheet else 0)
    return pd.read_csv(path)


def _cell(row, col):
    if col is None or pd.isna(row[col]):
        return None
    val = str(row[col]).strip()
    return val if val else None


def parse_data_dictionary_dataframe(df):
    columns_normalized = {normalize_key(c): c for c in df.columns}

    resolved = {}
    missing = []
    for canonical, aliases in ALIASES.items():
        col = find_column(columns_normalized, aliases)
        if col is None and canonical in ("table_name", "column_name"):
            missing.append(canonical)
        resolved[canonical] = col

    if missing:
        raise ValueError(
            f"could not find columns for: {missing}. Actual columns in file: {list(df.columns)}. "
            "Either rename columns in the data dictionary, or add the real header names to the "
            "ALIASES dict in parse_data_dictionary.py and re-run."
        )

    rows = []
    for _, row in df.iterrows():
        table = _cell(row, resolved["table_name"])
        column = _cell(row, resolved["column_name"])
        if not table or not column:
            continue  # skip blank rows
        formula = _cell(row, resolved["formula"])
        rows.append({
            "table": table,
            "column": column,
            "description": _cell(row, resolved["description"]),
            "formula": formula,
            "grain": _cell(row, resolved["grain"]),
            "business_name": _cell(row, resolved["business_name"]),
            "data_type": _cell(row, resolved["data_type"]),
            "key": _cell(row, resolved["key"]),
            "references": _cell(row, resolved["references"]),
            "is_new": formula is not None,
        })

    if not rows:
        raise ValueError("no valid rows found in data dictionary file.")

    return rows


def parse_data_dictionary_file(path, sheet=None):
    """Finds the column-level table on whichever sheet / header row has table + column headers."""
    df, _sheet, _cols = locate_table(path, ALIASES, required=["table_name", "column_name"], sheet=sheet,
                                     prefer_sheet_words=("dictionary", "column", "field"))
    return parse_data_dictionary_dataframe(df)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("data_dictionary_file")
    ap.add_argument("--sheet", default=None)
    ap.add_argument("-o", "--output", default="data_dictionary.json")
    args = ap.parse_args()

    try:
        rows = parse_data_dictionary_file(args.data_dictionary_file, args.sheet)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)

    with open(args.output, "w") as f:
        json.dump(rows, f, indent=2)

    new_count = sum(1 for r in rows if r["is_new"])
    print(f"Parsed {len(rows)} row(s): {len(rows) - new_count} existing-column docs, {new_count} new-column definitions")
    print(f"Written to {args.output}")


if __name__ == "__main__":
    main()
