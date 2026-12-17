#!/usr/bin/env python3
"""
Compute every KPI of the semantic layer, for the artifact pages: the current
value, a monthly trend and breakdowns by the dimensions of its star. Runs the
semantic SQL itself (each dataset's SELECT as a subquery), so it works before
the views exist and for a direct-Hyper build too. Only reads.

Rules, all taken from semantic_plan.json, nothing project-specific:
  - snapshot metrics (semi-additive over a snapshot date): the value is at the
    latest snapshot; the trend takes each month's last snapshot
  - other dataset metrics: the value is over all rows; the trend is per month of
    the dataset's time field
  - model (cross-dataset) metrics: computed from their AGG(dataset.metric)
    parts, value and trend; no breakdowns
  - breakdowns: text dimensions of the fact and of the dimensions it looks up,
    with 2 to --max-members distinct values, at most --max-dims per KPI

Writes into --out-dir:
  kpi_snapshot.json   everything, for render_kpi_dashboard.py
  kpi_values.csv, kpi_trend.csv, kpi_breakdown.csv   the same as tidy tables
                      (datasets for a Claude "Data" dashboard)
  kpi_queries.sql     every query that was run, so each number can be traced

Usage:
    python build_kpi_snapshot.py --plan semantic/semantic_plan.json --env .env --out-dir artifacts/ \
        [--kpis kpis.json] [--max-dims 4] [--max-members 25] [--months 24]
"""
import argparse
import csv
import datetime as dt
import json
import math
import os
import re
import sqlite3
import sys
import warnings
from decimal import Decimal

import load_source

warnings.filterwarnings("ignore", message="pandas only supports SQLAlchemy")


def month_expr(col, dialect):
    return {"postgres": f"CAST(date_trunc('month', {col}) AS date)",
            "sqlserver": f"DATEFROMPARTS(YEAR({col}), MONTH({col}), 1)",
            "oracle": f"TRUNC({col}, 'MM')",
            "sqlite": f"strftime('%Y-%m-01', {col})"}[dialect]


class Runner:
    def __init__(self, env, plan):
        self.plan = plan
        self.dialect = plan["dialect"]
        self.log = []
        source = load_source.load_source_config(env)
        if source["source_type"] == "database":
            import db_connect
            self.conn = db_connect.connect(source["db_type"], source["cfg"])
        else:
            import pandas as pd
            self.conn = sqlite3.connect(":memory:")
            files_dir = source.get("files_dir") or os.path.dirname(os.path.abspath(env))
            for d in plan["datasets"]:
                p = os.path.join(files_dir, d["table"] + ".csv")
                if os.path.exists(p):
                    pd.read_csv(p).to_sql(d["table"], self.conn, index=False)

    def q(self, label, sql):
        self.log.append(f"-- {label}\n{sql};\n")
        cur = self.conn.cursor()
        try:
            cur.execute(sql)
            rows = cur.fetchall()
        except Exception:
            try:
                self.conn.rollback()
            except Exception:  # noqa: BLE001
                pass
            raise
        return [[_plain(v) for v in r] for r in rows]

    def close(self):
        self.conn.close()


def _plain(v):
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()[:10]
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    return v


def star_joins(plan, fact):
    """FROM clause joining the fact's SELECT with the SELECT of every dataset it looks up."""
    ds = {d["name"]: d for d in plan["datasets"]}
    members = plan["stars"].get(fact, [fact])
    alias = {fact: "f"}
    sql = f"({ds[fact]['select_sql']}) f"
    pending = [r for r in plan["relationships"] if r["from"] in members and r["to"] in members]
    while pending:
        progressed = False
        for r in list(pending):
            if r["from"] in alias and r["to"] not in alias:
                a = alias[r["to"]] = f"d{len(alias)}"
                cond = " AND ".join(f"{alias[r['from']]}.{x} = {a}.{y}" for x, y in zip(r["from_columns"], r["to_columns"]))
                sql += f"\nLEFT JOIN ({ds[r['to']]['select_sql']}) {a} ON {cond}"
                pending.remove(r)
                progressed = True
        if not progressed:
            break
    return sql, alias


def candidate_dims(plan, fact, alias):
    ds = {d["name"]: d for d in plan["datasets"]}
    out = []
    for name in plan["stars"].get(fact, [fact]):
        if name not in alias:
            continue
        for dim in ds[name]["dimensions"]:
            out.append((alias[name], dim, name))
    return out


def prefix_columns(sql, alias="f"):
    """Qualify the metric's bare column names with the fact alias (so they do not clash with lookups)."""
    import kpi_sql as KS
    return KS.rewrite_identifiers(sql, lambda n: n if "." in n else f"{alias}.{n}")


def dataset_metric(run, plan, m, args):
    ds = {d["name"]: d for d in plan["datasets"]}[m["dataset"]]
    expr = prefix_columns(m["sql"])
    frm, alias = star_joins(plan, m["dataset"])
    tf = m.get("time_field") or ds.get("time_field")
    snap = bool(m.get("snapshot")) and tf
    res = {"as_of": None, "value": None, "trend": [], "breakdowns": []}
    where_latest = f" WHERE f.{tf} = (SELECT MAX({tf}) FROM ({ds['select_sql']}) z)" if snap else ""
    res["value"] = run.q(f"{m['name']} value", f"SELECT {expr} FROM {frm}{where_latest}")[0][0]
    if tf:
        res["as_of"] = run.q(f"{m['name']} as of", f"SELECT MAX({tf}) FROM ({ds['select_sql']}) z")[0][0]
        mexpr = month_expr(f"f.{tf}", run.dialect)
        if snap:
            last = (f"SELECT MAX({tf}) AS d FROM ({ds['select_sql']}) z "
                    f"GROUP BY {month_expr(tf, run.dialect)}")
            sql = f"SELECT {mexpr} AS period, {expr} FROM {frm} WHERE f.{tf} IN ({last}) GROUP BY {mexpr} ORDER BY 1"
        else:
            sql = f"SELECT {mexpr} AS period, {expr} FROM {frm} WHERE f.{tf} IS NOT NULL GROUP BY {mexpr} ORDER BY 1"
        res["trend"] = [{"period": str(p)[:10], "value": v} for p, v in run.q(f"{m['name']} trend", sql)][-args.months:]
    dims_done = 0
    for a, dim, owner in candidate_dims(plan, m["dataset"], alias):
        if dims_done >= args.max_dims:
            break
        key = (owner, dim)
        if key not in args._card:
            args._card[key] = run.q(f"cardinality {owner}.{dim}",
                                    f"SELECT COUNT(DISTINCT {dim}) FROM ({[d for d in plan['datasets'] if d['name'] == owner][0]['select_sql']}) z")[0][0]
        if not (2 <= (args._card[key] or 0) <= args.max_members):
            continue
        rows = run.q(f"{m['name']} by {owner}.{dim}",
                     f"SELECT {a}.{dim} AS member, {expr} FROM {frm}{where_latest} GROUP BY {a}.{dim}")
        rows = [{"member": "(blank)" if r[0] is None else str(r[0]), "value": r[1]} for r in rows]
        rows.sort(key=lambda r: -(r["value"] or 0))
        label = dim.replace("_", " ")
        if owner != m["dataset"]:
            label = f"{label} ({owner.replace('_', ' ')})"
        res["breakdowns"].append({"dimension": f"{owner}.{dim}", "label": label, "rows": rows})
        dims_done += 1
    return res


def model_metric(run, plan, m, computed):
    refs = re.findall(r"AGG\s*\(\s*(\w+)\.(\w+)\s*\)", m["sql"])
    parts = {}
    for dsn, met in refs:
        r = computed.get(met)
        if not r or r.get("value") is None:
            raise ValueError(f"part {dsn}.{met} has no value")
        parts[met] = r

    def evaluate(values):
        expr = re.sub(r"AGG\s*\(\s*\w+\.(\w+)\s*\)", lambda mm: repr(float(values[mm.group(1)])), m["sql"])
        expr = re.sub(r"NULLIF\s*\(", "_nullif(", expr, flags=re.I)
        try:
            return eval(expr, {"__builtins__": {}}, {"_nullif": lambda a, b: None if a == b else a})  # noqa: S307
        except (TypeError, ZeroDivisionError):
            return None
    res = {"value": evaluate({k: v["value"] for k, v in parts.items()}),
           "as_of": max((v.get("as_of") or "") for v in parts.values()) or None, "breakdowns": [], "trend": []}
    trends = [{t["period"]: t["value"] for t in v["trend"]} for v in parts.values()]
    if trends and all(trends):
        common = sorted(set.intersection(*[set(t) for t in trends]))
        for p in common:
            vals = {k: {t["period"]: t["value"] for t in parts[k]["trend"]}[p] for k in parts}
            if all(v is not None for v in vals.values()):
                res["trend"].append({"period": p, "value": evaluate(vals)})
    res["note"] = ("Each month combines the parts' monthly values; a rolling-window part is the same in every "
                   "month, so read this trend with care.") if res["trend"] else None
    return res


def kpi_values(plan, env, metric_names=None):
    """Value and largest monthly value of each metric, for choosing number units (K / Mn / Bn) in Tableau.
    Aggregate queries only. Returns {metric name: {"value", "chart_max", "format"}}; metrics that fail are left out."""
    from types import SimpleNamespace
    args = SimpleNamespace(max_dims=0, max_members=0, months=120, _card={})
    run = Runner(env, plan)
    out, computed = {}, {}
    wanted = set(metric_names) if metric_names else None
    ok = [m for m in plan["metrics"] if m["status"] == "ok"]
    need = set()
    for m in ok:
        if wanted is None or m["name"] in wanted:
            need.add(m["name"])
            if m["scope"] == "model":
                need.update(x for _, x in re.findall(r"AGG\s*\(\s*(\w+)\.(\w+)\s*\)", m["sql"]))
    try:
        for m in sorted(ok, key=lambda m: m["scope"] == "model"):
            if m["name"] not in need:
                continue
            try:
                r = dataset_metric(run, plan, m, args) if m["scope"] == "dataset" else model_metric(run, plan, m, computed)
            except Exception:  # noqa: BLE001 - a value is a nicety for formatting; never fail the build for it
                continue
            computed[m["name"]] = r
            vals = [t["value"] for t in r["trend"] if isinstance(t.get("value"), (int, float))]
            v = r["value"]
            chart = v if (m.get("snapshot") or not vals) else max(vals, key=abs)
            out[m["name"]] = {"value": v, "chart_max": chart, "format": m.get("format") or fmt_kind(m)}
    finally:
        run.close()
    return out


def fmt_kind(m):
    text = f"{m['kpi_name']} {m.get('unit') or ''}".lower()
    if any(w in text for w in ("%", "percent", "rate", "ratio", "accuracy", "utilisation", "utilization", "share")):
        return "percent"
    if any(w in text for w in ("value", "cost", "currency", "revenue", "amount", "price", "spend")):
        return "amount"
    if re.search(r"days|dio|dso|dpo", text):
        return "days"
    if text.startswith("count") or re.search(r"\bitems?\b|\bnumber of\b|records", text):
        return "count"
    if re.search(r"turnover|turns|times", text):
        return "ratio"
    return "number"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", required=True)
    ap.add_argument("--env", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--kpis", help="kpis.json, for targets and units the plan does not carry")
    ap.add_argument("--max-dims", type=int, default=4)
    ap.add_argument("--max-members", type=int, default=25)
    ap.add_argument("--months", type=int, default=24)
    ap.add_argument("--include-helpers", action="store_true", help="also show metrics that have no KPI id")
    args = ap.parse_args()
    args._card = {}
    with open(args.plan, encoding="utf-8") as f:
        plan = json.load(f)
    os.makedirs(args.out_dir, exist_ok=True)
    run = Runner(args.env, plan)
    computed, out, failed = {}, [], []
    ordered = sorted([m for m in plan["metrics"] if m["status"] == "ok"], key=lambda m: m["scope"] == "model")
    for m in ordered:
        try:
            r = dataset_metric(run, plan, m, args) if m["scope"] == "dataset" else model_metric(run, plan, m, computed)
            computed[m["name"]] = r
            print(f"  {m['name']}: {r['value']}", file=sys.stderr)
        except Exception as e:  # noqa: BLE001 - one KPI failing must not stop the rest
            failed.append({"metric": m["name"], "kpi": m["kpi_name"], "error": str(e).strip().splitlines()[0][:300]})
            print(f"  FAILED {m['name']}: {failed[-1]['error']}", file=sys.stderr)
    run.close()

    for m in plan["metrics"]:
        if m["status"] != "ok" or m["name"] not in computed:
            continue
        if not m.get("id") and not args.include_helpers:
            continue
        r = computed[m["name"]]
        out.append({"id": m.get("id"), "name": m["kpi_name"], "metric": m["name"], "group": m.get("group"),
                    "dataset": m["dataset"] or "model", "definition": m.get("definition"), "sql": m["sql"],
                    "unit": m.get("unit"), "target": m.get("target"), "direction": m.get("direction"),
                    "format": m.get("format") or fmt_kind(m), "snapshot": bool(m.get("snapshot")),
                    "time_field": m.get("time_field"), "value": r["value"], "as_of": r.get("as_of"),
                    "trend": r["trend"], "breakdowns": r["breakdowns"], "note": r.get("note"),
                    "source_ref": m.get("source_ref")})
    not_in = [{"id": m.get("id"), "name": m["kpi_name"], "why": "; ".join(m["errors"])}
              for m in plan["metrics"] if m["status"] != "ok"]
    snap = {"model": plan["name"], "generated": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "as_of": max((k["as_of"] or "" for k in out), default="") or None, "kpis": out,
            "not_in_model": not_in, "failed": failed}
    with open(os.path.join(args.out_dir, "kpi_snapshot.json"), "w", encoding="utf-8") as f:
        json.dump(snap, f, indent=2, default=str)
    with open(os.path.join(args.out_dir, "kpi_queries.sql"), "w", encoding="utf-8") as f:
        f.write(f"-- Queries run by build_kpi_snapshot.py for '{plan['name']}' ({plan['dialect']}), "
                f"{snap['generated']}\n\n" + "\n".join(run.log))
    with open(os.path.join(args.out_dir, "kpi_values.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["kpi_id", "kpi", "group", "value", "as_of", "format", "direction", "target", "definition"])
        for k in out:
            w.writerow([k["id"], k["name"], k["group"], k["value"], k["as_of"], k["format"], k["direction"],
                        k["target"], k["definition"]])
    with open(os.path.join(args.out_dir, "kpi_trend.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["kpi_id", "kpi", "period", "value"])
        for k in out:
            for t in k["trend"]:
                w.writerow([k["id"], k["name"], t["period"], t["value"]])
    with open(os.path.join(args.out_dir, "kpi_breakdown.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["kpi_id", "kpi", "dimension", "member", "value"])
        for k in out:
            for b in k["breakdowns"]:
                for r in b["rows"]:
                    w.writerow([k["id"], k["name"], b["label"], r["member"], r["value"]])
    print(f"{len(out)} KPIs computed, {len(failed)} failed, {len(not_in)} not in the model. "
          f"Written to {args.out_dir}")


if __name__ == "__main__":
    main()
