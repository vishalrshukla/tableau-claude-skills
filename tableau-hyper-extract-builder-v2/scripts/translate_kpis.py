#!/usr/bin/env python3
"""
Translate KPI definitions (kpis.json from parse_kpis.py / extract_brd.py, or
written by hand) into validated Tableau calculated-field definitions.

Each KPI ends in one of three states:
  ok            - formula translated and validated against the data source's fields
  needs_review  - free text, unsupported syntax, a validation error, or a value that
                  needs a decision. Add a "tableau_formula" for it in the overrides file
                  (or in kpis.json) and re-run.
  blocked       - it needs a column (or another KPI) that the data source doesn't have.

Only "ok" KPIs are injected into a .tds by inject_calcs.py.

Usage:
    python translate_kpis.py --kpis kpis.json --schema out.hyper.schema.json \
        [--erd erd.json] [--overrides overrides.json] [--catalog Data_Dictionary.xlsx] \
        -o calcs.json [--report-md report.md] [--report-csv report.csv]

--schema takes the .hyper.schema.json written by build_hyper.py (preferred: it has
types and table membership) or a .tds file (fields and types only).

overrides.json maps a KPI id (or name) to fields that replace/extend the KPI:
    {"INV013": {"tableau_formula": "SUM(IF ... END)",
                "constants": [{"name": "Near Expiry Threshold (Days)", "value": 30, "datatype": "integer"}],
                "note": "N was not specified; assumed 30"}}
"""
import argparse
import csv
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kpi_lang as L
from kpi_common import internal_name, load_catalog, load_schema, norm

_STOP = {"of", "the", "a", "an", "and", "or", "by", "in", "to", "for", "count", "total", "number"}


def _stem_tokens(text):
    out = set()
    for w in re.findall(r"[a-z0-9]+", str(text).lower()):
        w = w[:-1] if len(w) > 3 and w.endswith("s") else w
        if w not in _STOP:
            out.add(w)
    return out


class Ctx:
    def __init__(self, schema, kpis, catalog=None):
        self.schema, self.kpis, self.catalog = schema, kpis, catalog or {}
        self.kpi_index, self.const_index = {}, {}
        self.results, self.in_progress = {}, set()
        used = set()
        for k in kpis:
            k["_key"] = k.get("id") or k["name"]
            k["_internal"] = internal_name(k["_key"])
            while k["_internal"] in used:
                k["_internal"] = internal_name(k["_internal"])
            used.add(k["_internal"])
            for key in (k.get("id"), k["name"]):
                if key:
                    self.kpi_index.setdefault(norm(key), k)

    def add_constant(self, c):
        key = norm(c["name"])
        if key in self.const_index:
            return
        value, dtype = c["value"], c.get("datatype")
        if dtype is None:
            dtype = "integer" if isinstance(value, int) and not isinstance(value, bool) else \
                "string" if isinstance(value, str) else "real"
        formula = f"'{value}'" if dtype == "string" else str(value)
        role, type_ = L.role_and_type(dtype)
        self.const_index[key] = {
            "kind": "constant", "id": None, "name": c["name"], "internal_name": internal_name("const:" + c["name"]),
            "formula": formula, "datatype": dtype, "role": role, "type": type_,
            "default_format": _default_format(dtype, c["name"]), "status": "ok",
            "notes": [c["note"]] if c.get("note") else [], "errors": [], "agg": "row", "source_formula": None,
            "definition": c.get("note"), "grain": None,
        }

    def resolver(self):
        def res(name):
            f = self.schema.lookup(name)
            if f:
                return ("col", f["name"], f["dtype"], f["tables"])
            key = norm(name)
            target = self.kpi_index.get(key)
            if target is not None:
                dep = self.translate(target)
                if dep["status"] != "ok":
                    raise L.TranslateError(f"depends on KPI '{dep['name']}' which is {dep['status']}")
                return ("kpi", dep["internal_name"], dep["datatype"], dep["agg"])
            const = self.const_index.get(key)
            if const is not None:
                return ("const", const["internal_name"], const["datatype"], "row")
            return None
        return res

    def translate(self, kpi):
        key = kpi["_key"]
        if key in self.results:
            return self.results[key]
        if key in self.in_progress:
            raise L.TranslateError(f"circular reference through KPI '{kpi['name']}'")
        self.in_progress.add(key)
        try:
            rec = translate_one(self, kpi)
        finally:
            self.in_progress.discard(key)
        self.results[key] = rec
        return rec


def _default_format(dtype, name):
    if dtype == "integer":
        return "n#,##0"
    if dtype == "real":
        return "n#,##0.0" if "%" in name else "n#,##0.00"
    return None


def _split_commas(tokens):
    groups, cur, depth = [], [], 0
    for t in tokens:
        if t[0] == "PUNCT" and t[1] in "({":
            depth += 1
        elif t[0] == "PUNCT" and t[1] in ")}":
            depth -= 1
        if depth == 0 and t == ("PUNCT", ","):
            groups.append(cur)
            cur = []
        else:
            cur.append(t)
    groups.append(cur)
    return groups


def _suggest_refs(ctx, kpi, text, limit=3):
    phrases = [p.strip() for p in re.split(r"[/*+\-()<>=]|\bwhere\b|\band\b|\bor\b", text, flags=re.I)]
    out = {}
    for ph in phrases:
        toks = _stem_tokens(ph)
        if not toks or ph.replace(".", "").isdigit() or "_" in ph or ctx.schema.lookup(ph):
            continue
        scored = []
        for other in ctx.kpis:
            if other is kpi:
                continue
            s = len(toks & _stem_tokens(other["name"])) / len(toks) \
                + 0.5 * len(toks & _stem_tokens(other.get("definition") or "")) / len(toks)
            if s >= 0.5:
                scored.append((round(s, 2), other.get("id") or other["name"], other["name"]))
        if scored:
            out[ph] = [f"{i} {n} ({s})" for s, i, n in sorted(scored, reverse=True)[:limit]]
    return out


def translate_one(ctx, kpi):
    rec = {
        "kind": "kpi", "id": kpi.get("id"), "name": kpi["name"], "internal_name": kpi["_internal"],
        "source_formula": kpi.get("formula_raw"), "definition": kpi.get("definition"), "grain": kpi.get("grain"),
        "source_ref": kpi.get("source_ref"), "required_fields": kpi.get("required_fields") or [],
        "formula": None, "datatype": None, "role": None, "type": None, "default_format": None, "agg": None,
        "status": "ok", "notes": list(kpi.get("notes") or []), "errors": [], "missing_fields": [],
        "suggestions": {},
    }
    text = kpi.get("tableau_formula") or kpi.get("formula_raw")
    rec["attempted"] = text
    if not text:
        rec["status"] = "needs_review"
        rec["errors"].append("no formula or logic was provided for this KPI")
        return rec

    try:
        body_toks, clauses = L.split_clauses(L.tokenize(text))
        for bad in ("HAVING", "ORDER BY"):
            if bad in clauses:
                raise L.ParseError(f"{bad} clauses are not supported")
        tree = L.parse(body_toks)
        where_tree = L.parse(clauses["WHERE"]) if "WHERE" in clauses else None
        dim_trees = [L.parse(g) for g in _split_commas(clauses["GROUP BY"])] if "GROUP BY" in clauses else []
    except L.ParseError as e:
        rec["status"] = "needs_review"
        rec["errors"].append(f"could not read the formula as an expression ({e}); it likely contains free text")
        rec["suggestions"] = _suggest_refs(ctx, kpi, text)
        return rec

    try:
        res = ctx.resolver()
        tree = L.normalize(L.resolve(tree, res))
        where_tree = L.normalize(L.resolve(where_tree, res)) if where_tree else None
        dim_trees = [L.normalize(L.resolve(d, res)) for d in dim_trees]
    except L.TranslateError as e:
        rec["status"] = "blocked"
        rec["errors"].append(str(e))
        return rec

    unres = sorted({x[1] for t in [tree, where_tree, *dim_trees] if t for x in L.walk(t) if x[0] == "unres"})
    if unres:
        req = {norm(f) for f in rec["required_fields"]}
        missing = [u for u in unres if "_" in u or norm(u) in req or norm(u) in ctx.catalog]
        if missing and len(missing) == len(unres):
            rec["status"] = "blocked"
            rec["missing_fields"] = missing
            for m in missing:
                where = ctx.catalog.get(norm(m))
                hint = f" (found in table: {', '.join(where)} - add it to the data source)" if where else ""
                rec["errors"].append(f"field '{m}' is not in the data source{hint}")
        else:
            rec["status"] = "needs_review"
            rec["errors"].append("unrecognized terms: " + ", ".join(unres)
                                 + " - these are not fields or KPIs; write the intended formula")
            rec["suggestions"] = _suggest_refs(ctx, kpi, text)
        return rec

    try:
        tree = L.date_math(tree)
        if where_tree is not None:
            tree = L.apply_where(tree, L.date_math(where_tree))
        if dim_trees:
            if any(d[0] != "ref" or d[1] != "col" for d in dim_trees):
                raise L.TranslateError("GROUP BY must list plain fields")
            if not L.has_agg(tree):
                raise L.TranslateError("GROUP BY needs an aggregate to group")
            tree = ("lod", "FIXED", dim_trees, tree)
            rec["notes"].append("GROUP BY became a FIXED LOD: it ignores other dimensions and filters on the view. "
                                "For a filterable breakdown, use the plain measure with this field on the view.")
        funcs = L.unknown_functions(tree)
        if funcs:
            raise L.TranslateError("unknown function(s): " + ", ".join(funcs))
        mixing = L.check_mixing(tree)
        if mixing:
            raise L.TranslateError("field(s) used outside an aggregate in a formula that also aggregates: "
                                   + ", ".join(sorted(set(mixing))))
        formula = L.tab(tree)
    except L.TranslateError as e:
        rec["status"] = "needs_review"
        rec["errors"].append(str(e))
        return rec

    dtype = kpi.get("datatype") or L.infer(tree)
    rec["formula"], rec["datatype"], rec["agg"] = formula, dtype, L.agg_kind(tree)
    rec["role"], rec["type"] = L.role_and_type(dtype)
    rec["default_format"] = _default_format(dtype, kpi["name"])
    seen = set()
    for x in L.walk(tree):
        if x[0] == "ref" and x[1] == "col" and len(x[4] or []) > 1 and x[2] not in seen:
            seen.add(x[2])
            rec["notes"].append(f"[{x[2]}] exists in {', '.join(x[4])}; Tableau should resolve it to {x[4][0]}.{x[2]}")
    return rec


def apply_overrides(kpis, overrides):
    by_key = {}
    for k in kpis:
        for key in (k.get("id"), k["name"]):
            if key:
                by_key[norm(key)] = k
    unmatched = []
    for key, ov in overrides.items():
        k = by_key.get(norm(key))
        if k is None:
            unmatched.append(key)
            continue
        for field, value in ov.items():
            if field == "note":
                k.setdefault("notes", []).append(value)
            elif field == "constants":
                k.setdefault("constants", []).extend(value)
            else:
                k[field] = value
    return unmatched


def write_reports(calcs, md_path, csv_path):
    kpis = [c for c in calcs if c["kind"] == "kpi"]
    counts = {s: sum(1 for c in kpis if c["status"] == s) for s in ("ok", "needs_review", "blocked")}

    def cell(s):
        return str(s or "").replace("|", "\\|").replace("\n", " ")

    names = {c["internal_name"]: c["name"] for c in calcs}

    def readable(formula):
        """Show KPI-to-KPI references by caption, as Tableau's editor does."""
        return re.sub(r"\[(Calculation_\d+)\]", lambda m: f"[{names.get(m.group(1), m.group(1))}]", formula or "")

    if md_path:
        lines = ["# KPI calculated fields", "",
                 f"{len(kpis)} KPIs: **{counts['ok']} ready**, {counts['needs_review']} need review, "
                 f"{counts['blocked']} blocked.", ""]
        ok = [c for c in calcs if c["status"] == "ok"]
        if ok:
            lines += ["## Ready (will be added to the data source)", "",
                      "| ID | Field | Tableau formula | Type | Notes |", "|---|---|---|---|---|"]
            for c in ok:
                lines.append(f"| {cell(c['id'])} | {cell(c['name'])} | `{cell(readable(c['formula']))}` | {c['datatype']} | "
                             f"{cell('; '.join(c['notes']))} |")
            lines.append("")
        rev = [c for c in kpis if c["status"] == "needs_review"]
        if rev:
            lines += ["## Needs review (not added)", "", "| ID | KPI | Source logic | Why | Possible references |",
                      "|---|---|---|---|---|"]
            for c in rev:
                sug = "; ".join(f"'{p}' -> {', '.join(v)}" for p, v in c["suggestions"].items())
                lines.append(f"| {cell(c['id'])} | {cell(c['name'])} | {cell(c.get('attempted') or c['definition'])} | "
                             f"{cell('; '.join(c['errors']))} | {cell(sug)} |")
            lines.append("")
        blk = [c for c in kpis if c["status"] == "blocked"]
        if blk:
            lines += ["## Blocked (missing data)", "", "| ID | KPI | Source logic | Why |", "|---|---|---|---|"]
            for c in blk:
                lines.append(f"| {cell(c['id'])} | {cell(c['name'])} | {cell(c.get('attempted') or c['definition'])} | "
                             f"{cell('; '.join(c['errors']))} |")
            lines.append("")
        with open(md_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
    if csv_path:
        with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["id", "name", "status", "datatype", "tableau_formula", "source_formula", "definition",
                        "grain", "notes", "errors"])
            for c in calcs:
                w.writerow([c["id"], c["name"], c["status"], c["datatype"], readable(c["formula"]), c["source_formula"],
                            c["definition"], c["grain"], "; ".join(c["notes"]), "; ".join(c["errors"])])
    return counts


def run(kpis_doc, schema, overrides=None, catalog=None):
    kpis = kpis_doc["kpis"]
    unmatched = apply_overrides(kpis, overrides or {})
    ctx = Ctx(schema, kpis, catalog)
    for k in kpis:
        for c in k.get("constants") or []:
            ctx.add_constant(c)
    recs = [ctx.translate(k) for k in kpis]
    ok_text = " ".join(r["formula"] for r in recs if r["status"] == "ok" and r["formula"])
    consts = [c for c in ctx.const_index.values() if c["internal_name"] in ok_text]
    changed = True
    while changed:
        changed = False
        text = ok_text + " ".join(c["formula"] for c in consts)
        for c in ctx.const_index.values():
            if c not in consts and c["internal_name"] in text:
                consts.append(c)
                changed = True
    return consts + recs, unmatched


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kpis", required=True)
    ap.add_argument("--schema", required=True, help=".hyper.schema.json (preferred) or a .tds file")
    ap.add_argument("--erd", help="erd.json; only used to order tables when noting ambiguous field names")
    ap.add_argument("--overrides")
    ap.add_argument("--catalog", help="data dictionary (xlsx/csv with Table+Column) to say where a missing column lives")
    ap.add_argument("-o", "--output", required=True)
    ap.add_argument("--report-md")
    ap.add_argument("--report-csv")
    args = ap.parse_args()

    with open(args.kpis, encoding="utf-8") as f:
        kpis_doc = json.load(f)
    overrides = json.load(open(args.overrides, encoding="utf-8")) if args.overrides else {}
    catalog = load_catalog(args.catalog) if args.catalog else {}
    schema = load_schema(args.schema, args.erd)

    calcs, unmatched = run(kpis_doc, schema, overrides, catalog)
    for u in unmatched:
        print(f"warning: override '{u}' does not match any KPI id or name", file=sys.stderr)
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump({"source": kpis_doc.get("source"), "calcs": calcs}, f, indent=2)
    counts = write_reports(calcs, args.report_md, args.report_csv)
    print(f"{sum(counts.values())} KPIs: {counts['ok']} ok, {counts['needs_review']} need review, "
          f"{counts['blocked']} blocked -> {args.output}")
    for c in calcs:
        if c["kind"] == "kpi" and c["status"] != "ok":
            print(f"  [{c['status']}] {c['id'] or ''} {c['name']}: {'; '.join(c['errors'])}")


if __name__ == "__main__":
    main()
