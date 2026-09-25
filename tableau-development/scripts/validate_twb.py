#!/usr/bin/env python3
"""Validate a generated Tableau workbook (.twb, or the .twb inside a .twbx).

Two layers:
  1. Tableau's official schema (bundled in assets/schemas/): element names, order, attribute types.
  2. Cross-reference checks the schema cannot do: every field pill a sheet references is defined in that
     sheet's datasource-dependencies, every column-instance points at a defined column, each worksheet has
     a window, ids are unique, calculated-field formulas only name fields the data source has.

Passing does not guarantee Tableau opens the file (the schema is syntactic only), but a failure here
means it would very likely not open cleanly.

Usage:
    python validate_twb.py workbook.twbx
    python validate_twb.py workbook.twb [--no-schema]
"""
import argparse
import os
import re
import sys
import zipfile

sys.dont_write_bytecode = True

from lxml import etree

from common import formula_refs, setup_console

SCHEMA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "schemas")
XSD_NAME = "twb_2026.1.0.xsd"
_schema_cache = {}
_REF = re.compile(r"\[([^\]]+)\]\.(\[[^\]]+\])")
_SPECIAL = {"[:Measure Names]", "[Multiple Values]", "[:Measure Values]"}


def load_schema():
    """The official XSD, with its two dangling imports pointed at the companion schemas (in memory only)."""
    if "s" in _schema_cache:
        return _schema_cache["s"]
    path = os.path.join(SCHEMA_DIR, XSD_NAME)
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    with open(path, encoding="utf-8") as fh:
        raw = fh.read()
    user_imp = '<xs:import namespace="http://www.tableausoftware.com/xml/user"/>'
    xml_imp = '<xs:import namespace="http://www.w3.org/XML/1998/namespace"/>'
    if user_imp not in raw or xml_imp not in raw:
        raise RuntimeError("unexpected schema layout: the two namespace imports were not found")
    patched = raw.replace(user_imp, '<xs:import namespace="http://www.tableausoftware.com/xml/user" '
                                    'schemaLocation="user_attributes.xsd"/>')
    patched = patched.replace(xml_imp, '<xs:import namespace="http://www.w3.org/XML/1998/namespace" '
                                       'schemaLocation="xml_namespace.xsd"/>')
    schema = etree.XMLSchema(etree.fromstring(patched.encode("utf-8"), base_url=os.path.abspath(path)))
    _schema_cache["s"] = schema
    return schema


# The 2026.1 schema models the newest layout. A legacy (18.1) workbook, which is what Tableau still writes, differs in
# exactly these ways, so these messages (and only these) are expected and ignored:
#  - <explain-data> is mandatory in the new layout; a legacy workbook has none
#  - <layout dim-percentage=".." measure-percentage=".."> is legacy data-pane sizing that Tableau-saved data sources carry
_LEGACY_OK = (
    "Expected is one of ( datagraph, thumbnails, external, referenced-extensions, explain-data )",
    "Element 'layout', attribute 'dim-percentage': The attribute 'dim-percentage' is not allowed.",
    "Element 'layout', attribute 'measure-percentage': The attribute 'measure-percentage' is not allowed.",
)


def schema_errors(doc, limit=25):
    schema = load_schema()
    if schema.validate(doc):
        return []
    msgs = [f"line {e.line}: {e.message}" for e in schema.error_log]
    return [m for m in msgs if not any(ok in m for ok in _LEGACY_OK)][:limit]


def _refs_in(el_text_or_attr):
    return _REF.findall(el_text_or_attr or "")


def integrity_errors(root):
    errors, warnings = [], []
    ds_els = root.findall("datasources/datasource")
    ds_names = [d.get("name") for d in ds_els]
    if len(set(ds_names)) != len(ds_names):
        errors.append("workbook has two datasources with the same name")
    ds_set = set(ds_names)

    sheet_names, uuids = [], []
    for ws in root.findall("worksheets/worksheet"):
        wname = ws.get("name")
        sheet_names.append(wname)
        view = ws.find("table/view")
        if view is None:
            errors.append(f"[{wname}] has no <table><view>")
            continue
        declared = {d.get("name") for d in view.findall("datasources/datasource")}
        if not declared <= ds_set:
            errors.append(f"[{wname}] references datasource(s) not in the workbook: {sorted(declared - ds_set)}")
        columns, instances = {}, {}
        for dep in view.findall("datasource-dependencies"):
            dname = dep.get("datasource")
            if dname not in ds_set:
                errors.append(f"[{wname}] datasource-dependencies names an unknown datasource '{dname}'")
            for c in dep.findall("column"):
                columns[(dname, c.get("name"))] = c
            for ci in dep.findall("column-instance"):
                key = (dname, ci.get("name"))
                if key in instances:
                    errors.append(f"[{wname}] column-instance {ci.get('name')} is declared twice")
                instances[key] = ci
                if (dname, ci.get("column")) not in columns:
                    errors.append(f"[{wname}] column-instance {ci.get('name')} points at {ci.get('column')}, "
                                  f"which is not defined in the same dependencies block")
        # every pill reference on the sheet must resolve to a declared instance (or a filter-level field)
        texts = []
        for tag in ("rows", "cols"):
            texts.append((tag, ws.findtext(f"table/{tag}") or ""))
        for el in ws.iter():
            if not isinstance(el.tag, str):
                continue
            if el.tag in ("color", "text", "size", "tooltip", "lod", "shape", "path", "angle") and el.get("column"):
                texts.append((el.tag, el.get("column")))
            if el.tag == "computed-sort":
                texts += [("computed-sort", el.get("column")), ("computed-sort", el.get("using"))]
            if el.tag == "filter" and el.get("column"):
                texts.append(("filter", el.get("column")))
            if el.tag == "column" and el.getparent() is not None and el.getparent().tag == "slices":
                texts.append(("slices", el.text))
        for where, t in texts:
            for ds, inst in _refs_in(t):
                if ds not in ds_set:
                    errors.append(f"[{wname}] {where} references unknown datasource '{ds}'")
                elif inst not in _SPECIAL and (ds, inst) not in instances:
                    errors.append(f"[{wname}] {where} references {inst}, which has no column-instance on the sheet")
        for sid in ws.iter("simple-id"):
            uuids.append(sid.get("uuid"))

    windows = {w.get("name") for w in root.findall("windows/window") if w.get("class") == "worksheet"}
    for n in sheet_names:
        if n not in windows:
            errors.append(f"worksheet '{n}' has no <window>")
    for n in windows - set(sheet_names):
        errors.append(f"window '{n}' has no worksheet")
    if len(set(sheet_names)) != len(sheet_names):
        errors.append("two worksheets share a name")
    for sid in root.findall("windows/window/simple-id"):
        uuids.append(sid.get("uuid"))
    if len(set(uuids)) != len(uuids):
        errors.append("duplicate simple-id uuids")

    # calculated-field formulas in the embedded data sources
    for ds in ds_els:
        fields = {c.get("name") for c in ds.findall("column")} | {
            (c.get("caption") or "") for c in ds.findall("column")}
        # fields a Tableau-saved data source describes only in its metadata block
        fields |= {(r.findtext("local-name") or "") for r in ds.iter("metadata-record") if r.get("class") == "column"}
        fields = {f.strip("[]") for f in fields if f}
        for c in ds.findall("column"):
            calc = c.find("calculation")
            if calc is None:
                continue
            missing = sorted({r for r in formula_refs(calc.get("formula")) if r not in fields})
            if missing:
                warnings.append(f"calculated field {c.get('name')} references unknown field(s): {', '.join(missing)}")
    return errors, warnings


def read_twb(path):
    if path.lower().endswith(".twbx"):
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist() if n.lower().endswith(".twb")]
            if not names:
                raise ValueError("the .twbx contains no .twb")
            names.sort(key=lambda n: (n.count("/"), n))
            return z.read(names[0])
    with open(path, "rb") as fh:
        return fh.read()


def validate(xml_bytes, use_schema=True):
    """Returns {"ok": bool, "errors": [...], "warnings": [...], "schema_checked": bool}."""
    errors, warnings = [], []
    try:
        doc = etree.fromstring(xml_bytes).getroottree()
    except etree.XMLSyntaxError as e:
        return {"ok": False, "errors": [f"not well-formed XML: {e}"], "warnings": [], "schema_checked": False}
    root = doc.getroot()
    if root.tag != "workbook":
        errors.append("root element is not <workbook>")
    schema_checked = False
    if use_schema:
        try:
            errors += [f"schema: {m}" for m in schema_errors(doc)]
            schema_checked = True
        except Exception as e:
            warnings.append(f"schema check skipped ({e})")
    ie, iw = integrity_errors(root)
    errors += ie
    warnings += iw
    return {"ok": not errors, "errors": errors, "warnings": warnings, "schema_checked": schema_checked}


def main():
    setup_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("workbook", help=".twb or .twbx")
    ap.add_argument("--no-schema", action="store_true", help="skip the official-schema check")
    args = ap.parse_args()
    res = validate(read_twb(args.workbook), use_schema=not args.no_schema)
    for w in res["warnings"]:
        print("warning:", w)
    for e in res["errors"]:
        print("ERROR:", e)
    print(("PASS" if res["ok"] else "FAIL") + f" (schema {'checked' if res['schema_checked'] else 'NOT checked'})")
    sys.exit(0 if res["ok"] else 1)


if __name__ == "__main__":
    main()
