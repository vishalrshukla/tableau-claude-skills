#!/usr/bin/env python3
"""
Sanity-check KPI calculated fields by evaluating them against the .hyper
extract (same tables, same joins as the .tds). Tableau is not needed: each
Tableau formula is translated to Hyper SQL and run, so the numbers show what
Tableau's aggregation should produce and can be compared with a source-of-truth
figure before the data source is handed over.

Row-level KPIs show min / avg / max; FIXED LOD KPIs show the top values per group.
KPIs that use functions this previewer doesn't support are listed as n/a.

Usage:
    python preview_kpis.py --hyper out.hyper --erd erd.json --calcs calcs.json [--ids INV001,INV004]
"""
import argparse
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kpi_lang as L
from kpi_common import Schema, join_order


class Unsupported(Exception):
    pass


_SAME = {"SUM", "AVG", "COUNT", "ABS", "FLOOR", "SQRT", "POWER", "LN", "EXP", "ROUND", "UPPER", "LOWER", "TRIM", "LOG"}
_RENAME = {"CEILING": "CEIL", "STDEV": "STDDEV_SAMP", "STDEVP": "STDDEV_POP", "VAR": "VAR_SAMP", "VARP": "VAR_POP",
           "LEN": "LENGTH"}


def sql(n):
    k = n[0]
    if k in ("num", "kw"):
        return n[1]
    if k == "str":
        return n[1] if n[1].startswith("'") else "'" + n[1][1:-1].replace("'", "''") + "'"
    if k == "ref":
        if not n[4]:
            raise Unsupported("needs table information (use the .hyper.schema.json)")
        return f'"{n[4][0]}"."{n[2]}"'
    if k == "paren":
        return f"({sql(n[1])})"
    if k == "un":
        return f"NOT {sql(n[2])}" if n[1] == "NOT" else f"{n[1]}{sql(n[2])}"
    if k == "bin":
        op, a, b = n[1], sql(n[2]), sql(n[3])
        if op == "/":
            return f"(CAST({a} AS DOUBLE PRECISION) / NULLIF({b}, 0))"
        if op == "^":
            return f"POWER({a}, {b})"
        return f"{a} {'=' if op == '==' else '<>' if op == '!=' else op} {b}"
    if k == "isnull":
        return f"({sql(n[1])} IS {'NOT ' if n[2] else ''}NULL)"
    if k == "in":
        return f"{sql(n[1])} {'NOT ' if n[3] else ''}IN ({', '.join(sql(i) for i in n[2])})"
    if k == "between":
        return f"{sql(n[1])} {'NOT ' if n[4] else ''}BETWEEN {sql(n[2])} AND {sql(n[3])}"
    if k == "if":
        whens = " ".join(f"WHEN {sql(c)} THEN {sql(t)}" for c, t in n[1])
        return f"CASE {whens}{' ELSE ' + sql(n[2]) if n[2] else ''} END"
    if k == "case":
        subj = sql(n[1]) + " " if n[1] else ""
        whens = " ".join(f"WHEN {sql(w)} THEN {sql(t)}" for w, t in n[2])
        return f"CASE {subj}{whens}{' ELSE ' + sql(n[3]) if n[3] else ''} END"
    if k == "call":
        name, args = n[1], [sql(a) for a in n[2]]
        if name in ("MIN", "MAX"):
            return f"{name}({args[0]})" if len(args) == 1 else f"{'LEAST' if name == 'MIN' else 'GREATEST'}({', '.join(args)})"
        if name in _SAME:
            return f"{name}({', '.join(args)})"
        if name in _RENAME:
            return f"{_RENAME[name]}({', '.join(args)})"
        if name == "COUNTD":
            return f"COUNT(DISTINCT {args[0]})"
        if name == "MEDIAN":
            return f"percentile_cont(0.5) WITHIN GROUP (ORDER BY {args[0]})"
        if name == "ZN":
            return f"COALESCE({args[0]}, 0)"
        if name == "IFNULL":
            return f"COALESCE({args[0]}, {args[1]})"
        if name == "ISNULL":
            return f"({args[0]} IS NULL)"
        if name == "IIF":
            return f"CASE WHEN {args[0]} THEN {args[1]} ELSE {args[2]} END"
        if name == "TODAY":
            return "CURRENT_DATE"
        if name in ("YEAR", "MONTH", "DAY"):
            return f"EXTRACT({name} FROM {args[0]})"
        if name in ("DATEDIFF", "DATEADD") and n[2][0][1].strip("'\"").lower() == "day":
            if name == "DATEDIFF":
                return f"(CAST({args[2]} AS DATE) - CAST({args[1]} AS DATE))"
            return f"(CAST({args[2]} AS DATE) + CAST({args[1]} AS INTEGER))"
        raise Unsupported(f"function {name}")
    raise Unsupported(f"{k} expression")


def build_from(erd, schema):
    """FROM clause that mirrors the left-deep join tree build_tds.py writes."""
    rels = list(erd["relationships"])
    q = lambda t: f'"Extract"."{schema.hyper_names[t]}" AS "{t}"'
    first = rels.pop(0)
    covered = [first["from_table"], first["to_table"]]
    out = [q(first["from_table"]), _join(first), q(first["to_table"]), _on(first)]
    while rels:
        for i, r in enumerate(rels):
            if r["from_table"] in covered and r["to_table"] not in covered:
                new = r["to_table"]
            elif r["to_table"] in covered and r["from_table"] not in covered:
                new = r["from_table"]
            else:
                continue
            covered.append(new)
            out += [_join(r), q(new), _on(r)]
            rels.pop(i)
            break
        else:
            raise SystemExit("erd.json does not connect all tables")
    return " ".join(out)


def _join(r):
    return {"inner": "JOIN", "left": "LEFT JOIN", "right": "RIGHT JOIN", "full": "FULL JOIN"}[r["join_type"]]


def _on(r):
    return f'ON "{r["from_table"]}"."{r["from_column"]}" = "{r["to_table"]}"."{r["to_column"]}"'


def preview(hyper_path, erd, calcs, ids=None):
    from tableauhyperapi import Connection, HyperProcess, Telemetry

    schema_path = hyper_path + ".schema.json"
    schema = Schema.from_hyper_schema(schema_path, join_order(erd))
    with open(schema_path, encoding="utf-8") as f:
        schema.hyper_names = {t: m["hyper_table_name"] for t, m in json.load(f).items()}
    by_internal = {c["internal_name"]: c for c in calcs}
    from_sql = build_from(erd, schema)

    def resolved(formula):
        def res(name):
            if name in by_internal:
                return ("inline", resolved(by_internal[name]["formula"]))
            f = schema.lookup(name)
            return ("col", f["name"], f["dtype"], f["tables"]) if f else None
        return L.normalize(L.resolve(L.parse(L.tokenize(formula)), res))

    results = []
    with tempfile.TemporaryDirectory() as logdir, \
            HyperProcess(Telemetry.DO_NOT_SEND_USAGE_DATA_TO_TABLEAU, parameters={"log_dir": logdir}) as hp, \
            Connection(hp.endpoint, hyper_path) as conn:
        for c in calcs:
            if c["status"] != "ok" or c["kind"] != "kpi" or (ids and c["id"] not in ids):
                continue
            row = {"id": c["id"], "name": c["name"], "kind": None, "rows": None, "note": None}
            try:
                tree = resolved(c["formula"])
                if tree[0] == "lod":
                    dims = ", ".join(sql(d) for d in tree[2])
                    q = f"SELECT {dims}, {sql(tree[3])} AS v FROM {from_sql} GROUP BY {dims} ORDER BY 2 DESC LIMIT 5"
                    row["kind"] = "fixed-lod (top 5 groups)"
                elif L.agg_kind(tree) == "agg":
                    q = f"SELECT {sql(tree)} FROM {from_sql}"
                    row["kind"] = "aggregate"
                else:
                    e = sql(tree)
                    q = f"SELECT MIN({e}), AVG({e}), MAX({e}) FROM {from_sql}"
                    row["kind"] = "row-level (min, avg, max)"
                row["rows"] = [list(r) for r in conn.execute_list_query(q)]
            except Unsupported as e:
                row["note"] = f"n/a: {e}"
            results.append(row)
    return results


def fmt(v):
    if v is None:
        return "NULL"
    if isinstance(v, float):
        return f"{v:,.4f}".rstrip("0").rstrip(".")
    if isinstance(v, int):
        return f"{v:,}"
    return str(v)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hyper", required=True)
    ap.add_argument("--erd", required=True)
    ap.add_argument("--calcs", required=True)
    ap.add_argument("--ids", help="Comma-separated KPI ids to preview (default: all ok KPIs)")
    args = ap.parse_args()

    erd = json.load(open(args.erd, encoding="utf-8"))
    calcs = json.load(open(args.calcs, encoding="utf-8"))["calcs"]
    ids = set(args.ids.split(",")) if args.ids else None
    for r in preview(args.hyper, erd, calcs, ids):
        head = f"{r['id'] or '-':7} {r['name']}"
        if r["note"]:
            print(f"{head}: {r['note']}")
        elif r["kind"].startswith("aggregate"):
            print(f"{head}: {fmt(r['rows'][0][0])}")
        else:
            print(f"{head}  [{r['kind']}]")
            for row in r["rows"]:
                print("          " + "  ".join(fmt(v) for v in row))


if __name__ == "__main__":
    main()
