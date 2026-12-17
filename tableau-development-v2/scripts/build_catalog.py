#!/usr/bin/env python3
"""Task 1: read a Tableau data source (.tds / .tdsx) and produce the KPI and analysis catalog.

Writes, next to the data source (or into --out-dir):
    <name>_KPI_Catalog.html   interactive page: tick KPIs, dimensions, date fields; download the selection
    <name>_KPI_Catalog.md     the same as a checklist you can tick in any editor
    <name>_kpi_catalog.json   the machine-readable catalog build_workbook.py reads

Usage:
    python build_catalog.py --datasource Inventory.tdsx
    python build_catalog.py --datasource Inventory.tdsx --out-dir out --open
    python build_catalog.py --datasource Inventory.tdsx --include-base-measures
"""
import argparse
import json
import os
import sys
import webbrowser

sys.dont_write_bytecode = True

from analyze import build_catalog
from common import setup_console
from render_catalog import render_html, render_md
from tds_reader import DataSourceError, load_datasource


def main():
    setup_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--datasource", required=True, help=".tds or .tdsx built by the data-source skill")
    ap.add_argument("--out-dir", help="where to write the catalog (default: the data source's folder)")
    ap.add_argument("--kpi-info", action="append", help="KPI document to enrich definitions (calcs.json / kpis.json); "
                    "found automatically when next to the data source")
    ap.add_argument("--include-base-measures", action="store_true",
                    help="also list plain numeric measures as KPIs (done automatically when the data source has no KPI fields)")
    ap.add_argument("--open", action="store_true", help="open the HTML page in the default browser")
    args = ap.parse_args()

    try:
        model = load_datasource(args.datasource)
    except DataSourceError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(2)
    catalog = build_catalog(model, args.kpi_info, args.include_base_measures)

    out_dir = os.path.abspath(args.out_dir or os.path.dirname(os.path.abspath(args.datasource)))
    os.makedirs(out_dir, exist_ok=True)
    stem = os.path.splitext(os.path.basename(args.datasource))[0]
    paths = {
        "html": os.path.join(out_dir, f"{stem}_KPI_Catalog.html"),
        "md": os.path.join(out_dir, f"{stem}_KPI_Catalog.md"),
        "json": os.path.join(out_dir, f"{stem}_kpi_catalog.json"),
    }
    with open(paths["json"], "w", encoding="utf-8") as fh:
        json.dump(catalog, fh, indent=1, ensure_ascii=False)
    with open(paths["html"], "w", encoding="utf-8") as fh:
        fh.write(render_html(catalog))
    with open(paths["md"], "w", encoding="utf-8") as fh:
        fh.write(render_md(catalog, os.path.basename(paths["html"])))

    n_def = sum(1 for k in catalog["kpis"] if k["origin"] == "calculated_field")
    print(f"Data source: {catalog['datasource']['name']} ({catalog['datasource']['field_count']} fields, "
          f"{len(catalog['datasource']['tables'])} tables)")
    print(f"  {len(catalog['kpis'])} KPIs ({n_def} defined KPI fields, {len(catalog['kpis']) - n_def} base measures), "
          f"{len(catalog['dimensions'])} dimensions, {len(catalog['dates'])} date fields")
    for w in catalog["warnings"]:
        print("  note:", w)
    for k, p in paths.items():
        print(f"  wrote {p}")
    if args.open:
        webbrowser.open("file:///" + paths["html"].replace("\\", "/"))


if __name__ == "__main__":
    main()
