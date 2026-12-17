#!/usr/bin/env python3
"""
Build the Tableau data sources from the semantic layer (semantic_plan.json).

One data source per fact dataset ("star"): the fact plus the dimensions it
looks up many-to-one, joined fact-first with LEFT joins, so fact rows are never
dropped by a missing lookup and never repeated by another fact. Each star gets
its KPIs (the semantic metrics of that fact, translated to Tableau) as
calculated fields.

--mode views   live connection to the semantic views (create them first with
               apply_sql.py). Database sources only.
--mode hyper   run each dataset's SELECT (the same SQL as the views) and load
               the rows into a .hyper extract; nothing is created in the
               database. Works for database and files sources.

Output, per star, in <out-dir>/<fact>/:
    <name>_<fact>.tds / .tdsx   (+ .hyper in hyper mode)
    calcs.json, kpis.json       KPI fields (tableau-development-v2 reads these)
    kpi_values.json             today's value of each KPI, used only to pick K / Mn / Bn number units
    KPI_calculated_fields.md    which KPIs made it in, which did not and why
    <name>_<fact>.log.txt

Usage:
    python build_semantic_datasource.py --plan semantic/semantic_plan.json --env .env \
        --mode views|hyper --out-dir datasources/ [--facts f1,f2] [--join-type left|erd] \
        [--kpis kpis.json --overrides overrides.json]
"""
import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import uuid
import warnings

import build_tds
import build_tdsx
import db_connect
import load_source

warnings.filterwarnings("ignore", message="pandas only supports SQLAlchemy")
HERE = os.path.dirname(os.path.abspath(__file__))
ID_TOKENS = {"id", "key", "code", "uuid", "guid", "no", "num", "number", "sku"}


def is_id(name):
    toks = [t for t in re.split(r"[^a-z0-9]+", name.lower()) if t]
    return bool(toks) and toks[-1] in ID_TOKENS


def cols_meta(dataset):
    out = []
    for c in dataset["columns"]:
        dt = c["datatype"] or "string"
        if dt in ("real", "integer") and not is_id(c["name"]):
            role, typ = "measure", "quantitative"
        elif dt in ("date", "datetime"):
            role, typ = "dimension", "ordinal"
        else:
            role, typ = "dimension", "nominal"
        out.append({"name": c["name"], "original_name": c["name"], "tableau_datatype": dt, "role": role, "type": typ})
    return out


def star_erd(plan, members, join_type):
    rels = []
    erd_join = {}
    for r in plan["relationships"]:
        if r["from"] in members and r["to"] in members:
            for a, b in zip(r["from_columns"], r["to_columns"]):
                rels.append({"from_table": r["from"], "from_column": a, "to_table": r["to"], "to_column": b,
                             "join_type": "left" if join_type == "left" else erd_join.get((r["from"], r["to"]), "inner"),
                             "cardinality": r.get("cardinality"), "description": None})
                break  # Tableau's simple join tree takes one clause per table pair
    return {"tables": list(members), "relationships": rels}


def tableau_kpis(plan, fact, overrides_doc=None):
    """KPIs for one star: the fact's own metrics (SQL, which translate_kpis reads like dictionary logic).
    Returns (kpis_doc, skipped [(name, reason)])."""
    by_name = {m["name"]: m for m in plan["metrics"] if m["status"] == "ok"}
    kpis, skipped = [], []
    for m in plan["metrics"]:
        if m["status"] != "ok":
            skipped.append((m["kpi_name"], "not in the semantic model yet: " + "; ".join(m["errors"])))
            continue
        if m["scope"] == "dataset" and m["dataset"] != fact:
            continue
        sql = m["sql"]
        if m["scope"] == "model":
            refs = re.findall(r"AGG\s*\(\s*(\w+)\.(\w+)\s*\)", sql)
            if any(ds != fact for ds, _ in refs):
                others = sorted({ds for ds, _ in refs if ds != fact})
                if any(ds == fact for ds, _ in refs) or not refs:
                    skipped.append((m["kpi_name"], f"cross-fact KPI (also needs {', '.join(others)}): it is in the "
                                    "semantic model and the artifact pages; in Tableau it needs blending"))
                continue
            sql = re.sub(r"AGG\s*\(\s*\w+\.(\w+)\s*\)",
                         lambda mm: f"[{by_name[mm.group(1)]['kpi_name']}]" if mm.group(1) in by_name else mm.group(0),
                         sql)
        kpis.append({"id": m.get("id") or m["name"], "name": m["kpi_name"], "metric": m["name"], "formula_raw": sql,
                     "tableau_formula": None, "definition": m.get("definition"),
                     "source_ref": m.get("source_ref"), "datatype": m.get("datatype"),
                     "notes": [n for n in m.get("notes", []) if not n.startswith("hand-written")]})
    if overrides_doc:  # explicit Tableau formulas win
        for k in kpis:
            ov = overrides_doc.get(str(k["id"])) or overrides_doc.get(k["name"]) or {}
            if ov.get("tableau_formula"):
                k["tableau_formula"] = ov["tableau_formula"]
    return {"source": "semantic_plan.json", "kpis": kpis}, skipped


def run(cmd):
    r = subprocess.run([sys.executable] + cmd, capture_output=True, text=True, cwd=HERE)
    return r.returncode, (r.stdout + r.stderr).strip()


def files_select(plan, files_dir, sql):
    """Run a dataset SELECT over CSV files by loading them into an in-memory SQLite database."""
    import pandas as pd
    con = sqlite3.connect(":memory:")
    for d in plan["datasets"]:
        p = os.path.join(files_dir, d["table"] + ".csv")
        if os.path.exists(p):
            pd.read_csv(p).to_sql(d["table"], con, index=False)
    df = pd.read_sql(sql, con)
    con.close()
    return df


def _page_sql(dialect, sql, key, size, after):
    where = f" WHERE q.{key} > %s" if after is not None else ""
    if dialect == "sqlserver":
        return f"SELECT TOP {size} * FROM ({sql}) q{where.replace('%s', '?')} ORDER BY q.{key}"
    if dialect == "oracle":
        return f"SELECT * FROM ({sql}) q{where.replace('%s', ':1')} ORDER BY q.{key} FETCH FIRST {size} ROWS ONLY"
    return f"SELECT * FROM ({sql}) q{where} ORDER BY q.{key} LIMIT {size}"


def read_paged(env, dialect, sql, pk, label, size, retries=3):
    """Read one dataset SELECT into a DataFrame. With a single-column primary key it reads in
    key-ordered pages (keyset paging); each page is retried on a fresh connection if it fails.
    Without one it reads in one go, retried the same way."""
    import time
    import pandas as pd
    import db_connect
    db_type, cfg = db_connect.load_env(env)
    conn = [None]

    def fetch(q, params):
        for attempt in range(1, retries + 1):
            try:
                if conn[0] is None:
                    conn[0] = db_connect.connect(db_type, cfg)
                cur = conn[0].cursor()
                cur.execute(q, params) if params else cur.execute(q)
                cols = [d[0] for d in cur.description]
                return pd.DataFrame.from_records(cur.fetchall(), columns=cols, coerce_float=True)
            except Exception as e:  # noqa: BLE001 - network drops surface as many driver errors
                try:
                    conn[0].close()
                except Exception:  # noqa: BLE001
                    pass
                conn[0] = None
                if attempt == retries:
                    raise
                print(f"    {label}: page failed ({str(e).strip().splitlines()[0][:120]}); retry {attempt}", file=sys.stderr)
                time.sleep(3 * attempt)

    t0 = time.time()
    try:
        if len(pk) != 1:
            return fetch(sql, None)
        key, parts, after = pk[0], [], None
        while True:
            df = fetch(_page_sql(dialect, sql, key, size, after), (after,) if after is not None else None)
            if df.empty:
                break
            parts.append(df)
            after = df[key].iloc[-1]
            if hasattr(after, "item"):
                after = after.item()
            n = sum(len(x) for x in parts)
            print(f"    {label}: {n:,} rows ({time.time() - t0:.0f}s)", file=sys.stderr)
            if len(df) < size:
                break
        parts = [p for p in parts if not p.empty]
        return pd.concat(parts, ignore_index=True) if parts else fetch(sql, None)
    finally:
        if conn[0] is not None:
            conn[0].close()


def build_star(plan, fact, args, source, overrides_doc):
    members = plan["stars"][fact]
    ds_by = {d["name"]: d for d in plan["datasets"]}
    name = f"{plan['name']}_{fact}"
    folder = os.path.join(args.out_dir, fact)
    os.makedirs(folder, exist_ok=True)
    tds_base = os.path.join(folder, name + "_base.tds")
    tds_final = os.path.join(folder, name + ".tds")
    log = [f"Data source {name} ({args.mode} mode): fact {fact}, lookups {members[1:] or '-'}"]
    erd = star_erd(plan, members, args.join_type)
    for r in erd["relationships"]:
        log.append(f"  join {r['join_type']}: {r['from_table']}.{r['from_column']} = {r['to_table']}.{r['to_column']}")

    hyper_path = None
    if args.mode == "views":
        if source["source_type"] != "database":
            raise ValueError("views mode needs a database source; use --mode hyper for files")
        db_type, cfg = source["db_type"], source["cfg"]
        conn_id = f"{db_type}." + uuid.uuid4().hex[:8]
        vs = plan["views_schema"]

        def table_ref(t):
            ref = f"[{vs}].[{ds_by[t]['view']}]" if vs else f"[{ds_by[t]['view']}]"
            return f"<relation connection='{conn_id}' name={build_tds.esc(t)} table={build_tds.esc(ref)} type='table' />"
        attrs = db_connect.public_connection_attrs(db_type, cfg)
        attr_xml = " ".join(f"{k}={build_tds.esc(v)}" for k, v in attrs.items())
        named = (f"<named-connection name='{conn_id}' caption={build_tds.esc(attrs.get('dbname') or db_type)}>"
                 f"<connection authentication='sql' class={build_tds.esc(db_type)} {attr_xml} /></named-connection>")
        if len(members) == 1:
            relation = table_ref(fact)
            columns = cols_meta(ds_by[fact])
        else:
            relation = build_tds.build_join_tree(members, erd["relationships"], table_ref)
            columns = build_tds.dedupe_columns([(t, c) for t in members for c in cols_meta(ds_by[t])])
        build_tds._assemble_tds(name, named, relation, columns, tds_base)
    else:
        import build_hyper
        import build_log
        hyper_path = os.path.join(folder, name + ".hyper")
        blog = build_log.BuildLog()
        tmp = None
        if source["source_type"] == "database":
            # read each table in key-ordered pages (retrying a page on a dropped connection) and
            # stage it, so a slow link or a pooler time limit cannot sink a large extract
            tmp = tempfile.mkdtemp()
            manifest = {}
            for t in members:
                df = read_paged(args.env, plan["dialect"], ds_by[t]["select_sql"], ds_by[t].get("primary_key") or [],
                                t, args.page_size)
                p = os.path.join(tmp, t + ".pkl")
                df.to_pickle(p)
                manifest[t] = {"file": p}
            env_file = None
        else:
            tmp = tempfile.mkdtemp()
            files_dir = source.get("files_dir") or os.path.dirname(os.path.abspath(args.env))
            manifest = {}
            for t in members:
                df = files_select(plan, files_dir, ds_by[t]["select_sql"])
                p = os.path.join(tmp, t + ".pkl")
                df.to_pickle(p)
                manifest[t] = {"file": p}
            env_file = None
        schema_out = build_hyper.build(manifest, hyper_path, blog, env_file=env_file,
                                       erd=erd if len(members) > 1 else None)
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
        for t in members:
            if t not in schema_out:
                why = next((r["message"] for r in blog.tables if r["name"] == t and r.get("message")), "see the build log")
                raise ValueError(f"table {t} was not written to the extract: {why}")
            log.append(f"  extract {t}: {schema_out[t]['row_count']:,} rows")
        build_tds.build_tds(hyper_path, erd if len(members) > 1 else None, fact if len(members) == 1 else None,
                            tds_base)

    # KPIs -> calculated fields
    kpis_doc, skipped = tableau_kpis(plan, fact, overrides_doc)
    kpis_path = os.path.join(folder, "kpis.json")
    with open(kpis_path, "w", encoding="utf-8") as f:
        json.dump(kpis_doc, f, indent=2)
    calcs_path = os.path.join(folder, "calcs.json")
    n_ok = 0
    if kpis_doc["kpis"]:
        code, out = run(["translate_kpis.py", "--kpis", kpis_path, "--schema", tds_base, "-o", calcs_path,
                         "--report-md", os.path.join(folder, "KPI_calculated_fields.md")])
        if code != 0:
            raise ValueError(f"translate_kpis failed: {out[-800:]}")
        with open(calcs_path, encoding="utf-8") as f:
            calcs = json.load(f)
        n_ok = sum(1 for c in calcs["calcs"] if c["kind"] == "kpi" and c["status"] == "ok")
        for c in calcs["calcs"]:
            if c["kind"] == "kpi" and c["status"] != "ok":
                skipped.append((c["name"], f"Tableau formula {c['status']}: {'; '.join(c['errors'])}"))
        code, out = run(["inject_calcs.py", "--tds", tds_base, "--calcs", calcs_path, "-o", tds_final])
        if code != 0:
            raise ValueError(f"inject_calcs failed: {out[-800:]}")
        os.remove(tds_base)
    else:
        os.replace(tds_base, tds_final)
    log.append(f"  KPI calculated fields: {n_ok} of {len(kpis_doc['kpis'])} for this fact")
    not_in_model = [nm for nm, why in skipped if why.startswith("not in the semantic model")]
    if not_in_model:
        log.append(f"  {len(not_in_model)} KPI(s) are not in the semantic model yet (see KPI_semantic_report.md): "
                   + ", ".join(not_in_model))
    for nm, why in skipped:
        if not why.startswith("not in the semantic model"):
            log.append(f"  not in this data source: {nm} -- {why}")

    tdsx = os.path.splitext(tds_final)[0] + ".tdsx"
    if hyper_path:
        build_tdsx.package_with_hyper(tds_final, hyper_path, tdsx)
    else:
        build_tdsx.package_tds_only(tds_final, tdsx)
    shutil.copy(args.plan, os.path.join(folder, "semantic_plan.json"))
    if not args.no_values and kpis_doc["kpis"]:
        # today's value of each KPI, so the workbook can show numbers in K / Mn / Bn (aggregate queries only)
        try:
            import build_kpi_snapshot
            vals = build_kpi_snapshot.kpi_values(plan, args.env, [k["metric"] for k in kpis_doc["kpis"]])
            rows = [{"id": k["id"], "name": k["name"], **vals[k["metric"]]} for k in kpis_doc["kpis"] if k["metric"] in vals]
            with open(os.path.join(folder, "kpi_values.json"), "w", encoding="utf-8") as f:
                json.dump({"kpi_values": rows}, f, indent=2, default=str)
            log.append(f"  KPI values for number formats: {len(rows)} of {len(kpis_doc['kpis'])} (kpi_values.json)")
        except Exception as e:  # noqa: BLE001 - formatting help only
            log.append(f"  KPI values not computed ({str(e).splitlines()[0][:150]}); numbers keep the default format")
    log.append(f"  written {tdsx}")
    with open(os.path.join(folder, name + ".log.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(log) + "\n")
    return {"fact": fact, "tdsx": tdsx, "tds": tds_final, "hyper": hyper_path, "kpis_ok": n_ok,
            "kpis_total": len(kpis_doc["kpis"]), "skipped": skipped, "log": log}


def mart_plan(plan, spec):
    """The semantic plan as the dashboards see it on the KPI summary table: filters and visual dimensions point
    at the summary table's own columns, and no dataset is a snapshot (the KPI formulas handle that)."""
    import copy
    p = copy.deepcopy(plan)
    col = {(d["table"], d["column"]): d["name"] for d in spec["dimensions"]}
    filters = []
    for f in plan.get("filters", []):
        if f.get("time"):
            target = {"table": "kpi_mart", "column": "period", "snapshot": False}
        else:
            st = next(iter(f["stars"].values()))
            name = col.get((st["table"], st["column"]))
            if not name:
                continue
            target = {"table": "kpi_mart", "column": name}
        filters.append({**f, "stars": {"kpi_mart": target}})
    p["filters"] = filters
    for d in p.get("dashboards", []):
        for v in d.get("visuals", []):
            for k in ("by", "color"):
                v[k] = [col.get(tuple(r.split(".", 1)), r) for r in v.get(k) or []]
    p["datasets"] = [{"name": "kpi_mart", "time_field": "period", "snapshot": False}]
    p["kpi_mart"] = {k: v for k, v in spec.items() if k != "sql"}
    return p


def build_mart(plan, args, source):
    """The KPI summary table as one data source (no joins): every KPI as a calculated field over the part columns."""
    import hashlib
    import build_kpi_mart
    spec = build_kpi_mart.build(plan)
    name = f"{plan['name']}_kpi_mart"
    folder = os.path.join(args.out_dir, "kpi_mart")
    os.makedirs(folder, exist_ok=True)
    tds_base = os.path.join(folder, name + "_base.tds")
    tds_final = os.path.join(folder, name + ".tds")
    log = [f"Data source {name} ({args.mode} mode): KPI summary table, {len(spec['kpis'])} KPIs"]
    meta = [{"name": "fact", "original_name": "fact", "tableau_datatype": "string", "role": "dimension", "type": "nominal"},
            {"name": "period", "original_name": "period", "tableau_datatype": "date", "role": "dimension", "type": "ordinal"}]
    meta += [{"name": d["name"], "original_name": d["name"], "tableau_datatype": "string", "role": "dimension",
              "type": "nominal"} for d in spec["dimensions"]]
    meta += [{"name": c, "original_name": c, "tableau_datatype": "string", "role": "dimension", "type": "nominal"}
             for c in spec.get("key_columns", [])]
    meta += [{"name": c, "original_name": c, "tableau_datatype": "real", "role": "measure", "type": "quantitative"}
             for c in spec["part_columns"]]
    hyper_path = None
    if args.mode == "views":
        if source["source_type"] != "database":
            raise ValueError("views mode needs a database source; use --mode hyper for files")
        db_type, cfg = source["db_type"], source["cfg"]
        conn_id = f"{db_type}." + uuid.uuid4().hex[:8]
        vs = plan["views_schema"]
        view = plan.get("view_prefix", "v_") + "kpi_mart"
        ref = f"[{vs}].[{view}]" if vs else f"[{view}]"
        relation = f"<relation connection='{conn_id}' name='kpi_mart' table={build_tds.esc(ref)} type='table' />"
        attrs = db_connect.public_connection_attrs(db_type, cfg)
        attr_xml = " ".join(f"{k}={build_tds.esc(v)}" for k, v in attrs.items())
        named = (f"<named-connection name='{conn_id}' caption={build_tds.esc(attrs.get('dbname') or db_type)}>"
                 f"<connection authentication='sql' class={build_tds.esc(db_type)} {attr_xml} /></named-connection>")
        build_tds._assemble_tds(name, named, relation, meta, tds_base)
    else:
        import build_hyper
        import build_log
        hyper_path = os.path.join(folder, name + ".hyper")
        tmp = tempfile.mkdtemp()
        order = ", ".join(["fact", "period"] + [d["name"] for d in spec["dimensions"]] + spec.get("key_columns", []))
        if source["source_type"] == "database":
            numbered = f"SELECT ROW_NUMBER() OVER (ORDER BY {order}) AS mart_row, m.* FROM ({spec['sql']}) m"
            df = read_paged(args.env, plan["dialect"], numbered, ["mart_row"], "kpi_mart", args.page_size)
            df = df.drop(columns=["mart_row"])
        else:
            files_dir = source.get("files_dir") or os.path.dirname(os.path.abspath(args.env))
            df = files_select(plan, files_dir, spec["sql"])
        p = os.path.join(tmp, "kpi_mart.pkl")
        df.to_pickle(p)
        blog = build_log.BuildLog()
        schema_out = build_hyper.build({"kpi_mart": {"file": p}}, hyper_path, blog)
        shutil.rmtree(tmp, ignore_errors=True)
        if "kpi_mart" not in schema_out:
            why = next((r["message"] for r in blog.tables if r.get("message")), "see the build log")
            raise ValueError(f"the KPI summary table was not written to the extract: {why}")
        log.append(f"  extract kpi_mart: {schema_out['kpi_mart']['row_count']:,} rows")
        build_tds.build_tds(hyper_path, None, "kpi_mart", tds_base)
    calcs = []
    for k in spec["kpis"]:
        digits = str(int(hashlib.sha1(("kpi_mart|" + k["metric"]).encode()).hexdigest(), 16))[:16]
        calcs.append({"kind": "kpi", "id": k["id"], "name": k["name"], "internal_name": f"Calculation_{digits}",
                      "formula": k["formula"], "datatype": "real", "role": "measure", "type": "quantitative",
                      "definition": k.get("definition"), "status": "ok", "notes": [], "errors": []})
    calcs_path = os.path.join(folder, "calcs.json")
    with open(calcs_path, "w", encoding="utf-8") as f:
        json.dump({"source": "kpi_mart", "calcs": calcs}, f, indent=2)
    code, out = run(["inject_calcs.py", "--tds", tds_base, "--calcs", calcs_path, "-o", tds_final])
    if code != 0:
        raise ValueError(f"inject_calcs failed: {out[-800:]}")
    os.remove(tds_base)
    log.append(f"  KPI calculated fields: {len(calcs)}")
    for x in spec["left_out"]:
        log.append(f"  not in the summary table: {x['name']} -- {x['why']}")
    tdsx = os.path.splitext(tds_final)[0] + ".tdsx"
    if hyper_path:
        build_tdsx.package_with_hyper(tds_final, hyper_path, tdsx)
    else:
        build_tdsx.package_tds_only(tds_final, tdsx)
    with open(os.path.join(folder, "semantic_plan.json"), "w", encoding="utf-8") as f:
        json.dump(mart_plan(plan, spec), f, indent=2, default=str)
    if not args.no_values:
        try:
            import build_kpi_snapshot
            vals = build_kpi_snapshot.kpi_values(plan, args.env, [k["metric"] for k in spec["kpis"]])
            rows = [{"id": k["id"], "name": k["name"], **vals[k["metric"]]} for k in spec["kpis"] if k["metric"] in vals]
            with open(os.path.join(folder, "kpi_values.json"), "w", encoding="utf-8") as f:
                json.dump({"kpi_values": rows}, f, indent=2, default=str)
            log.append(f"  KPI values for number formats: {len(rows)} of {len(spec['kpis'])}")
        except Exception as e:  # noqa: BLE001
            log.append(f"  KPI values not computed ({str(e).splitlines()[0][:150]})")
    log.append(f"  written {tdsx}")
    with open(os.path.join(folder, name + ".log.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(log) + "\n")
    return {"fact": "kpi_mart", "tdsx": tdsx, "tds": tds_final, "hyper": hyper_path, "kpis_ok": len(calcs),
            "kpis_total": len(calcs), "skipped": [(x["name"], x["why"]) for x in spec["left_out"]], "log": log}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", required=True)
    ap.add_argument("--env", required=True)
    ap.add_argument("--mode", choices=["views", "hyper"], required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--facts", help="comma-separated fact datasets (default: all)")
    ap.add_argument("--join-type", choices=["left", "erd"], default="left",
                    help="left (default): keep every fact row; erd: use the ERD's join types")
    ap.add_argument("--no-values", action="store_true",
                    help="skip computing today's KPI values (used only to pick K / Mn / Bn number units)")
    ap.add_argument("--page-size", type=int, default=20000,
                    help="rows per page when reading a database table for an extract (default 20000)")
    ap.add_argument("--overrides", help="overrides.json: a tableau_formula there wins over the translated SQL")
    args = ap.parse_args()
    with open(args.plan, encoding="utf-8") as f:
        plan = json.load(f)
    overrides_doc = None
    if args.overrides:
        with open(args.overrides, encoding="utf-8") as f:
            overrides_doc = json.load(f)
    source = load_source.load_source_config(args.env)
    facts = args.facts.split(",") if args.facts else list(plan["stars"]) + (["kpi_mart"] if plan.get("kpi_mart") else [])
    results, failed = [], []
    for fact in facts:
        try:
            if fact.strip() == "kpi_mart":
                res = build_mart(plan, args, source)
            else:
                res = build_star(plan, fact.strip(), args, source, overrides_doc)
            results.append(res)
            print("\n".join(res["log"]))
        except Exception as e:  # noqa: BLE001 - one star failing should not stop the others
            failed.append((fact, str(e)))
            print(f"ERROR building {fact}: {e}", file=sys.stderr)
    with open(os.path.join(args.out_dir, "datasources.json"), "w", encoding="utf-8") as f:
        json.dump({"mode": args.mode, "built": results, "failed": failed}, f, indent=2, default=str)
    print(f"\n{len(results)} data source(s) built, {len(failed)} failed. Summary: "
          f"{os.path.join(args.out_dir, 'datasources.json')}")
    sys.exit(1 if failed and not results else 0)


if __name__ == "__main__":
    main()
