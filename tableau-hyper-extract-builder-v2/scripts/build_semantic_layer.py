#!/usr/bin/env python3
"""
Build the semantic layer from the project's own inputs:

    schema.json       (introspect_schema.py)  columns and types of each table
    tablelist.*       which tables, business names, grain, primary keys
    erd.json          joins (parse_erd.py, or hand-written from a diagram)
    data dictionary   column business names and descriptions (optional)
    kpis.json         KPIs from a KPI dictionary or BRD (optional)
    overrides.json    per-KPI fixes, incl. sql_expression (optional)
    semantic_config.json  per-dataset choices: time field, snapshot, derived
                      columns, model description (optional, written by Claude)

and write, into --out-dir:

    <name>.ossie.yaml           Apache Ossie semantic model (datasets, fields,
                                relationships, metrics)
    <name>_semantic_views.sql   one CREATE VIEW per dataset, for the database
    <name>_dataset_queries.sql  the same SELECTs on their own, for a .hyper
    semantic_plan.json          everything above in one machine-readable file
                                (read by the data source, diagram and
                                artifact scripts)
    KPI_semantic_report.md      each KPI: SQL metric, status, reason

Every dataset is one SQL SELECT over one table from tablelist.*: its own
columns, plus columns pulled from lookup tables the ERD reaches many-to-one
(only those a KPI or semantic_config asks for, named <lookup>_<column>),
plus derived columns. That SELECT becomes a database view (semantic-layer
data source) or an extract query (direct .hyper) -- the same definition
either way.

Nothing here is specific to a project: names, keys, KPIs and joins all come
from the inputs.

Usage:
    python build_semantic_layer.py --schema schema.json --table-list tablelist.xlsx --erd erd.json \
        [--data-dictionary dd.xlsx] [--kpis kpis.json] [--overrides overrides.json] \
        [--config semantic_config.json] --name my_model --out-dir semantic/
"""
import argparse
import collections
import datetime as _dt
import json
import os
import re
import sys

import yaml

import kpi_lang as L
import kpi_sql as KS
import parse_table_list

DTYPE_TO_OSSIE = {"string": "String", "integer": "Integer", "real": "Decimal", "date": "Date",
                  "datetime": "DateTime", "boolean": "Boolean"}
ID_TOKENS = {"id", "key", "code", "uuid", "guid", "no", "num", "number", "sku"}
SNAPSHOT_TOKENS = ("as_of", "snapshot", "balance_date", "stock_date", "period_end", "eod_date")
PERCENT_WORDS = ("%", "percent", "rate", "ratio", "share", "utilisation", "utilization", "accuracy", "pct")


# ----------------------------------------------------------------------------- helpers

def slug(text, maxlen=60):
    s = re.sub(r"[^0-9a-zA-Z]+", "_", str(text).strip().lower()).strip("_")
    if not s:
        s = "metric"
    if s[0].isdigit():
        s = "m_" + s
    return s[:maxlen].rstrip("_")


def humanize(name):
    return re.sub(r"\s+", " ", str(name).replace("_", " ")).strip().title()


def tokens_of(name):
    return [t for t in re.split(r"[^a-z0-9]+", str(name).lower()) if t]


def is_identifier_like(col):
    toks = tokens_of(col)
    return bool(toks) and toks[-1] in ID_TOKENS


def quote_ident(name, dialect):
    if re.fullmatch(r"[a-z_][a-z0-9_]*", name):
        return name
    if dialect == "sqlserver":
        return "[" + name.replace("]", "]]") + "]"
    return '"' + name.replace('"', '""') + '"'


def qualify(schema, table, dialect):
    t = quote_ident(table, dialect)
    return f"{quote_ident(schema, dialect)}.{t}" if schema else t


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def parse_cardinality(raw):
    """Returns 'many_to_one' (from is the many side), 'one_to_many', 'one_to_one' or None."""
    if not raw:
        return None
    r = re.sub(r"[^a-z]", "", str(raw).lower())
    if r in ("manytoone", "mto", "n1", "m1", "manyone"):
        return "many_to_one"
    if r in ("onetomany", "otm", "1n", "1m", "onemany"):
        return "one_to_many"
    if r in ("onetoone", "oto", "11", "oneone"):
        return "one_to_one"
    if r in ("manytomany", "nm", "mn"):
        return "many_to_many"
    return None


# ----------------------------------------------------------------------------- graph

class Graph:
    """Many-to-one edges between tables. Only edges that keep a single directed path between any two
    tables are kept (Ossie rejects ambiguous join paths, and a second path would double-count),
    fact-table edges first, so lookups always run from a fact to its dimensions."""

    def __init__(self, relationships, tables, fact_hint=None):
        cand = []
        self.notes = []
        for r in relationships:
            f, t = r["from_table"], r["to_table"]
            if f not in tables or t not in tables:
                continue
            card = parse_cardinality(r.get("cardinality"))
            if card == "many_to_many":
                self.notes.append(f"{f} - {t} is many-to-many in the ERD; left out (it would fan out rows).")
                continue
            if card == "one_to_many":
                f, t = t, f
                pair = [(r["to_column"], r["from_column"])]
            else:
                pair = [(r["from_column"], r["to_column"])]
            cand.append({"many": f, "one": t, "pairs": pair, "card": card or "many_to_one",
                         "description": r.get("description"), "join_type": r.get("join_type")})
        ones = {c["one"] for c in cand}
        hint = fact_hint or {}
        self.facts = {t for t in tables if hint.get(t) is True or (hint.get(t) is None and t not in ones
                                                                    and any(c["many"] == t for c in cand))}
        order = sorted(range(len(cand)), key=lambda i: (cand[i]["many"] not in self.facts, i))
        self.rels, self.skipped = [], []
        for i in order:
            trial = self.rels + [cand[i]]
            if self._single_paths(trial):
                self.rels.append(cand[i])
            else:
                self.skipped.append(cand[i])
        self.rels.sort(key=lambda r: cand.index(r))
        self.up = collections.defaultdict(list)
        for r in self.rels:
            self.up[r["many"]].append((r["one"], r["pairs"], r))
        if not self.facts:
            self.facts = {t for t in tables if t not in {r["one"] for r in self.rels}}

    @staticmethod
    def _single_paths(rels):
        adj = collections.defaultdict(list)
        for r in rels:
            adj[r["many"]].append(r["one"])
        nodes = set(adj) | {r["one"] for r in rels}
        for start in nodes:
            count = collections.Counter()
            stack = [(start, frozenset([start]))]
            while stack:
                cur, seen = stack.pop()
                for nxt in adj.get(cur, []):
                    if nxt in seen:
                        return False  # cycle
                    count[nxt] += 1
                    if count[nxt] > 1:
                        return False
                    stack.append((nxt, seen | {nxt}))
        return True

    def paths_from(self, table, max_depth=6):
        """{lookup_table: [hop, ...]} the (single) many-to-one path to each reachable table."""
        best = {}
        frontier = [(table, [])]
        for _ in range(max_depth):
            nxt = []
            for cur, path in frontier:
                for lk, pairs, _rel in self.up.get(cur, []):
                    if lk in best or lk == table:
                        continue
                    hop = {"from": cur, "to": lk, "pairs": pairs}
                    best[lk] = path + [hop]
                    nxt.append((lk, path + [hop]))
            frontier = nxt
        return best

    def star(self, fact):
        return [fact] + list(self.paths_from(fact).keys())


# ----------------------------------------------------------------------------- datasets

class Dataset:
    def __init__(self, table, entry, schema_info, cfg, dd, dialect):
        self.table = table
        self.name = table
        self.entry = entry or {}
        self.schema = schema_info.get("schema")
        self.dialect = dialect
        self.cfg = cfg or {}
        excluded = set(self.cfg.get("exclude_columns") or [])
        self.columns = [c for c in schema_info["columns"] if c["original_name"] not in excluded]
        self.colnames = [c["original_name"] for c in self.columns]
        self.coltypes = {c["original_name"]: c["tableau_datatype"] for c in self.columns}
        self.dd = dd  # {(table, column): row}
        self.enrich = collections.OrderedDict()   # out_name -> (lookup_table, column, path)
        self.derived = []                         # {name, sql, datatype, description, is_time}
        self.joins = collections.OrderedDict()    # path key -> alias, hop
        self.metrics = []
        self.time_field = None
        self.snapshot = False

    # -- columns visible to metrics, by bare name
    def has(self, name):
        return name in self.colnames or any(d["name"] == name for d in self.derived) or name in self.enrich

    def type_of(self, name):
        if name in self.coltypes:
            return self.coltypes[name]
        for d in self.derived:
            if d["name"] == name:
                return d.get("datatype") or "real"
        if name in self.enrich:
            return self.enrich[name][3]
        return None

    def add_enrichment(self, lookup, column, path, dtype):
        out = f"{lookup}_{column}"
        if out in self.colnames:
            out = f"{lookup}__{column}"
        if out not in self.enrich:
            self.enrich[out] = (lookup, column, path, dtype)
        return out

    def alias_for(self, path):
        key = tuple((h["from"], h["to"]) for h in path)
        for i in range(1, len(key) + 1):
            sub = key[:i]
            if sub not in self.joins:
                self.joins[sub] = (f"j{len(self.joins) + 1}", path[i - 1])
        return self.joins[key][0]

    def select_sql(self, schemas, src_alias="b"):
        d = self.dialect
        lines = [f"{src_alias}.{quote_ident(c, d)}" for c in self.colnames]
        for out, (lookup, column, path, _dt) in self.enrich.items():
            lines.append(f"{self.alias_for(path)}.{quote_ident(column, d)} AS {quote_ident(out, d)}")
        for der in self.derived:
            lines.append(f"{der['sql_rendered']} AS {quote_ident(der['name'], d)}")
        sql = "SELECT\n    " + ",\n    ".join(lines)
        sql += f"\nFROM {qualify(self.schema, self.table, d)} {src_alias}"
        for key, (alias, hop) in self.joins.items():
            parent = src_alias if len(key) == 1 else self.joins[key[:-1]][0]
            cond = " AND ".join(f"{parent}.{quote_ident(a, d)} = {alias}.{quote_ident(b, d)}" for a, b in hop["pairs"])
            lines_join = f"\nLEFT JOIN {qualify(schemas.get(hop['to']), hop['to'], d)} {alias} ON {cond}"
            sql += lines_join
        return sql

    def field_entries(self):
        out = []
        pk = set()
        if self.entry.get("primary_key"):
            pk = {p.strip() for p in re.split(r"[,;+]", self.entry["primary_key"]) if p.strip()}
        for c in self.colnames:
            out.append(self._field(c, self.coltypes[c], self.table, c, c in pk))
        for name, (lookup, column, path, dtype) in self.enrich.items():
            f = self._field(name, dtype, lookup, column, False)
            via = " -> ".join(h["to"] for h in path)
            f["description"] = (f.get("description") or humanize(column)) + f" (from {via})"
            out.append(f)
        for der in self.derived:
            dtype = der.get("datatype") or "real"
            f = {"name": der["name"], "expression": {"sql": der["name"]}}
            is_time = der.get("is_time", dtype in ("date", "datetime"))
            f["dimension"] = {"is_time": bool(is_time)}
            f["display_name"] = der.get("display_name") or humanize(der["name"])
            f["description"] = der.get("description") or f"Derived: {der.get('sql') or der.get('sql_raw')}"
            f["datatype"] = DTYPE_TO_OSSIE.get(dtype, "Decimal")
            out.append(f)
        return out

    def _field(self, name, dtype, table, column, is_pk):
        row = self.dd.get((table.lower(), column.lower()), {})
        f = {"name": name, "expression": {"sql": name}}
        idlike = is_pk or is_identifier_like(column) or (row.get("key") or "").upper() in ("PK", "FK", "LFK")
        if dtype in ("date", "datetime"):
            f["dimension"] = {"is_time": True}
        elif dtype in ("string", "boolean") or idlike:
            f["dimension"] = {"is_time": False}
        f["display_name"] = row.get("business_name") or humanize(column)
        if row.get("description"):
            f["description"] = row["description"]
        f["datatype"] = DTYPE_TO_OSSIE.get(dtype, "String")
        em = {}
        if dtype in ("integer", "real") and not idlike:
            em["default_aggregation"] = "sum"
        elif idlike:
            em["default_aggregation"] = "none"
        if dtype in ("date", "datetime"):
            em["default_time_granularity"] = "month"
        if em:
            f["extended_metadata"] = em
        return f


# ----------------------------------------------------------------------------- KPIs

def merge_overrides(kpis, overrides):
    if not overrides:
        return kpis
    by_key = {}
    for k in kpis:
        for key in (k.get("id"), k.get("name")):
            if key:
                by_key[str(key)] = k
    for key, ov in overrides.items():
        k = by_key.get(str(key))
        if k is None:
            k = {"id": key if not str(key).startswith("_") else None, "name": ov.get("name", key),
                 "helper_key": key if str(key).startswith("_") else None}
            kpis.append(k)
        for f, v in ov.items():
            if f == "note":
                k.setdefault("notes", []).append(v)
            elif f == "constants":
                k.setdefault("constants", []).extend(v)
            else:
                k[f] = v
    return kpis


class MetricBuilder:
    def __init__(self, datasets, graph, kpis):
        self.ds = datasets
        self.graph = graph
        self.kpis = kpis
        self.paths = {t: graph.paths_from(t) for t in datasets}
        self.by_ref = {}  # normalized KPI name / id -> record
        self.records = []

    @staticmethod
    def _norm(s):
        return re.sub(r"[^a-z0-9]", "", str(s).lower())

    def _locate(self, ds, name):
        """How a field name resolves inside dataset ds: ('col', bare) | ('lookup', table, col, path) | None."""
        if "." in name:
            tbl, col = name.rsplit(".", 1)
            if tbl == ds.table:
                return ("col", col) if ds.has(col) else None
            path = self.paths[ds.table].get(tbl)
            if path and col in self.ds_cols(tbl):
                return ("lookup", tbl, col, path)
            return None
        if ds.has(name):
            return ("col", name)
        hits = [(t, p) for t, p in self.paths[ds.table].items() if name in self.ds_cols(t)]
        if len(hits) == 1:
            return ("lookup", hits[0][0], name, hits[0][1])
        if len(hits) > 1:
            hits.sort(key=lambda h: len(h[1]))
            if len(hits[0][1]) < len(hits[1][1]):
                return ("lookup", hits[0][0], name, hits[0][1])
        return None

    def ds_cols(self, table):
        d = self.ds.get(table)
        return d.colnames if d else []

    def _kpi_ref(self, name):
        return self.by_ref.get(self._norm(name))

    def _choose_dataset(self, kpi, names):
        if kpi.get("dataset"):
            if kpi["dataset"] not in self.ds:
                raise KS.SqlError(f"dataset '{kpi['dataset']}' is not one of the tables in tablelist.*")
            return self.ds[kpi["dataset"]]
        cols = [n for n in names if not self._kpi_ref(n)]
        qualified = {n.rsplit(".", 1)[0] for n in cols if "." in n}
        scored = []
        for t, ds in self.ds.items():
            if not all(self._locate(ds, n) for n in cols):
                continue
            direct = sum(1 for n in cols if "." not in n and ds.has(n)) + (1 if t in qualified else 0)
            fact = 1 if re.search(r"fact|transaction|snapshot|event", (ds.entry.get("table_type") or "").lower()) else 0
            # a column that is this table's own primary key (COUNTD(order_id)) belongs here, not to a table
            # that only carries it as a foreign key
            pk = {k.strip().lower() for k in re.split(r"[,;+]", ds.entry.get("primary_key") or "") if k.strip()}
            owns = sum(1 for n in cols if "." not in n and n.lower() in pk)
            scored.append((direct, owns, fact, -len(self.paths[t]), t))
        if not scored:
            missing = [n for n in cols if not any(self._locate(d, n) for d in self.ds.values())]
            if missing:
                raise KS.SqlError("field(s) not found in any table of tablelist.*: " + ", ".join(missing))
            raise KS.SqlError("the fields come from tables that are not joined many-to-one in the ERD; "
                              "set 'dataset' and write sql_expression (or an AGG() model metric)")
        scored.sort(reverse=True)
        if len(scored) > 1 and scored[0][:3] == scored[1][:3] and scored[0][0] > 0:
            raise KS.SqlError(f"ambiguous dataset ({scored[0][4]} or {scored[1][4]}); set 'dataset'")
        return self.ds[scored[0][4]]

    def build(self):
        pending = []
        for k in self.kpis:
            rec = {"id": k.get("id"), "kpi_name": k["name"], "helper_key": k.get("helper_key"), "name": None, "dataset": None, "scope": None,
                   "sql": None, "status": "needs_review", "errors": [], "notes": list(k.get("notes") or []),
                   "definition": k.get("definition"), "source_ref": k.get("source_ref"),
                   "direction": norm_direction(k.get("direction")), "group": k.get("group") or k.get("theme"),
                   "unit": k.get("unit"), "format": k.get("format"), "datatype": k.get("datatype"),
                   "time_field": k.get("time_field"), "snapshot": k.get("snapshot"),
                   "comparison_fields": k.get("comparison_fields") or [], "target": k.get("target"),
                   "attempted": k.get("sql_expression") or k.get("formula_raw") or k.get("tableau_formula")}
            self.records.append(rec)
            for key in (k.get("id"), k.get("name")):
                if key:
                    self.by_ref[self._norm(key)] = rec
            pending.append((k, rec))
        used = set()
        for _ in range(4):  # KPI-on-KPI references resolve over a few passes
            progress = False
            for k, rec in pending:
                if rec["status"] == "ok":
                    continue
                before = (rec["status"], tuple(rec["errors"]))
                self._one(k, rec, used)
                if rec["status"] == "ok" or (rec["status"], tuple(rec["errors"])) != before:
                    progress = True
            if not progress:
                break
        return self.records

    def _one(self, k, rec, used):
        rec["errors"] = []
        text = k.get("sql_expression") or k.get("formula_raw") or k.get("tableau_formula")
        if not text:
            rec["errors"].append("no formula: write sql_expression for this KPI")
            return
        hand = bool(k.get("sql_expression"))
        model_scope = "AGG(" in text.upper().replace(" ", "")
        try:
            try:
                tree, where = KS.parse_formula(text)
                tree = KS.apply_where(tree, where)
                names = KS.field_names(tree)
                parsed = True
            except L.ParseError as e:
                if not hand:
                    raise KS.SqlError(f"free text or unsupported syntax ({e}); write sql_expression")
                names = [n for _, _, n in KS.scan_identifiers(text)]
                tree, parsed = None, False

            if model_scope:
                return self._model_metric(k, rec, text, tree, parsed, used)

            unresolved_kpis = [n for n in names if self._kpi_ref(n) and self._kpi_ref(n)["status"] != "ok"
                               and not any(d.has(n) for d in self.ds.values())]
            if unresolved_kpis:
                raise KS.SqlError("depends on KPI(s) not translated yet: " + ", ".join(unresolved_kpis))
            ds = self._choose_dataset(k, [n for n in names if not (self._kpi_ref(n) and not any(
                d.has(n) for d in self.ds.values()))])
            kpi_refs_other_ds = []

            def col(name):
                loc = self._locate(ds, name)
                if loc and loc[0] == "col":
                    return quote_ident(loc[1], ds.dialect)
                if loc and loc[0] == "lookup":
                    return quote_ident(ds.add_enrichment(loc[1], loc[2], loc[3],
                                                         self.ds[loc[1]].type_of(loc[2]) or "string"), ds.dialect)
                ref = self._kpi_ref(name)
                if ref and ref["status"] == "ok":
                    if ref["dataset"] == ds.name and ref["scope"] == "dataset":
                        return f"({ref['sql']})"
                    kpi_refs_other_ds.append(ref)
                    return f"AGG({ref['dataset']}.{ref['name']})"
                raise KS.SqlError(f"'{name}' is not a column of {ds.name} or a table it looks up, nor a KPI")

            sql = KS.sql_of(tree, col) if parsed else KS.rewrite_identifiers(text, col)
            if kpi_refs_other_ds:
                rec["scope"] = "model"
                rec["dataset"] = None
            else:
                rec["scope"] = "dataset"
                rec["dataset"] = ds.name
            if parsed and not KS.has_aggregate(tree) and not kpi_refs_other_ds:
                raise KS.SqlError("no aggregate (SUM, COUNT, AVG ...): a metric must aggregate rows")
            rec["sql"] = sql
            rec["status"] = "ok"
            rec["name"] = rec["name"] or self._metric_name(k, used)
            if rec["scope"] == "dataset":
                ds.metrics.append(rec)
                if not rec["time_field"] and ds.time_field:
                    rec["time_field"] = ds.time_field
                if rec["snapshot"] is None:
                    rec["snapshot"] = ds.snapshot and rec["time_field"] == ds.time_field
            if not parsed:
                rec["notes"].append("hand-written SQL: columns checked, syntax checked by validate_semantic_model.py")
        except KS.SqlError as e:
            rec["status"] = "needs_review"
            rec["errors"].append(str(e))

    def _model_metric(self, k, rec, text, tree, parsed, used):
        def col(name):
            if "." in name:
                dsn, m = name.split(".", 1)
                d = self.ds.get(dsn)
                if d and any(x["name"] == m for x in d.metrics):
                    return name
                ref = self._kpi_ref(m)
                if d and ref and ref["status"] == "ok" and ref["dataset"] == dsn:
                    return f"{dsn}.{ref['name']}"
            ref = self._kpi_ref(name)
            if ref and ref["status"] == "ok" and ref["scope"] == "dataset":
                return f"AGG({ref['dataset']}.{ref['name']})"
            raise KS.SqlError(f"'{name}' is not a dataset metric (write AGG(dataset.metric_name))")
        sql = KS.sql_of(tree, col) if parsed else KS.rewrite_identifiers(text, col)
        sql = sql.replace("AGG(AGG(", "AGG((")
        rec.update(sql=sql, status="ok", scope="model", dataset=None)
        rec["name"] = rec["name"] or self._metric_name(k, used)

    def _metric_name(self, k, used):
        base = slug(k.get("metric_name") or k["name"])
        all_fields = {c for d in self.ds.values() for c in d.colnames}
        if base in all_fields:
            base = "kpi_" + base
        name, i = base, 2
        while name in used or name in all_fields:
            name = f"{base}_{i}"
            i += 1
        used.add(name)
        return name


# ----------------------------------------------------------------------------- main build

def infer_time(ds):
    dates = [c for c in ds.colnames if ds.coltypes[c] in ("date", "datetime")]
    if ds.cfg.get("time_field"):
        tf = ds.cfg["time_field"]
    elif len(dates) == 1:
        tf = dates[0]
    else:
        pref = [c for c in dates if any(s in c.lower() for s in SNAPSHOT_TOKENS)] or \
               [c for c in dates if re.search(r"(transaction|posting|order|event|created|txn|doc)", c.lower())]
        tf = pref[0] if pref else None
    snap = ds.cfg.get("snapshot")
    if snap is None:
        grain = (ds.entry.get("table_type") or "") + " " + (ds.entry.get("grain") or "")
        snap = bool(tf) and (any(s in tf.lower() for s in SNAPSHOT_TOKENS) or "snapshot" in grain.lower())
    return tf, bool(snap)


def render_derived(ds, der, graph_paths, schemas):
    if der.get("sql_raw"):
        src = {"base": "b", "schema": ds.schema or "", "table": qualify(ds.schema, ds.table, ds.dialect)}
        for t in schemas:
            src[f"table:{t}"] = qualify(schemas[t], t, ds.dialect)
        try:
            return der["sql_raw"].format(**src)
        except KeyError as e:
            raise ValueError(f"derived column {der['name']}: unknown placeholder {e} "
                             "(use {base}, {schema}, {table} or {table:<name>})")

    def col(name):
        if "." in name:
            tbl, c = name.rsplit(".", 1)
            if tbl == ds.table:
                return f"b.{quote_ident(c, ds.dialect)}"
            path = graph_paths.get(tbl)
            if not path:
                raise ValueError(f"derived column {der['name']}: {tbl} is not reachable many-to-one from {ds.table}")
            return f"{ds.alias_for(path)}.{quote_ident(c, ds.dialect)}"
        if name in ds.colnames:
            return f"b.{quote_ident(name, ds.dialect)}"
        raise ValueError(f"derived column {der['name']}: unknown column '{name}'")
    return KS.rewrite_identifiers(der["sql"], col)


def build(args):
    schema_doc = load_json(args.schema)
    if args.table_list.lower().endswith(".json"):
        entries = load_json(args.table_list)
    else:
        entries = parse_table_list.parse_table_list_file(args.table_list, args.sheet)
    entries = {e["table"]: e for e in entries}
    erd = load_json(args.erd) if args.erd else {"tables": [], "relationships": []}
    config = load_json(args.config) if args.config else {}
    dialect = args.dialect or {"postgres": "postgres", "sqlserver": "sqlserver", "oracle": "oracle"}.get(
        schema_doc.get("db_type") or "", "sqlite" if schema_doc.get("source_type") == "files" else "postgres")

    dd = {}
    if args.data_dictionary:
        import parse_data_dictionary
        rows = load_json(args.data_dictionary) if args.data_dictionary.lower().endswith(".json") else \
            parse_data_dictionary.parse_data_dictionary_file(args.data_dictionary)
        dd = {(r["table"].lower(), r["column"].lower()): r for r in rows}

    tables = [t for t in entries if t in schema_doc["tables"]]
    missing = [t for t in entries if t not in schema_doc["tables"]]
    schemas = {t: schema_doc["tables"][t].get("schema") for t in tables}
    ds_cfg = config.get("datasets", {})
    datasets = collections.OrderedDict(
        (t, Dataset(t, entries[t], schema_doc["tables"][t], ds_cfg.get(t), dd, dialect)) for t in tables)
    fact_hint = {}
    for t in tables:
        tt = (entries[t].get("table_type") or "").lower()
        if tt:
            fact_hint[t] = bool(re.search(r"fact|transaction|snapshot|event|movement|ledger", tt))
        if (ds_cfg.get(t) or {}).get("fact") is not None:
            fact_hint[t] = bool(ds_cfg[t]["fact"])
    graph = Graph(erd.get("relationships", []), set(tables), fact_hint)

    for ds in datasets.values():
        ds.time_field, ds.snapshot = infer_time(ds)

    # explicit enrichment and derived columns from semantic_config.json
    for ds in datasets.values():
        paths = graph.paths_from(ds.table)
        for item in ds.cfg.get("enrich", []):
            lk = item["table"]
            if lk not in paths:
                raise ValueError(f"semantic_config: {lk} is not reachable many-to-one from {ds.table}")
            for c in item["columns"]:
                ds.add_enrichment(lk, c, paths[lk], datasets[lk].type_of(c) or "string")
        for der in ds.cfg.get("derived", []):
            der = dict(der)
            der["sql_rendered"] = render_derived(ds, der, paths, schemas)
            ds.derived.append(der)
        if ds.cfg.get("time_field") and not ds.has(ds.cfg["time_field"]):
            raise ValueError(f"semantic_config: time_field {ds.cfg['time_field']} is not a column of {ds.table}")

    kpis = []
    if args.kpis:
        kpis = load_json(args.kpis).get("kpis", [])
    if args.overrides:
        kpis = merge_overrides(kpis, load_json(args.overrides))
    records = MetricBuilder(datasets, graph, kpis).build()

    rels, names = [], set()
    for r in graph.rels:
        nm = f"{r['many']}_to_{r['one']}"
        while nm in names:
            nm += "_2"
        names.add(nm)
        rel = {"name": nm, "from": r["many"], "to": r["one"], "from_columns": [p[0] for p in r["pairs"]],
               "to_columns": [p[1] for p in r["pairs"]],
               "cardinality": "OneToOne" if r["card"] == "one_to_one" else "ManyToOne"}
        if r.get("description"):
            rel["ai_context"] = r["description"]
        rels.append(rel)
    skipped = graph.skipped

    # ---- Ossie model
    model_cfg = config.get("model", {})
    name = args.name
    views_schema = args.views_schema or config.get("views_schema") or \
        (f"{(next(iter(schemas.values()), None) or 'semantic')}_semantic")
    prefix = config.get("view_prefix", "v_")
    ds_out = []
    for ds in datasets.values():
        d = {"name": ds.name,
             "source": {"kind": "table", "identifier": [views_schema, prefix + ds.table] if views_schema
                        else [prefix + ds.table]}}
        pk = [p.strip() for p in re.split(r"[,;+]", ds.entry.get("primary_key") or "") if p.strip()]
        if pk and all(p in ds.colnames for p in pk):
            d["primary_key"] = pk
        desc = ds.cfg.get("description") or ds.entry.get("description") or ds.entry.get("business_name")
        if ds.entry.get("grain"):
            desc = (desc + ". " if desc else "") + f"Grain: {ds.entry['grain']}"
        if desc:
            d["description"] = desc
        ai = []
        if ds.snapshot and ds.time_field:
            ai.append(f"Periodic snapshot by {ds.time_field}: quantities and values are stock levels, so only add "
                      f"them up within one {ds.time_field}; for a trend take each period's last {ds.time_field}.")
        if ds.cfg.get("instructions"):
            ai.append(ds.cfg["instructions"])
        if ai:
            d["ai_context"] = {"instructions": " ".join(ai)}
            if ds.cfg.get("synonyms"):
                d["ai_context"]["synonyms"] = ds.cfg["synonyms"]
        d["fields"] = ds.field_entries()
        mets = [{"name": f"{ds.name}_record_count", "expression": {"sql": "COUNT(*)"},
                 "display_name": f"{ds.entry.get('business_name') or humanize(ds.name)} Records",
                 "description": f"Number of rows in {ds.name}.", "datatype": "Integer"}]
        for r in ds.metrics:
            mets.append(metric_entry(r))
        d["metrics"] = mets
        ds_out.append(d)
    model = {"version": args.ossie_version, "name": name,
             "description": model_cfg.get("description") or f"Semantic model built from {len(tables)} tables.",
             "datasets": ds_out, "relationships": rels,
             "metrics": [metric_entry(r) for r in records if r["status"] == "ok" and r["scope"] == "model"]}
    ai = {}
    for k in ("instructions", "synonyms", "examples"):
        if model_cfg.get(k):
            ai[k] = model_cfg[k]
    if ai:
        model["ai_context"] = ai
    if not model["metrics"]:
        del model["metrics"]
    if not model["relationships"]:
        del model["relationships"]

    os.makedirs(args.out_dir, exist_ok=True)
    stem = os.path.join(args.out_dir, name)
    header = ("# yaml-language-server: $schema=https://raw.githubusercontent.com/apache/ossie/main/core-spec/ossie-schema.json\n"
              f"# Apache Ossie semantic model '{name}' generated {_dt.date.today().isoformat()} by "
              "tableau-hyper-extract-builder-v2 (build_semantic_layer.py).\n"
              f"# Sources: {', '.join(qualify(schemas[t], t, dialect) for t in tables)}\n"
              f"# Each dataset reads view {views_schema}.{prefix}<table> (see {name}_semantic_views.sql).\n\n")
    with open(stem + ".ossie.yaml", "w", encoding="utf-8") as f:
        f.write(header)
        yaml.dump(model, f, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=110)

    # ---- SQL
    selects = collections.OrderedDict((ds.name, ds.select_sql(schemas)) for ds in datasets.values())
    with open(stem + "_semantic_views.sql", "w", encoding="utf-8") as f:
        f.write(views_sql(name, dialect, views_schema, prefix, selects))
    with open(stem + "_dataset_queries.sql", "w", encoding="utf-8") as f:
        f.write(f"-- Dataset queries for semantic model '{name}' ({dialect}).\n"
                "-- The same SELECTs as the semantic views; used to load a .hyper extract directly.\n\n")
        for n, s in selects.items():
            f.write(f"-- dataset: {n}\n{s};\n\n")

    plan = {
        "name": name, "dialect": dialect, "views_schema": views_schema, "view_prefix": prefix,
        "source_type": schema_doc.get("source_type"), "generated": _dt.date.today().isoformat(),
        "datasets": [{
            "name": ds.name, "table": ds.table, "schema": ds.schema, "view": prefix + ds.table,
            "business_name": ds.entry.get("business_name") or humanize(ds.name),
            "table_type": ds.entry.get("table_type"), "grain": ds.entry.get("grain"),
            "time_field": ds.time_field, "snapshot": ds.snapshot, "select_sql": selects[ds.name],
            "primary_key": [k.strip() for k in re.split(r"[,;+]", ds.entry.get("primary_key") or "") if k.strip()],
            "columns": [{"name": c, "datatype": ds.coltypes[c], "kind": "source"} for c in ds.colnames]
            + [{"name": n, "datatype": v[3], "kind": "lookup", "from": f"{v[0]}.{v[1]}"} for n, v in ds.enrich.items()]
            + [{"name": dv["name"], "datatype": dv.get("datatype") or "real", "kind": "derived", "sql": dv.get("sql") or dv.get("sql_raw")} for dv in ds.derived],
            "dimensions": [c for c in ds.colnames if ds.coltypes[c] in ("string", "boolean")
                           and not is_identifier_like(c)]
            + [n for n, v in ds.enrich.items() if v[3] in ("string", "boolean") and not is_identifier_like(v[1])],
        } for ds in datasets.values()],
        "relationships": rels,
        "facts": sorted(graph.facts),
        "stars": {f: graph.star(f) for f in sorted(graph.facts)},
        "relationships_left_out": [{"from": r["many"], "to": r["one"], "pairs": r["pairs"]} for r in skipped],
        "metrics": records,
        "filters": resolve_filters(config.get("filters") or [], datasets, graph),
        "dashboards": resolve_dashboards(config.get("dashboards") or [], records, datasets, graph),
        "tables_missing": missing,
        "notes": graph.notes,
    }
    with open(os.path.join(args.out_dir, "semantic_plan.json"), "w", encoding="utf-8") as f:
        json.dump(plan, f, indent=2, default=str)
    if plan["dashboards"]:
        # the KPI summary table the BRD dashboards are built on (cross-dataset KPIs, comparisons, filters)
        import build_kpi_mart
        spec = build_kpi_mart.build(plan)
        plan["kpi_mart"] = {k: v for k, v in spec.items() if k != "sql"}
        plan["kpi_mart"]["view"] = prefix + "kpi_mart"
        with open(os.path.join(args.out_dir, f"{name}_kpi_mart.sql"), "w", encoding="utf-8") as f:
            f.write(f"-- KPI summary table for '{name}' ({dialect}): one row per dataset x month x dimension "
                    f"attributes the dashboards use.\n{spec['sql']};\n")
        with open(os.path.join(args.out_dir, f"{name}_semantic_views.sql"), "a", encoding="utf-8") as f:
            f.write("\n-- KPI summary table for the BRD dashboards\n" + _one_view(qualify(views_schema, prefix + "kpi_mart", dialect), spec["sql"], dialect,
                                        quote_ident(prefix + "kpi_mart", dialect)))
        with open(os.path.join(args.out_dir, "semantic_plan.json"), "w", encoding="utf-8") as f:
            json.dump(plan, f, indent=2, default=str)
    write_report(os.path.join(args.out_dir, "KPI_semantic_report.md"), plan)
    return plan


def resolve_filters(entries, datasets, graph):
    """Dashboard filters from semantic_config.json (written from the BRD). Each entry is either
    {"label", "table", "column"} for a dimension column, or {"label", "time": true} for each fact's own
    time field (a "reference date"). Returns them with, per fact star, whether that star can use them."""
    out = []
    for e in entries:
        label = e.get("label") or e.get("column") or "Date"
        if e.get("time"):
            per = {f: datasets[f].time_field for f in graph.facts if datasets[f].time_field}
            out.append({"label": label, "kind": "date", "time": True,
                        "stars": {f: {"table": f, "column": c, "snapshot": bool(datasets[f].snapshot)} for f, c in per.items()}})
            continue
        t, c = e.get("table"), e.get("column")
        if t not in datasets or not datasets[t].has(c):
            graph.notes.append(f"filter '{label}': {t}.{c} is not a column of the tables in scope; left out")
            continue
        kind = "date" if datasets[t].type_of(c) in ("date", "datetime") else "categorical"
        stars = {f: {"table": t, "column": c} for f in graph.facts if t in graph.star(f)}
        if not stars:
            graph.notes.append(f"filter '{label}': no fact table reaches {t}; left out")
            continue
        out.append({"label": label, "kind": kind, "time": False, "stars": stars})
    return out


VISUAL_TYPES = {
    "tiles": "a KPI tile (card) for each of the dashboard's KPIs",
    "bars": "one bar chart per metric x 'by' dimension, sorted high to low",
    "share": "bars of each member's % of the total (only for additive metrics)",
    "top": "the top 'n' members of a dimension by a metric",
    "trend": "monthly trend of each metric (month-end values for snapshot data)",
    "time_bars": "monthly bars of a metric split (coloured) by a dimension, e.g. inflow vs outflow by type",
}


def resolve_dashboards(entries, records, datasets, graph):
    """The BRD's dashboards (semantic_config.json "dashboards", written from the BRD). Each visual names metrics
    (KPI id, KPI name or metric name; helper metrics too) and dimensions ("table.column"). Unknown names and KPIs
    that are not in the model are kept with a reason, so the dashboard can say what is missing."""
    def key(x):
        return re.sub(r"[^a-z0-9]+", "", str(x or "").lower())
    index = {}
    for r in records:
        for k in (r.get("id"), r.get("kpi_name"), r.get("name"), r.get("helper_key")):
            if k:
                index[key(k)] = r

    def metric(ref):
        r = index.get(key(ref))
        if r is None:
            return {"ref": ref, "metric": None, "name": str(ref), "status": "unknown",
                    "why": "not a KPI or metric of the model"}
        why = "; ".join(r.get("errors") or []) if r["status"] != "ok" else None
        return {"ref": ref, "metric": r["name"] if r["status"] == "ok" else None, "id": r.get("id"),
                "name": r["kpi_name"], "status": r["status"], "why": why}

    out = []
    for d in entries:
        dash = {k: d.get(k) for k in ("id", "name", "purpose", "audience", "brd_ref")}
        dash["kpis"] = [metric(k) for k in d.get("kpis") or []]
        dash["filters"] = d.get("filters", "all")
        dash["not_built"] = list(d.get("not_built") or [])
        dash["visuals"] = []
        for v in d.get("visuals") or []:
            t = v.get("type")
            if t not in VISUAL_TYPES:
                dash["not_built"].append({"visual": v.get("title") or str(t), "why": f"visual type '{t}' is not supported"})
                continue
            vv = {"type": t, "title": v.get("title"), "n": v.get("n"),
                  "metrics": [metric(m) for m in (v.get("metrics") or ([] if t == "tiles" else []))]}
            for k in ("by", "color"):
                refs = v.get(k) or []
                refs = [refs] if isinstance(refs, str) else refs
                ok = []
                for ref in refs:
                    t2, _, c2 = str(ref).partition(".")
                    if t2 in datasets and datasets[t2].has(c2):
                        ok.append(ref)
                    else:
                        dash["not_built"].append({"visual": v.get("title") or t, "why": f"{ref} is not a column of the tables in scope"})
                vv[k] = ok
            dash["visuals"].append(vv)
        out.append(dash)
    return out


def norm_direction(raw):
    if not raw:
        return None
    r = str(raw).lower().replace(" ", "_")
    if r in ("higher_is_better", "lower_is_better", "neutral"):
        return r
    if re.search(r"high|up|increase|more|max", r):
        return "higher_is_better"
    if re.search(r"low|down|decrease|less|reduce|min|<", r):
        return "lower_is_better"
    return None


def metric_entry(r):
    m = {"name": r["name"], "expression": {"sql": r["sql"]}, "display_name": r["kpi_name"]}
    desc = r.get("definition") or r["kpi_name"]
    m["description"] = (f"[{r['id']}] " if r.get("id") else "") + desc
    dt = r.get("datatype")
    if dt:
        m["datatype"] = DTYPE_TO_OSSIE.get(dt, "Decimal")
    elif re.match(r"^\s*COUNT\(", r["sql"] or "", re.I):
        m["datatype"] = "Integer"
    else:
        m["datatype"] = "Decimal"
    ai = []
    if r.get("snapshot") and r.get("time_field"):
        ai.append(f"Semi-additive over {r['time_field']}: read it at one {r['time_field']} "
                  f"(the latest, or each period's last), never summed across them.")
    if r.get("notes"):
        ai.extend(n for n in r["notes"] if not n.startswith("hand-written SQL"))
    if ai:
        m["ai_context"] = {"instructions": " ".join(ai)}
    em = {}
    if norm_direction(r.get("direction")):
        em["desired_direction"] = norm_direction(r.get("direction"))
    if r.get("group"):
        em["group_labels"] = [r["group"]]
    if em:
        m["extended_metadata"] = em
    return m


def views_sql(name, dialect, vschema, prefix, selects):
    out = [f"-- Semantic layer views for model '{name}' ({dialect}).",
           "-- Generated by tableau-hyper-extract-builder-v2. Review before running; nothing runs automatically.",
           "-- Each view is one dataset of the Ossie model.", ""]
    if vschema:
        if dialect == "postgres":
            out.append(f"CREATE SCHEMA IF NOT EXISTS {quote_ident(vschema, dialect)};\n")
        elif dialect == "sqlserver":
            out.append(f"IF SCHEMA_ID('{vschema}') IS NULL EXEC('CREATE SCHEMA {quote_ident(vschema, dialect)}');\nGO\n")
        elif dialect == "oracle":
            out.append(f"-- Oracle: views go into the schema (user) {vschema}; create that user first if needed.\n")
    for n, s in selects.items():
        target = qualify(vschema, prefix + n, dialect)
        if dialect == "sqlserver":
            out.append(f"CREATE OR ALTER VIEW {target} AS\n{s};\nGO\n")
        elif dialect == "sqlite":
            out.append(f"DROP VIEW IF EXISTS {quote_ident(prefix + n, dialect)};\n"
                       f"CREATE VIEW {quote_ident(prefix + n, dialect)} AS\n{s};\n")
        else:
            out.append(f"CREATE OR REPLACE VIEW {target} AS\n{s};\n")
    return "\n".join(out)


def _one_view(target, select, dialect, bare_name):
    if dialect == "sqlserver":
        return f"CREATE OR ALTER VIEW {target} AS\n{select};\nGO\n"
    if dialect == "sqlite":
        return f"DROP VIEW IF EXISTS {bare_name};\nCREATE VIEW {bare_name} AS\n{select};\n"
    return f"CREATE OR REPLACE VIEW {target} AS\n{select};\n"


def write_report(path, plan):
    ok = [m for m in plan["metrics"] if m["status"] == "ok"]
    bad = [m for m in plan["metrics"] if m["status"] != "ok"]
    lines = [f"# Semantic layer KPI report: {plan['name']}", "",
             f"{len(ok)} of {len(plan['metrics'])} KPIs are metrics in the model; {len(bad)} need a person.", ""]
    if bad:
        lines += ["## Needs review", "", "Write `sql_expression` (and, if needed, `dataset`, `time_field`, "
                  "`snapshot`) for these in overrides.json, then re-run.", "",
                  "| KPI | Name | Reason | Source logic |", "|---|---|---|---|"]
        for m in bad:
            lines.append(f"| {m['id'] or ''} | {m['kpi_name']} | {'; '.join(m['errors'])} | "
                         f"{(m.get('attempted') or '').replace('|', '/')} |")
        lines.append("")
    lines += ["## Metrics", "", "| KPI | Metric | Scope | SQL | Time field |", "|---|---|---|---|---|"]
    for m in ok:
        scope = m["dataset"] if m["scope"] == "dataset" else "model"
        tf = (m.get("time_field") or "") + (" (snapshot)" if m.get("snapshot") else "")
        lines.append(f"| {m['id'] or ''} | {m['name']} | {scope} | `{m['sql'].replace('|', '/')}` | {tf} |")
    if plan["relationships_left_out"]:
        lines += ["", "## ERD joins left out of the model",
                  "Kept out so every table is reached by one join path only (a second path would double-count "
                  "or make the model ambiguous). Fact-table joins are kept first:", ""]
        for r in plan["relationships_left_out"]:
            lines.append(f"- {r['from']} -> {r['to']} on {r['pairs']}")
    lines += ["", "## Data sources (one star per fact table)", ""]
    for f, members in plan["stars"].items():
        lines.append(f"- **{f}**: {', '.join(members[1:]) or '(no lookups)'}")
    if plan["tables_missing"]:
        lines += ["", f"Tables in tablelist.* that could not be read: {', '.join(plan['tables_missing'])}"]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


class _Dumper(yaml.SafeDumper):
    def increase_indent(self, flow=False, indentless=False):
        return super().increase_indent(flow, False)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--schema", required=True, help="schema.json from introspect_schema.py")
    ap.add_argument("--table-list", required=True, help="tablelist.* or the JSON from parse_table_list.py")
    ap.add_argument("--sheet")
    ap.add_argument("--erd", help="erd.json")
    ap.add_argument("--data-dictionary")
    ap.add_argument("--kpis", help="kpis.json")
    ap.add_argument("--overrides", help="overrides.json (per KPI id or name)")
    ap.add_argument("--config", help="semantic_config.json")
    ap.add_argument("--name", required=True, help="model name (snake_case)")
    ap.add_argument("--views-schema", help="schema for the views (default: <source schema>_semantic)")
    ap.add_argument("--dialect", choices=["postgres", "sqlserver", "oracle", "sqlite"])
    ap.add_argument("--ossie-version", default="0.3.0.dev0")
    ap.add_argument("--out-dir", required=True)
    args = ap.parse_args()
    args.name = slug(args.name)
    try:
        plan = build(args)
    except (ValueError, KeyError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)
    ok = sum(1 for m in plan["metrics"] if m["status"] == "ok")
    print(f"Datasets: {len(plan['datasets'])}; relationships: {len(plan['relationships'])} "
          f"(+{len(plan['relationships_left_out'])} left out); KPI metrics: {ok}/{len(plan['metrics'])}")
    for m in plan["metrics"]:
        if m["status"] != "ok":
            print(f"  needs_review {m['id'] or ''} {m['kpi_name']}: {'; '.join(m['errors'])}")
    for n in plan["notes"]:
        print(f"  note: {n}")
    print(f"Written to {args.out_dir}")


if __name__ == "__main__":
    main()
