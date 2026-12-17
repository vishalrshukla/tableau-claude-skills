#!/usr/bin/env python3
"""
Look at a project folder and report which inputs it has, so the skill can
decide what it can build and what to ask. Nothing project-specific is
assumed: files are recognised by name patterns and, for spreadsheets, by
what their sheets contain.

    .env          -> connection (required)
    tablelist.*   -> which tables (required)
    ERD.*         -> joins (needed for 2+ tables). A relationships sheet inside
                     tablelist.* or the data dictionary also counts. A PDF or
                     image ERD has to be transcribed to erd.json by reading it.
    BRD / requirements document -> business context and KPI wording
    KPI dictionary (or a KPI sheet in another workbook) -> KPI formulas
    data dictionary -> column descriptions and business names

Usage:
    python discover_inputs.py --folder <path> [-o inputs.json]
"""
import argparse
import json
import os
import re
import sys

from sheet_finder import locate_table

STRUCTURED = {".csv", ".xlsx", ".xlsm", ".xls"}
VISUAL = {".pdf", ".png", ".jpg", ".jpeg", ".svg"}
DOCS = {".docx", ".pdf", ".md", ".txt"}
OUTPUT_EXTS = {".tds", ".tdsx", ".hyper", ".twb", ".twbx", ".json", ".yaml", ".yml", ".sql", ".html", ".log"}

ERD_REL_ALIASES = {
    "from_table": ["from_table", "table_from", "parent_table", "left_table", "from", "source_table", "many_table"],
    "from_column": ["from_column", "column_from", "parent_column", "left_column", "from_field", "foreign_key"],
    "to_table": ["to_table", "table_to", "child_table", "right_table", "to", "target_table", "one_table"],
    "to_column": ["to_column", "column_to", "child_column", "right_column", "to_field", "referenced_column"],
}
KPI_ALIASES = {
    "name": ["kpi", "kpi_name", "metric", "metric_name", "measure", "name"],
    "logic": ["formula", "formula_logic", "logic", "calculation", "calculation_logic", "expression",
              "business_rule", "tableau_formula", "definition", "business_definition"],
}


def _tokens(stem):
    return set(t for t in re.split(r"[^a-z0-9]+", stem.lower()) if t)


def _has_sheet_table(path, aliases):
    try:
        locate_table(path, aliases)
        return True
    except Exception:
        return False


def discover(folder):
    folder = os.path.abspath(folder)
    names = sorted(os.listdir(folder))
    found = {"folder": folder, "env": None, "tablelist": [], "erd": [], "erd_in_workbook": [], "brd": [],
             "kpi_dictionary": [], "kpi_in_workbook": [], "data_dictionary": [], "notes": []}
    for name in names:
        path = os.path.join(folder, name)
        if os.path.isdir(path) or name.startswith("~$"):
            continue
        stem, ext = os.path.splitext(name)
        ext = ext.lower()
        low = stem.lower()
        toks = _tokens(stem)
        if name == ".env" or (ext == ".env"):
            found["env"] = found["env"] or path
            continue
        if ext in OUTPUT_EXTS:
            continue
        if ("tablelist" in low.replace("_", "").replace(" ", "").replace("-", "")) and ext in STRUCTURED | {".txt"}:
            found["tablelist"].append(path)
        elif "erd" in toks or low.startswith("erd") or "relationship" in low:
            if ext in STRUCTURED or ext in VISUAL:
                found["erd"].append({"path": path, "kind": "structured" if ext in STRUCTURED else "visual"})
        elif ("brd" in toks or "requirement" in low or "requirements" in toks) and ext in DOCS | STRUCTURED:
            found["brd"].append(path)
        elif "kpi" in low and ext in STRUCTURED:
            found["kpi_dictionary"].append(path)
        elif "dictionary" in low and ext in STRUCTURED:
            found["data_dictionary"].append(path)

    # Relationship and KPI sheets inside other workbooks
    for path in found["tablelist"] + found["data_dictionary"]:
        if path.lower().endswith(tuple(STRUCTURED - {".csv"})):
            if _has_sheet_table(path, ERD_REL_ALIASES):
                found["erd_in_workbook"].append(path)
            if _has_sheet_table(path, KPI_ALIASES):
                found["kpi_in_workbook"].append(path)
    for path in found["brd"]:
        if path.lower().endswith(tuple(STRUCTURED - {".csv"})) and _has_sheet_table(path, KPI_ALIASES):
            found["kpi_in_workbook"].append(path)

    # What can be built, and what needs a human
    if not found["env"]:
        found["notes"].append("MISSING: .env (connection). Required.")
    if not found["tablelist"]:
        found["notes"].append("MISSING: tablelist.* (which tables). Required.")
    elif len(found["tablelist"]) > 1:
        found["notes"].append(f"AMBIGUOUS: several table lists {found['tablelist']}; ask which one.")
    structured_erd = [e["path"] for e in found["erd"] if e["kind"] == "structured"]
    visual_erd = [e["path"] for e in found["erd"] if e["kind"] == "visual"]
    if structured_erd:
        found["erd_source"] = structured_erd[0]
    elif found["erd_in_workbook"]:
        found["erd_source"] = found["erd_in_workbook"][0]
        found["notes"].append(f"ERD: using the relationships sheet in {os.path.basename(found['erd_source'])}"
                              + (f" (a diagram {', '.join(os.path.basename(v) for v in visual_erd)} is also there; "
                                 "check they agree)" if visual_erd else ""))
    elif visual_erd:
        found["erd_source"] = visual_erd[0]
        found["notes"].append(f"ERD is a diagram ({os.path.basename(visual_erd[0])}): read it and write erd.json "
                              "(references/erd-format.md), then pass --erd-json.")
    else:
        found["erd_source"] = None
        found["notes"].append("No ERD found: fine for one table; 2+ tables need one.")
    kpi_sources = found["kpi_dictionary"] + found["kpi_in_workbook"]
    found["kpi_source"] = kpi_sources[0] if kpi_sources else None
    if kpi_sources:
        found["notes"].append(f"KPIs: KPI table found in {', '.join(os.path.basename(k) for k in kpi_sources)}")
    if found["brd"]:
        found["notes"].append(f"BRD: {', '.join(os.path.basename(b) for b in found['brd'])}"
                              + ("" if kpi_sources else " (no KPI table: KPIs must be read from the BRD text)"))
    if not kpi_sources and not found["brd"]:
        found["notes"].append("No BRD or KPI file: the semantic layer will have fields and counts only; "
                              "ask whether KPI definitions exist.")
    return found


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--folder", required=True)
    ap.add_argument("-o", "--output", help="write the result as JSON here")
    args = ap.parse_args()
    result = discover(args.folder)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            json.dump(result, f, indent=2)
    show = lambda p: os.path.basename(p) if p else "-"  # noqa: E731
    print(f"Folder: {result['folder']}")
    print(f"  .env           : {show(result['env'])}")
    print(f"  table list     : {', '.join(map(show, result['tablelist'])) or '-'}")
    print(f"  ERD            : {show(result.get('erd_source'))}")
    print(f"  BRD            : {', '.join(map(show, result['brd'])) or '-'}")
    print(f"  KPI table      : {show(result.get('kpi_source'))}")
    print(f"  data dictionary: {', '.join(map(show, result['data_dictionary'])) or '-'}")
    for n in result["notes"]:
        print(f"  - {n}")
    if not result["env"] or not result["tablelist"]:
        sys.exit(2)


if __name__ == "__main__":
    main()
