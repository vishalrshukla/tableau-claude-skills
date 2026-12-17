#!/usr/bin/env python3
"""
Read a KPI dictionary (CSV or Excel) into kpis.json.

Headers are matched by common names (case/space/punctuation-insensitive), so
"KPI ID / KPI / Formula / Logic / Definition / Required Fields / Grain" and
similar layouts work without reformatting. See references/kpi-input-formats.md
for the recognized aliases. For an Excel workbook with several sheets, the
first sheet that looks like a KPI list is used unless --sheet is given.

Usage:
    python parse_kpis.py <kpi_file.xlsx|.csv> [--sheet "KPI Dictionary"] -o kpis.json
"""
import argparse
import csv
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from kpi_common import detect_kpi_table


def read_rows(path, sheet=None):
    """Yield (sheet_name, rows) for each candidate sheet."""
    lower = path.lower()
    if lower.endswith(".csv"):
        with open(path, newline="", encoding="utf-8-sig") as f:
            yield os.path.basename(path), list(csv.reader(f))
    elif lower.endswith((".xlsx", ".xlsm")):
        import openpyxl
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
        try:
            if sheet and sheet not in wb.sheetnames:
                raise SystemExit(f"Sheet '{sheet}' not found. Sheets: {wb.sheetnames}")
            names = [sheet] if sheet else sorted(wb.sheetnames, key=lambda n: "kpi" not in n.lower())
            for n in names:
                yield n, [list(r) for r in wb[n].iter_rows(values_only=True)]
        finally:
            wb.close()
    else:
        raise SystemExit(f"Unsupported KPI file type: {path} (use .csv or .xlsx; for Word/PDF use extract_brd.py)")


def load_kpis(path, sheet=None):
    found = None
    for name, rows in read_rows(path, sheet):
        kpis = detect_kpi_table(rows)
        if kpis:
            found = (name, kpis)
            break
    if found:
        return found
    raise SystemExit("No KPI table found: need a header row with a KPI/metric name column and a "
                     "formula/logic (or definition) column. See references/kpi-input-formats.md.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("kpi_file")
    ap.add_argument("--sheet")
    ap.add_argument("-o", "--output", required=True)
    args = ap.parse_args()

    sheet_name, kpis = load_kpis(args.kpi_file, args.sheet)
    doc = {"source": f"{os.path.basename(args.kpi_file)} [{sheet_name}]", "kpis": kpis}
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=2)
    with_formula = sum(1 for k in kpis if k["formula_raw"] or k["tableau_formula"])
    print(f"Read {len(kpis)} KPIs ({with_formula} with a formula) from {doc['source']} -> {args.output}")


if __name__ == "__main__":
    main()
