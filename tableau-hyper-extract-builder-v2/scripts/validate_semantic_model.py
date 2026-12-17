#!/usr/bin/env python3
"""
Check an Apache Ossie semantic model (YAML or JSON) before anything is built from it.

1. JSON Schema: assets/ossie/ossie-schema.json (the bundled copy of the official schema)
2. Names: datasets, relationships, model metrics unique; within a dataset, fields and metrics
   share one namespace
3. References: relationship datasets and columns exist; primary keys are declared fields;
   dataset metrics use only their own fields (no AGG); model metrics use AGG(dataset.metric)
   with metrics that exist
4. Join paths: from any dataset, at most one directed path to another (no ambiguity)
5. SQL syntax with sqlglot, when it is installed (optional: pip install sqlglot)
6. Optionally the official validator: --official <ossie repo>/validation/validate.py

Exit code 0 = passed (warnings allowed), 1 = errors.

Usage:
    python validate_semantic_model.py model.ossie.yaml [--official path/to/validate.py] [--json report.json]
"""
import argparse
import collections
import json
import os
import re
import subprocess
import sys

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
SCHEMA = os.path.join(HERE, "..", "assets", "ossie", "ossie-schema.json")
sys.path.insert(0, HERE)
import kpi_sql as KS  # noqa: E402

AGG_RE = re.compile(r"AGG\s*\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*\.\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)", re.I)


def check(model):
    errors, warnings = [], []
    # 1. schema
    try:
        import jsonschema
        with open(SCHEMA, encoding="utf-8") as f:
            schema = json.load(f)
        v = jsonschema.Draft202012Validator(schema)
        for e in sorted(v.iter_errors(model), key=lambda e: list(e.path)):
            loc = "/".join(str(p) for p in e.path)
            errors.append(f"schema: {loc or '(root)'}: {e.message[:300]}")
    except ImportError:
        warnings.append("jsonschema is not installed; schema check skipped (pip install jsonschema)")

    datasets = {d.get("name"): d for d in model.get("datasets", [])}
    if len(datasets) != len(model.get("datasets", [])):
        errors.append("dataset names are not unique")
    fields = {n: {f.get("name") for f in d.get("fields", [])} for n, d in datasets.items()}
    metrics = {n: {m.get("name") for m in d.get("metrics", [])} for n, d in datasets.items()}
    for n, d in datasets.items():
        names = [f.get("name") for f in d.get("fields", [])] + [m.get("name") for m in d.get("metrics", [])]
        dup = [x for x, c in collections.Counter(names).items() if c > 1]
        if dup:
            errors.append(f"dataset {n}: duplicate field/metric names {dup}")
        for k in d.get("primary_key", []) or []:
            if k not in fields[n]:
                errors.append(f"dataset {n}: primary key {k} is not a field")
        for m in d.get("metrics", []):
            sql = (m.get("expression") or {}).get("sql", "")
            if AGG_RE.search(sql):
                errors.append(f"dataset {n}: metric {m['name']} uses AGG(); that belongs in model metrics")
            for _, _, ident in KS.scan_identifiers(sql):
                base = ident.split(".")[-1]
                if base not in fields[n]:
                    errors.append(f"dataset {n}: metric {m['name']} references unknown field '{ident}'")
        for f in d.get("fields", []):
            sql = (f.get("expression") or {}).get("sql", "")
            if sql != f.get("name") and not re.fullmatch(r"[0-9.]+", sql.strip()):
                warnings.append(f"dataset {n}: field {f['name']} has expression '{sql}' (expected the view column)")

    rel_names = [r.get("name") for r in model.get("relationships", [])]
    if len(set(rel_names)) != len(rel_names):
        errors.append("relationship names are not unique")
    adj = collections.defaultdict(list)
    for r in model.get("relationships", []):
        a, b = r.get("from"), r.get("to")
        for side, ds, cols in (("from", a, r.get("from_columns", [])), ("to", b, r.get("to_columns", []))):
            if ds not in datasets:
                errors.append(f"relationship {r.get('name')}: {side} dataset '{ds}' does not exist")
                continue
            for c in cols:
                if c not in fields[ds]:
                    errors.append(f"relationship {r.get('name')}: column {ds}.{c} is not a field")
        if len(r.get("from_columns", [])) != len(r.get("to_columns", [])):
            errors.append(f"relationship {r.get('name')}: from_columns and to_columns differ in length")
        if r.get("cardinality", "ManyToOne") == "OneToMany":
            a, b = b, a
        adj[a].append(b)
    for start in list(adj):
        count = collections.Counter()
        stack = [(start, (start,))]
        while stack:
            cur, path = stack.pop()
            for nxt in adj.get(cur, []):
                if nxt in path:
                    errors.append(f"join cycle: {' -> '.join(path + (nxt,))}")
                    stack = []
                    break
                count[nxt] += 1
                if count[nxt] == 2:
                    errors.append(f"ambiguous join path: {start} reaches {nxt} by more than one path")
                stack.append((nxt, path + (nxt,)))

    model_metric_names = [m.get("name") for m in model.get("metrics", []) or []]
    if len(set(model_metric_names)) != len(model_metric_names):
        errors.append("model metric names are not unique")
    for m in model.get("metrics", []) or []:
        sql = (m.get("expression") or {}).get("sql", "")
        refs = AGG_RE.findall(sql)
        if not refs:
            warnings.append(f"model metric {m['name']} has no AGG(dataset.metric) reference")
        for ds, met in refs:
            if ds not in datasets:
                errors.append(f"model metric {m['name']}: dataset '{ds}' does not exist")
            elif met not in metrics[ds]:
                errors.append(f"model metric {m['name']}: '{ds}.{met}' is not a metric of {ds}")

    # 5. SQL syntax
    try:
        import sqlglot
        exprs = [(f"{d['name']}.{x['name']}", (x.get("expression") or {}).get("sql", ""))
                 for d in model.get("datasets", []) for x in d.get("metrics", [])]
        exprs += [(f"model.{x['name']}", AGG_RE.sub(lambda mm: f"agg_{mm.group(1)}_{mm.group(2)}",
                                                     (x.get("expression") or {}).get("sql", "")))
                  for x in model.get("metrics", []) or []]
        for name, sql in exprs:
            try:
                sqlglot.parse_one(f"SELECT {sql}")
            except Exception as e:  # noqa: BLE001
                errors.append(f"SQL syntax in {name}: {str(e).splitlines()[0][:200]}")
    except ImportError:
        warnings.append("sqlglot is not installed; SQL syntax not checked (pip install sqlglot)")
    return errors, warnings


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("model")
    ap.add_argument("--official", help="path to the Ossie repository's validation/validate.py")
    ap.add_argument("--json", help="write the result as JSON")
    args = ap.parse_args()
    with open(args.model, encoding="utf-8") as f:
        model = yaml.safe_load(f) if args.model.lower().endswith((".yaml", ".yml")) else json.load(f)
    errors, warnings = check(model)
    official = None
    if args.official:
        r = subprocess.run([sys.executable, args.official, args.model], capture_output=True, text=True)
        official = {"exit_code": r.returncode, "output": (r.stdout + r.stderr)[-4000:]}
        if r.returncode != 0:
            errors.append("official Ossie validator failed (see its output)")
    n_fields = sum(len(d.get("fields", [])) for d in model.get("datasets", []))
    n_metrics = sum(len(d.get("metrics", [])) for d in model.get("datasets", [])) + len(model.get("metrics", []) or [])
    print(f"{os.path.basename(args.model)}: {len(model.get('datasets', []))} datasets, {n_fields} fields, "
          f"{n_metrics} metrics, {len(model.get('relationships', []))} relationships")
    for w in warnings:
        print("  warning:", w)
    for e in errors:
        print("  ERROR:", e)
    if official:
        print("--- official validator ---")
        print(official["output"])
    print("PASSED" if not errors else f"FAILED ({len(errors)} errors)")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"errors": errors, "warnings": warnings, "official": official}, f, indent=2)
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
