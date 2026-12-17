#!/usr/bin/env python3
"""
The KPI summary table ("KPI mart"): one table that carries every KPI of the semantic layer, so a single
Tableau data source can show KPIs from different fact tables side by side, including ratios across them
(e.g. turnover = usage from transactions / value from stock snapshots), with the dashboard filters working.

Grain, per dataset that owns metrics:  fact (dataset name) x period (month) x the dimension attributes the
dashboards and filters use (from the semantic plan). A dimension a dataset cannot reach is NULL on its rows.

Columns:
  fact, period          which dataset the row came from; first day of its month (NULL without a time field)
  <dimension columns>   e.g. category_type, location, warehouse_name, abc_class, item_name ...
  p_<metric>_<n>        additive parts of each metric: every aggregate in the metric's SQL becomes one part
                        (SUM -> SUM, COUNT -> SUM of counts, AVG -> SUM and COUNT parts, MIN/MAX kept).
                        A metric with COUNT(DISTINCT ...) or MEDIAN cannot be split and is left out (reported).

Snapshot (semi-additive) datasets keep only the last snapshot of each month, and their parts are read in
Tableau at the latest period in view: {INCLUDE : MAX(period)} -- the latest month-end overall on a KPI card,
each month's own month-end on a monthly trend.

Library (used by build_semantic_datasource.py) and CLI:
    python build_kpi_mart.py --plan semantic/semantic_plan.json -o semantic/   # writes the SQL + kpi_mart.json
"""
import argparse
import json
import os
import re
import sys

import kpi_lang as L
import kpi_sql as KS

AGG_OK = {"SUM", "COUNT", "MIN", "MAX", "AVG"}


def month_expr(col, dialect):
    return {"postgres": f"CAST(date_trunc('month', {col}) AS date)",
            "sqlserver": f"DATEFROMPARTS(YEAR({col}), MONTH({col}), 1)",
            "oracle": f"TRUNC({col}, 'MM')",
            "sqlite": f"date({col}, 'start of month')"}[dialect]


def star_from(plan, ds_name):
    """FROM clause: the dataset's SELECT, LEFT JOINed to the SELECTs of the tables it reaches many-to-one."""
    ds = {d["name"]: d for d in plan["datasets"]}
    members = plan["stars"].get(ds_name, [ds_name])
    alias = {ds_name: "f"}
    sql = f"({ds[ds_name]['select_sql']}) f"
    pending = [r for r in plan["relationships"] if r["from"] in members and r["to"] in members]
    while pending:
        moved = False
        for r in list(pending):
            if r["from"] in alias and r["to"] not in alias:
                a = alias[r["to"]] = f"d{len(alias)}"
                cond = " AND ".join(f"{alias[r['from']]}.{x} = {a}.{y}" for x, y in zip(r["from_columns"], r["to_columns"]))
                sql += f"\nLEFT JOIN ({ds[r['to']]['select_sql']}) {a} ON {cond}"
                pending.remove(r)
                moved = True
        if not moved:
            break
    # a dimension reached only through another dimension (category via item) is joined from that dimension
    return sql, alias


def mart_dimensions(plan):
    """(table, column) pairs the dashboards and filters need, in first-seen order, with their mart column names."""
    pairs = []

    def add(t, c):
        if (t, c) not in pairs:
            pairs.append((t, c))
    for f in plan.get("filters", []):
        if f.get("time"):
            continue
        for st in f["stars"].values():
            add(st["table"], st["column"])
    for d in plan.get("dashboards", []):
        for v in d.get("visuals", []):
            for key in ("by", "color"):
                vals = v.get(key) or []
                for ref in ([vals] if isinstance(vals, str) else vals):
                    if ref and "." in ref:
                        add(*ref.split(".", 1))
    names, out = {}, []
    for t, c in pairs:
        names.setdefault(c, []).append(t)
    for t, c in pairs:
        out.append({"table": t, "column": c, "name": c if len(names[c]) == 1 else f"{t}_{c}"})
    return out


def _agg_nodes(tree):
    out = []

    def visit(n):
        if n[0] == "call" and n[1] in AGG_OK | {"COUNTD", "MEDIAN", "PERCENTILE"}:
            out.append(n)
            return
        for ch in L.children(n):
            visit(ch)
    visit(tree)
    return out


def decompose(metric):
    """Split a dataset metric's SQL into additive parts. Returns (parts [(name, agg, sql_tree)], tableau_tree_fn)
    or raises KS.SqlError when it cannot be split."""
    tree, where = KS.parse_formula(metric["sql"])
    if where is not None:
        tree = KS.apply_where(tree, where)
    parts, mapping = [], {}
    for n in _agg_nodes(tree):
        name, args, distinct = n[1], n[2], n[3]
        if name == "COUNTD" or (name == "COUNT" and distinct):
            # a distinct count is not additive: carry the counted key on the rows and count it in Tableau
            if len(args) != 1 or args[0][0] != "field":
                raise KS.SqlError("COUNT(DISTINCT ...) of an expression cannot be carried in the summary table")
            key = f"{metric['dataset']}__{args[0][1]}"
            parts.append((key, "KEY", args[0]))
            mapping[id(n)] = ("COUNTD", key)
            continue
        if name in ("MEDIAN", "PERCENTILE"):
            raise KS.SqlError(f"{name} cannot be split into additive parts")
        base = f"p_{metric['name']}_{len(parts) + 1}"
        if name == "AVG":
            parts.append((base + "s", "SUM", ("call", "SUM", args, False)))
            parts.append((base + "c", "COUNT", ("call", "COUNT", args, False)))
            mapping[id(n)] = ("avg", base + "s", base + "c")
        else:
            parts.append((base, name, n))
            mapping[id(n)] = (name, base)
    if not parts:
        raise KS.SqlError("the metric has no aggregate")
    return tree, parts, mapping


def tableau_tree(tree, mapping, cond):
    """The metric's Tableau formula over the mart: each aggregate becomes an aggregate of its part column."""
    def f(n):
        m = mapping.get(id(n))
        if m:
            if m[0] == "avg":
                return ("paren", ("bin", "/", ("call", "SUM", [cond(m[1])], False), ("call", "SUM", [cond(m[2])], False)))
            agg = "SUM" if m[0] in ("SUM", "COUNT") else m[0]  # COUNTD stays COUNTD (of the carried key)
            return ("call", agg, [cond(m[1])], False)
        return L.map_children(n, f)
    return f(tree)


def snapshot_cond(ds_name):
    """Rows of the latest snapshot period in view (INCLUDE adapts: latest overall on a card, each month on a trend)."""
    latest = ("lod", "INCLUDE", [], ("call", "MAX", [("if", [(("bin", "=", ("field", "fact"), ("str", f'"{ds_name}"')),
                                                               ("field", "period"))], None)], False))
    return lambda part: ("if", [(("bin", "=", ("field", "period"), latest), ("field", part))], None)


def build(plan):
    """Returns the mart spec: {sql, columns, dimensions, kpis [{id, name, metric, formula}], left_out, notes}."""
    dialect = plan["dialect"]
    ds_by = {d["name"]: d for d in plan["datasets"]}
    dims = mart_dimensions(plan)
    metrics = [m for m in plan["metrics"] if m["status"] == "ok"]
    by_name = {m["name"]: m for m in metrics}
    parts_by_ds, formulas, left_out = {}, {}, []
    for m in metrics:
        if m["scope"] != "dataset":
            continue
        try:
            tree, parts, mapping = decompose(m)
        except (KS.SqlError, L.ParseError) as e:
            left_out.append({"id": m.get("id"), "name": m["kpi_name"], "why": str(e)})
            continue
        ds = ds_by[m["dataset"]]
        cond = snapshot_cond(ds["name"]) if ds.get("snapshot") else (lambda p: ("field", p))
        formulas[m["name"]] = L.tab(L.normalize(tableau_tree(tree, mapping, cond)))
        parts_by_ds.setdefault(m["dataset"], []).extend(parts)
    # model (cross-dataset) metrics: their AGG(dataset.metric) parts, recombined
    for m in metrics:
        if m["scope"] != "model":
            continue
        refs = re.findall(r"AGG\s*\(\s*(\w+)\.(\w+)\s*\)", m["sql"])
        if not refs or any(r not in formulas for _, r in refs):
            left_out.append({"id": m.get("id"), "name": m["kpi_name"],
                             "why": "a part is not in the summary table: " + ", ".join(r for _, r in refs if r not in formulas)})
            continue
        text = re.sub(r"AGG\s*\(\s*\w+\.(\w+)\s*\)", lambda mm: f"[__part__{mm.group(1)}]", m["sql"])
        try:
            out = L.tab(L.normalize(L.parse(L.tokenize(text))))
        except Exception as e:  # noqa: BLE001
            left_out.append({"id": m.get("id"), "name": m["kpi_name"], "why": f"cannot rewrite: {e}"})
            continue
        formulas[m["name"]] = re.sub(r"\[__part__(\w+)\]", lambda mm: f"({formulas[mm.group(1)]})", out)

    # one SELECT per dataset that owns parts, then UNION ALL; KEY parts are grain columns, not sums
    key_cols = list(dict.fromkeys(p[0] for ps in parts_by_ds.values() for p in ps if p[1] == "KEY"))
    part_cols = list(dict.fromkeys(p[0] for ps in parts_by_ds.values() for p in ps if p[1] != "KEY"))
    txt = "TEXT" if dialect == "sqlite" else "varchar(255)"
    selects = []
    for ds_name, parts in parts_by_ds.items():
        ds = ds_by[ds_name]
        frm, alias = star_from(plan, ds_name)
        col = lambda n: f"f.{n}"  # noqa: E731 - metric SQL names the dataset's own columns
        tf = ds.get("time_field")
        period = month_expr(f"f.{tf}", dialect) if tf else "CAST(NULL AS date)"
        attrs = []
        for d in dims:
            a = "f" if d["table"] == ds_name else alias.get(d["table"])
            attrs.append(f"{a}.{d['column']}" if a else "CAST(NULL AS varchar(255))")
        mine = {p[0]: p for p in parts}
        keys = [f"CAST(f.{mine[k][2][1]} AS {txt})" if k in mine else f"CAST(NULL AS {txt})" for k in key_cols]
        vals = []
        for pc in part_cols:
            if pc in mine:
                vals.append(KS.sql_of(mine[pc][2], col))
            else:
                vals.append("CAST(NULL AS numeric)" if dialect != "sqlite" else "NULL")
        where = ""
        if ds.get("snapshot") and tf:
            # the last snapshot of each month only, so a month adds up once
            where = (f"\nWHERE f.{tf} IN (SELECT MAX(z.{tf}) FROM ({ds['select_sql']}) z "
                     f"GROUP BY {month_expr('z.' + tf, dialect)})")
        sel_cols = [f"'{ds_name}' AS fact", f"{period} AS period"]
        sel_cols += [f"{a} AS {d['name']}" for a, d in zip(attrs, dims)]
        sel_cols += [f"{v} AS {k}" for v, k in zip(keys, key_cols)]
        sel_cols += [f"{v} AS {pc}" for v, pc in zip(vals, part_cols)]
        group = ", ".join([period] + [a for a in attrs + keys if not a.startswith("CAST(NULL")])
        selects.append("SELECT " + ",\n       ".join(sel_cols) + f"\nFROM {frm}{where}\nGROUP BY {group}")
    sql = "\nUNION ALL\n".join(selects)
    kpis = []
    for m in metrics:
        if m["name"] in formulas:
            kpis.append({"id": m.get("id") or m["name"], "name": m["kpi_name"], "metric": m["name"],
                         "formula": formulas[m["name"]], "definition": m.get("definition"),
                         "snapshot": bool(m.get("snapshot")), "scope": m["scope"]})
    if dialect == "sqlite":
        sql = sql.replace("CAST(NULL AS varchar(255))", "NULL").replace("CAST(NULL AS date)", "NULL")
    return {"sql": sql, "dimensions": dims, "key_columns": key_cols, "part_columns": part_cols, "kpis": kpis,
            "left_out": left_out}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", required=True)
    ap.add_argument("-o", "--out-dir", required=True)
    args = ap.parse_args()
    with open(args.plan, encoding="utf-8") as f:
        plan = json.load(f)
    spec = build(plan)
    os.makedirs(args.out_dir, exist_ok=True)
    with open(os.path.join(args.out_dir, f"{plan['name']}_kpi_mart.sql"), "w", encoding="utf-8") as f:
        f.write(f"-- KPI summary table for '{plan['name']}' ({plan['dialect']}); one row per dataset x month x "
                f"dimension attributes\n{spec['sql']};\n")
    with open(os.path.join(args.out_dir, "kpi_mart.json"), "w", encoding="utf-8") as f:
        json.dump({k: v for k, v in spec.items() if k != "sql"}, f, indent=2)
    print(f"KPI summary table: {len(spec['kpis'])} KPIs, {len(spec['part_columns'])} part columns, "
          f"{len(spec['dimensions'])} dimension columns; {len(spec['left_out'])} left out")
    for x in spec["left_out"]:
        print(f"  left out {x['id']} {x['name']}: {x['why']}", file=sys.stderr)


if __name__ == "__main__":
    main()
