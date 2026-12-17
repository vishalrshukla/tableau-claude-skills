"""
Shared helpers for the v2 KPI scripts: header aliases for KPI dictionaries,
schema loading (from a .hyper.schema.json or a .tds), join order, and stable
names for generated calculated fields. Nothing here touches the v1 scripts.
"""
import hashlib
import json
import os
import re
import xml.etree.ElementTree as ET


def norm(s):
    return re.sub(r"[^a-z0-9]", "", str(s).lower())


# ---------- KPI dictionary headers ----------

KPI_HEADER_ALIASES = {
    "id": ["kpiid", "id", "kpicode", "code", "metricid", "reqid", "requirementid"],
    "name": ["kpi", "kpiname", "name", "metric", "metricname", "measure", "measurename",
             "calculatedfield", "calculatedfieldname", "fieldname"],
    "formula_raw": ["formulalogic", "formula", "logic", "calculation", "calc", "expression",
                    "calculationlogic", "businessrule", "rule", "howcalculated"],
    "definition": ["definition", "description", "businessdefinition", "meaning", "purpose"],
    "required_fields": ["requiredfields", "fields", "sourcefields", "columns", "dependencies",
                        "inputs", "inputfields", "datafields", "requireddata"],
    "grain": ["grain", "granularity", "level", "aggregationlevel", "reportinglevel"],
    "tableau_formula": ["tableauformula", "tableaucalculation", "tableaucalc", "tableaucalculatedfield"],
    "source_ref": ["section", "brdsection", "source", "sourceref"],
    # v2: optional columns carried into the semantic layer and the artifact pages
    "group": ["theme", "group", "category", "kpigroup", "kpicategory", "area", "subjectarea", "domain"],
    "unit": ["unit", "units", "uom", "unitofmeasure", "format"],
    "target": ["target", "proposedtarget", "goal", "threshold", "benchmark"],
    "direction": ["direction", "desireddirection", "polarity", "betterwhen", "goodwhen"],
    "frequency": ["frequency", "frequencygrain", "refresh", "cadence"],
    "baseline": ["baseline", "currentvalue", "baselinevalue"],
}
_ALIAS_TO_CANON = {a: canon for canon, aliases in KPI_HEADER_ALIASES.items() for a in aliases}


def split_fields(value):
    if value is None:
        return []
    return [p.strip() for p in re.split(r"[,;\n]|\band\b", str(value)) if p.strip()]


def detect_kpi_table(rows, max_header_scan=15):
    """
    rows: list of lists of cell values. Finds a header row that maps to KPI
    fields (needs a name column plus a formula/definition column) and returns
    a list of KPI dicts, or None if the table doesn't look like a KPI list.
    """
    for hi, row in enumerate(rows[:max_header_scan]):
        canon = {}
        for ci, cell in enumerate(row):
            c = _ALIAS_TO_CANON.get(norm(cell)) if cell is not None else None
            if c and c not in canon:
                canon[c] = ci
        if "name" in canon and ({"formula_raw", "tableau_formula", "definition"} & canon.keys()):
            break
    else:
        return None

    kpis = []
    for row in rows[hi + 1:]:
        def cell(key):
            ci = canon.get(key)
            if ci is None or ci >= len(row) or row[ci] is None:
                return None
            v = str(row[ci]).strip()
            return v or None

        name = cell("name")
        if not name:
            continue
        kpis.append({
            "id": cell("id"),
            "name": name,
            "formula_raw": cell("formula_raw"),
            "tableau_formula": cell("tableau_formula"),
            "definition": cell("definition"),
            "required_fields": split_fields(cell("required_fields")),
            "grain": cell("grain"),
            "source_ref": cell("source_ref"),
            **{k: cell(k) for k in ("group", "unit", "target", "direction", "frequency", "baseline") if cell(k)},
        })
    return kpis or None


def internal_name(key):
    """Stable Tableau-style internal name so re-running never renames a field."""
    n = int(hashlib.sha1(str(key).encode("utf-8")).hexdigest(), 16) % (10 ** 16)
    return f"Calculation_{n:016d}"


# ---------- schema (data source fields) ----------

DATE_TYPES = ("date", "datetime")


class Schema:
    """Fields available in the data source, keyed by normalized name."""

    def __init__(self):
        self.fields = {}       # norm(name/caption) -> {name, caption, dtype, tables:[...]}
        self.tables = {}       # table -> [column names]
        self.has_table_info = False

    def _add(self, name, caption, dtype, table):
        entry = None
        for key in {norm(name), norm(caption or name)}:
            entry = self.fields.get(key) or entry
        if entry is None:
            entry = {"name": name, "caption": caption or name, "dtype": dtype, "tables": []}
        if table and table not in entry["tables"]:
            entry["tables"].append(table)
        for key in {norm(name), norm(caption or name)}:
            self.fields.setdefault(key, entry)

    def lookup(self, ident):
        ident = str(ident).strip()
        if "." in ident and not ident.startswith("["):
            ident = ident.split(".")[-1]
        return self.fields.get(norm(ident))

    @classmethod
    def from_hyper_schema(cls, path, order=None):
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        s = cls()
        s.has_table_info = True
        tables = list(data.keys())
        if order:
            tables = [t for t in order if t in data] + [t for t in tables if t not in order]
        for t in tables:
            s.tables[t] = [c["name"] for c in data[t]["columns"]]
            for c in data[t]["columns"]:
                s._add(c["name"], c.get("original_name"), c["tableau_datatype"], t)
        return s

    @classmethod
    def from_tds(cls, path):
        root = ET.parse(path).getroot()
        s = cls()
        for col in root.findall("column"):
            if col.find("calculation") is not None or col.get("datatype") == "table":
                continue
            name = col.get("name", "").strip("[]")
            if name:
                s._add(name, col.get("caption"), col.get("datatype", "string"), None)
        return s


def load_schema(path, erd_path=None):
    order = join_order(json.load(open(erd_path, encoding="utf-8"))) if erd_path else None
    if path.lower().endswith(".tds"):
        return Schema.from_tds(path)
    return Schema.from_hyper_schema(path, order)


def join_order(erd):
    """Table order that mirrors how build_tds.py grows its join tree."""
    rels = list(erd.get("relationships", []))
    if not rels:
        return list(erd.get("tables", []))
    order = [rels[0]["from_table"], rels[0]["to_table"]]
    remaining = rels[1:]
    progressed = True
    while remaining and progressed:
        progressed = False
        for i, r in enumerate(remaining):
            if r["from_table"] in order and r["to_table"] not in order:
                order.append(r["to_table"])
            elif r["to_table"] in order and r["from_table"] not in order:
                order.append(r["from_table"])
            else:
                continue
            remaining.pop(i)
            progressed = True
            break
    return order


# ---------- optional catalog (data dictionary) so blocked KPIs can say where a missing column lives ----------

def load_catalog(path):
    """Returns {norm(column): [table, ...]} from a data-dictionary xlsx/csv that has Table + Column headers."""
    rows_by_sheet = []
    if path.lower().endswith(".csv"):
        import csv
        with open(path, newline="", encoding="utf-8-sig") as f:
            rows_by_sheet.append(list(csv.reader(f)))
    else:
        import openpyxl
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
        try:
            rows_by_sheet = [[list(r) for r in ws.iter_rows(values_only=True)] for ws in wb.worksheets]
        finally:
            wb.close()
    catalog = {}
    for rows in rows_by_sheet:
        for hi, row in enumerate(rows[:10]):
            heads = [norm(c) for c in row]
            if "table" in heads and "column" in heads:
                ti, ci = heads.index("table"), heads.index("column")
                for r in rows[hi + 1:]:
                    if len(r) > max(ti, ci) and r[ti] and r[ci]:
                        catalog.setdefault(norm(r[ci]), [])
                        if str(r[ti]) not in catalog[norm(r[ci])]:
                            catalog[norm(r[ci])].append(str(r[ti]))
                break
    return catalog
