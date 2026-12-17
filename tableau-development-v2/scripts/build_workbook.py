#!/usr/bin/env python3
"""Task 2: build a Tableau workbook (.twbx) from a data source and the user's KPI / analysis selection.

Usage:
    python build_workbook.py --datasource ds.tdsx --selection kpi_selection.json
    python build_workbook.py --datasource ds.tdsx --selection ds_KPI_Catalog.md
    python build_workbook.py --datasource ds.tdsx --kpis K01,K03 --dimensions category_name,abc_class \\
                             --trend as_of_date:month
    python build_workbook.py --datasource ds.tdsx --kpis all --dimensions recommended --trend recommended

Writes <name>.twbx (the workbook, with the data source and any packaged extract/CSVs inside) and
<name>_build_report.md. The workbook is validated before it is written; a workbook that fails
validation is not delivered.
"""
import argparse
import json
import os
import sys
import zipfile

sys.dont_write_bytecode = True

from analyze import build_catalog
from common import setup_console
from selection import SelectionError, load_selection_file, resolve_plan, selection_from_cli
from tds_reader import DataSourceError, load_datasource
from twb_builder import BuildError, build_workbook
from validate_twb import validate

DB_CLASSES = {"postgres", "oracle", "sqlserver", "mysql", "redshift", "snowflake", "bigquery", "sqlproxy"}


def cli_filters(model, text):
    out = []
    for ref in [t.strip() for t in text.split(",") if t.strip()]:
        f = model.find_field(ref) or next((x for x in model.fields if x.display.lower() == ref.lower()), None)
        if f is None:
            raise SelectionError(f"filter field '{ref}' is not in the data source")
        out.append({"field": f.name, "name": f.display.replace("_", " ").capitalize(),
                    "kind": "date" if f.datatype in ("date", "datetime") else "categorical", "snapshot": False})
    return out


def find_catalog(ds_path, explicit):
    if explicit:
        with open(explicit, encoding="utf-8") as fh:
            return json.load(fh), explicit
    stem = os.path.splitext(os.path.basename(ds_path))[0]
    cand = os.path.join(os.path.dirname(os.path.abspath(ds_path)), f"{stem}_kpi_catalog.json")
    if os.path.isfile(cand):
        with open(cand, encoding="utf-8") as fh:
            return json.load(fh), cand
    return None, None


def write_report(path, model, plan, sheets, skipped, result, out_name, catalog_note):
    cls = {c.get("class") for c in model.connections}
    lines = [f"# Workbook build report: {model.name}", "",
             f"- Workbook: `{out_name}`",
             f"- Data source: `{os.path.basename(model.path)}` ({', '.join(model.tables) or 'no tables listed'})",
             f"- Worksheets built: **{len(sheets)}**",
             "- Format: Tableau workbook format 18.1 (opens in Tableau 2018.1 and later)",
             f"- Validation: {'PASS' if result['ok'] else 'FAIL'} "
             f"({'official schema + cross-reference checks' if result['schema_checked'] else 'cross-reference checks only'})",
             f"- {catalog_note}", "", "## Worksheets", "",
             "| # | Worksheet | KPI | Analysis | Chart |", "|---|---|---|---|---|"]
    for i, s in enumerate(sheets, 1):
        lines.append(f"| {i} | {s['name']} | {s['kpi']} | {s['analysis']} | {s['chart']} |")
    notes = list(plan["warnings"]) + [s["reason"] for s in skipped] + model.warnings + result["warnings"]
    if notes:
        lines += ["", "## Notes", ""] + [f"- {n}" for n in notes]
    lines += ["", "## Opening the workbook", ""]
    if cls & DB_CLASSES:
        lines.append("- This data source connects live to a database. Tableau asks for the database password when the "
                     "workbook opens; no password is stored in the file. The sheets fill in once you sign in.")
    if model.is_extract:
        lines.append("- The extract is bundled inside the `.twbx`, so the workbook opens without a database connection.")
    lines.append("- Every worksheet uses fields the data source already defines; nothing is added to it.")
    if any(k["kpi"]["origin"] == "calculated_field" for k in plan["kpis"]):
        lines.append("- KPI calculated fields are embedded from the data source. If one shows a red exclamation mark in "
                     "Tableau, fix its formula in the data source and rebuild.")
    if len(model.tables) > 1:
        lines.append("- The joined data source may show Tableau's join/migration notice on its data-source page; the "
                     "sheets still work (see the data-source skill's notes).")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def run_brd(args, model, catalog):
    """--brd-dashboards: the BRD's dashboards from the semantic plan next to the data source."""
    from brd_dashboards import build_brd_workbook
    from analyze import discover_sidecars
    plan_path = next((p for p in discover_sidecars(model.path) if p.endswith("semantic_plan.json")), None)
    if not plan_path:
        raise SelectionError("--brd-dashboards needs the semantic_plan.json that tableau-hyper-extract-builder-v2 "
                             "writes next to the data source")
    with open(plan_path, encoding="utf-8-sig") as fh:
        plan = json.load(fh)
    dashboards = plan.get("dashboards") or []
    if not dashboards:
        raise SelectionError("the semantic plan lists no dashboards; add the BRD's dashboards to semantic_config.json")
    filters = [] if (args.filters or "").strip().lower() == "none" else (
        cli_filters(model, args.filters) if args.filters else catalog.get("filters", []))
    date_field = next((d.get("time_field") for d in plan.get("datasets", []) if d.get("time_field")
                       and model.find_field(d["time_field"]) is not None), None)
    xml, sheets, notes = build_brd_workbook(model, catalog, dashboards, filters, date_field)
    result = validate(xml.encode("utf-8"))
    if not result["ok"]:
        for e in result["errors"]:
            print("VALIDATION ERROR:", e, file=sys.stderr)
        if not args.no_validate:
            print("The workbook was NOT written because it failed validation.", file=sys.stderr)
            sys.exit(3)
    out_dir = os.path.dirname(os.path.abspath(args.datasource))
    stem = os.path.splitext(os.path.basename(args.datasource))[0]
    out = os.path.abspath(args.output) if args.output else os.path.join(out_dir, f"{stem}_Dashboards.twbx")
    twb_name = os.path.splitext(os.path.basename(out))[0] + ".twb"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(twb_name, xml)
        seen = {twb_name}
        for extra in model.extras:
            if extra.arcname not in seen:
                seen.add(extra.arcname)
                extra.write_to(z)
    if args.keep_twb:
        with open(os.path.splitext(out)[0] + ".twb", "w", encoding="utf-8", newline="") as fh:
            fh.write(xml)
    dash = [s for s in sheets if s["kind"] == "dashboard"]
    report = os.path.splitext(out)[0] + "_build_report.md"
    lines = [f"# BRD dashboards: {model.name}", "", f"- Workbook: `{os.path.basename(out)}`",
             f"- Dashboards: **{len(dash)}**; worksheets: **{len(sheets) - len(dash)}**",
             f"- Validation: {'PASS' if result['ok'] else 'FAIL'}", "", "## Dashboards", ""]
    lines += [f"- {s['name']}" for s in dash]
    if notes:
        lines += ["", "## Not shown yet (from the BRD), and why", ""] + [f"- {n}" for n in notes]
    with open(report, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    print(f"Wrote {out}")
    print(f"  {len(dash)} dashboard(s), {len(sheets) - len(dash)} worksheets; validation "
          f"{'PASS' if result['ok'] else 'FAIL (--no-validate)'}"
          f"{' (official schema checked)' if result['schema_checked'] else ''}")
    print(f"  report: {report}")
    for n in notes:
        print("  not shown:", n)


def main():
    setup_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--datasource", required=True, help=".tds or .tdsx built by the data-source skill")
    ap.add_argument("--catalog", help="the *_kpi_catalog.json from build_catalog.py (found automatically if next to the data source)")
    ap.add_argument("--selection", help="kpi_selection.json from the catalog page, or the Markdown catalog with boxes ticked")
    ap.add_argument("--kpis", help="comma-separated KPI ids, or 'all'")
    ap.add_argument("--dimensions", help="comma-separated dimension fields, or 'recommended' / 'all'")
    ap.add_argument("--trend", action="append", help="date field and grain, e.g. as_of_date:month (repeatable), or 'recommended'")
    ap.add_argument("--no-card", action="store_true", help="skip the KPI card worksheets")
    ap.add_argument("--no-comparison", action="store_true", help="skip comparison worksheets")
    ap.add_argument("--no-trend", action="store_true", help="skip trend worksheets")
    ap.add_argument("-o", "--output", help="output .twbx path (default: <data source name>_Workbook.twbx next to the data source)")
    ap.add_argument("--keep-twb", action="store_true", help="also write the loose .twb next to the .twbx (handy for inspection)")
    ap.add_argument("--no-validate", action="store_true", help="write the workbook even if validation fails (not recommended)")
    ap.add_argument("--dashboard", nargs="?", const="", default=None, metavar="TITLE",
                    help="also assemble a dashboard: KPI cards on top, then one trend and one comparison per KPI")
    ap.add_argument("--filters", help="dashboard filters: comma-separated fields, or 'none' (default: the filters "
                    "the semantic plan / BRD lists for this data source)")
    ap.add_argument("--brd-dashboards", action="store_true",
                    help="build the dashboards the BRD defines (the semantic plan's 'dashboards'), one Tableau dashboard "
                    "each, with only the KPIs and visuals the BRD lists. Use it on the KPI summary data source.")
    ap.add_argument("--dashboard-subtitle", default="", help="short note under the dashboard title (e.g. the date basis)")
    ap.add_argument("--kpi-info", action="append", help="extra KPI document (calcs.json / kpis.json) if not next to the data source")
    args = ap.parse_args()

    try:
        model = load_datasource(args.datasource)
        catalog, cat_path = find_catalog(args.datasource, args.catalog)
        if catalog is None:
            catalog = build_catalog(model, args.kpi_info)
            catalog_note = "Catalog: rebuilt from the data source (no saved catalog found)"
        else:
            if catalog["datasource"]["fingerprint"] != model.fingerprint:
                raise SelectionError(
                    f"the saved catalog ({os.path.basename(cat_path)}) was made from a different version of the data "
                    "source. Re-run build_catalog.py and select again, so the KPI ids match.")
            catalog_note = f"Catalog: {os.path.basename(cat_path)}"

        if args.brd_dashboards:
            run_brd(args, model, catalog)
            return
        if args.selection:
            sel = load_selection_file(args.selection)
        elif args.kpis:
            sel = selection_from_cli(catalog, args.kpis, args.dimensions, args.trend,
                                     args.no_card, args.no_comparison, args.no_trend)
        else:
            raise SelectionError("nothing selected. Pass --selection <file>, or --kpis (with --dimensions / --trend).")
        plan = resolve_plan(catalog, sel)
        if args.dashboard is not None:
            title = args.dashboard or f"{model.name or 'KPI'} dashboard"
            plan["dashboard"] = {"name": title[:60], "title": title, "subtitle": args.dashboard_subtitle}
        if args.filters:
            plan["filters"] = [] if args.filters.strip().lower() == "none" else cli_filters(model, args.filters)
        xml, sheets, skipped = build_workbook(model, plan)
    except (DataSourceError, SelectionError, BuildError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(2)

    result = validate(xml.encode("utf-8"))
    for w in result["warnings"]:
        print("warning:", w)
    if not result["ok"]:
        for e in result["errors"]:
            print("VALIDATION ERROR:", e, file=sys.stderr)
        if not args.no_validate:
            print("The workbook was NOT written because it failed validation.", file=sys.stderr)
            sys.exit(3)

    out_dir = os.path.dirname(os.path.abspath(args.datasource))
    stem = os.path.splitext(os.path.basename(args.datasource))[0]
    out = os.path.abspath(args.output) if args.output else os.path.join(out_dir, f"{plan['name'] or stem + '_Workbook'}.twbx")
    twb_name = os.path.splitext(os.path.basename(out))[0] + ".twb"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(twb_name, xml)
        seen = {twb_name}
        for extra in model.extras:
            if extra.arcname in seen:
                continue
            seen.add(extra.arcname)
            extra.write_to(z)
    if args.keep_twb:
        with open(os.path.splitext(out)[0] + ".twb", "w", encoding="utf-8", newline="") as fh:
            fh.write(xml)
    report = os.path.splitext(out)[0] + "_build_report.md"
    write_report(report, model, plan, sheets, skipped, result, os.path.basename(out), catalog_note)

    print(f"Wrote {out}")
    n_dash = sum(1 for s in sheets if s["analysis"] == "Dashboard")
    print(f"  {len(sheets) - n_dash} worksheets{' + 1 dashboard' if n_dash else ''} for {len(plan['kpis'])} KPI(s); validation "
          f"{'PASS' if result['ok'] else 'FAIL (--no-validate)'}"
          f"{' (official schema checked)' if result['schema_checked'] else ''}")
    print(f"  report: {report}")
    for w in plan["warnings"] + [s["reason"] for s in skipped]:
        print("  note:", w)


if __name__ == "__main__":
    main()
