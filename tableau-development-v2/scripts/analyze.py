"""Turn a data-source model into a catalog: KPIs, dimensions, date fields and the best-fit chart for each.

The catalog is a plain dict (saved as JSON) so the HTML page, the Markdown file and the workbook
builder all read the same facts. Rules of thumb live in references/kpi-detection.md.
"""
import json
import os
import re
import sys

sys.dont_write_bytecode = True

from chart_rules import DEFAULT_GRAIN, GRAINS, comparison_choice, trend_by_grain
from common import _blank_strings_and_comments, _replace_lod_blocks, classify_formula, formula_refs, humanize, strip_brackets, tokens

SCHEMA = "tableau-development/catalog/v1"
NUMERIC = ("real", "integer")
CATEGORICAL = ("string", "boolean", "integer")
DATE_TYPES = ("date", "datetime")

ID_TOKENS = {"id", "uuid", "guid", "key", "code", "number", "no", "num", "sku", "ref", "reference", "lot"}
LOW_CARD_TOKENS = {
    "category", "type", "status", "class", "region", "country", "state", "segment", "group", "grade", "priority",
    "channel", "dept", "department", "zone", "tier", "mode", "method", "reason", "uom", "unit", "brand", "shift",
    "quality", "abc", "warehouse", "plant", "site", "line", "level", "family", "kind", "flag", "gender",
}
HIGH_CARD_TOKENS = {"name", "description", "title", "label", "address", "email", "phone", "comment", "notes"}
RATIO_TOKENS = {"rate", "ratio", "percent", "percentage", "pct", "share", "utilization", "utilisation", "margin",
                "index", "score", "yield", "turnover", "coverage", "fill", "accuracy", "efficiency"}
LEVEL_TOKENS = {"price", "cost", "days", "day", "level", "lead", "time", "age", "avg", "average", "mean", "temperature",
                "weight", "rating", "stock", "capacity", "threshold", "reorder", "safety", "density"}
TRANSACTIONAL_DATE_TOKENS = {"order", "transaction", "txn", "posting", "posted", "receipt", "received", "issue",
                             "issued", "ship", "shipped", "created", "as_of", "asof", "snapshot", "period", "month",
                             "date", "activity", "movement", "production", "invoice", "sales"}
ATTRIBUTE_DATE_TOKENS = {"expiry", "expire", "expiration", "manufacture", "manufacturing", "birth", "effective",
                         "valid", "start", "end", "lot", "retest", "due", "modified", "updated"}
SNAPSHOT_TOKENS = {"snapshot", "asof", "as_of"}


# ---------- sidecar KPI documents (optional enrichment) ----------

def _norm(s):
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def discover_sidecars(ds_path, explicit=None):
    if explicit:
        return [p for p in explicit if os.path.isfile(p)]
    dirs = []
    for d in (os.path.dirname(os.path.abspath(ds_path)), os.getcwd()):
        if d not in dirs:
            dirs.append(d)
    found = []
    for d in dirs:
        for fn in ("calcs.json", "kpis.json", "documented_kpis.json", "semantic_plan.json", "kpi_values.json"):
            p = os.path.join(d, fn)
            if os.path.isfile(p) and p not in found:
                found.append(p)
    return found


def _load_json(path):
    with open(path, encoding="utf-8-sig") as fh:
        return json.load(fh)


def load_sidecars(paths):
    """Return normalized records: {id, name, internal, definition, grain, note, status, source}."""
    recs = []
    for p in paths:
        try:
            data = _load_json(p)
        except Exception:
            continue
        base = os.path.basename(p)
        if isinstance(data, dict) and isinstance(data.get("metrics"), list) and isinstance(data.get("datasets"), list):
            # semantic_plan.json from tableau-hyper-extract-builder-v2: KPI definitions, direction and group,
            # plus which date fields are snapshot dates (semi-additive data)
            if data.get("filters"):
                recs.append({"kind": "filters", "filters": data["filters"], "source": base})
            for d in data["datasets"]:
                if d.get("snapshot") and d.get("time_field"):
                    recs.append({"kind": "snapshot_date", "field": d["time_field"], "dataset": d["name"], "source": base})
            for m in data["metrics"]:
                if m.get("status") != "ok" or not m.get("id"):
                    continue
                recs.append({"id": m.get("id"), "name": m.get("kpi_name"), "internal": None,
                             "definition": m.get("definition"), "grain": None, "formula": None,
                             "note": None, "status": None, "direction": m.get("direction"),
                             "group": m.get("group"), "snapshot": m.get("snapshot"),
                             "from_plan": True, "source": base})
            continue
        if isinstance(data, dict) and isinstance(data.get("kpi_values"), list):     # kpi_values.json (v2 extract builder)
            for v in data["kpi_values"]:
                recs.append({"id": v.get("id"), "name": v.get("name"), "internal": None, "value": v.get("value"),
                             "chart_max": v.get("chart_max"), "value_format": v.get("format"),
                             "from_plan": True, "source": base})
            continue
        if isinstance(data, dict) and isinstance(data.get("calcs"), list):          # v2 calcs.json
            for c in data["calcs"]:
                if c.get("kind") == "constant":
                    continue
                recs.append({"id": c.get("id"), "name": c.get("name"), "internal": c.get("internal_name"),
                             "definition": None, "grain": None, "formula": c.get("formula"),
                             "note": "; ".join(c.get("notes") or []) or None, "status": c.get("status"),
                             "agg": c.get("agg"), "source": base})
        elif isinstance(data, dict) and isinstance(data.get("kpis"), list):          # v2 kpis.json
            for k in data["kpis"]:
                recs.append({"id": k.get("id"), "name": k.get("name"), "internal": None,
                             "definition": k.get("definition"), "grain": k.get("grain"),
                             "formula": k.get("tableau_formula") or k.get("formula_raw"),
                             "note": "; ".join(k.get("notes") or []) or None, "status": None, "source": base})
        elif isinstance(data, list):                                                  # documented_kpis.json
            for k in data:
                if isinstance(k, dict) and k.get("name"):
                    recs.append({"id": k.get("kpi_id") or k.get("id"), "name": k.get("name"), "internal": None,
                                 "definition": k.get("definition"), "grain": k.get("grain"),
                                 "formula": k.get("formula"), "note": k.get("reason"), "status": None, "source": base})
    return recs


def _match_sidecar(field, recs):
    """Merge every sidecar record that refers to this field (calcs.json gives ids, kpis.json gives definitions)."""
    merged, hit = {}, False
    internal = field.name
    disp = _norm(field.display)
    for r in recs:
        if r.get("kind"):
            continue
        same = (r.get("internal") and f"[{r['internal']}]" == internal) or (_norm(r.get("name")) == disp)
        if not same:
            continue
        hit = True
        for k, v in r.items():
            if v and not merged.get(k):
                merged[k] = v
    return merged if hit else None


# ---------- KPI shape ----------

def _top_level_division(formula):
    text = _replace_lod_blocks(_blank_strings_and_comments(formula or ""))
    depth = 0
    for c in text:
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif c == "/" and depth == 0:
            return True
    return False


def kpi_shape(field, cls, name_override=None):
    toks = set(tokens(name_override or field.display))
    fmt = (field.default_format or "").lower()
    if fmt.startswith("p") or "%" in fmt or "%" in (field.display or "") or toks & RATIO_TOKENS:
        return "ratio"
    formula = field.formula or ""
    if cls == "aggregate" and _top_level_division(formula):
        return "ratio"
    if cls == "aggregate" and re.search(r"\b(AVG|AVERAGE|MEDIAN)\s*\(", _blank_strings_and_comments(formula), re.I):
        return "level"
    if not field.is_calc and (toks & LEVEL_TOKENS):
        return "level"
    return "additive"


# ---------- dimensions & dates ----------

def _is_id_like(field, model):
    toks = tokens(field.display) or tokens(field.name)
    if toks and toks[-1] in ID_TOKENS:
        return True
    if field.physical and (field.table, field.physical) in model.join_keys:
        return True
    return False


def _entity_tokens(field):
    return set(t for t in tokens(field.display) if t not in ID_TOKENS)


def _sole_handle_for_entity(field, model, dim_fields):
    """A foreign-key column (warehouse_id on a stock table) with no descriptive column for the same entity in the
    data source is the only way to break a KPI down by that entity, so it is offered as a real dimension."""
    ent = _entity_tokens(field)
    if not ent or not field.table:
        return False
    if ent <= set(tokens(field.table)):
        return False  # the table's own key (inventory_id in inventory_balance): it names rows, not a business entity
    return not any(o is not field and not _is_id_like(o, model) and ent <= set(tokens(o.display)) for o in dim_fields)


def _dimension_record(field, model, dim_fields=()):
    toks = set(tokens(field.display))
    id_like = _is_id_like(field, model)
    if id_like and _sole_handle_for_entity(field, model, dim_fields):
        ent = " ".join(sorted(_entity_tokens(field)))
        score, tier, top_n, why = 58, "available", 10, f"the only column that identifies the {ent}; no descriptive name column exists, so Top 10 is suggested"
    elif id_like:
        score, tier, top_n, why = 30, "id", 10, "identifier column: use it only when there is no descriptive field for the entity"
    elif toks & LOW_CARD_TOKENS:
        score, tier, top_n, why = 90, "recommended", None, "descriptive category with a small set of members"
    elif toks & HIGH_CARD_TOKENS:
        score, tier, top_n, why = 55, "available", 10, "descriptive name, likely many members, so Top 10 is suggested"
    else:
        score, tier, top_n, why = 60, "available", None, "descriptive attribute"
    if field.is_calc:
        why += " (calculated field)"
    return {"field": field.name, "name": humanize(field.display), "datatype": field.datatype, "table": field.table,
            "score": score, "tier": tier, "top_n": top_n, "why": why, "calculated": field.is_calc}


def _date_record(field, snapshot_fields=()):
    toks = set(tokens(field.display))
    joined = "_".join(tokens(field.display))
    score = 50
    if toks & TRANSACTIONAL_DATE_TOKENS or any(t in joined for t in SNAPSHOT_TOKENS):
        score += 25
    if toks & ATTRIBUTE_DATE_TOKENS:
        score -= 20
    note = None
    declared = _norm(field.display) in snapshot_fields or _norm(strip_brackets(field.name)) in snapshot_fields
    if declared:
        score += 10
        note = ("Snapshot date (the semantic layer marks this data as semi-additive): read stock KPIs at one "
                "snapshot. A monthly total adds the snapshots inside the month; use Day grain or a "
                "latest-snapshot filter for stock quantities and values.")
    elif toks & SNAPSHOT_TOKENS or "as_of" in joined or "asof" in joined:
        note = ("Looks like a snapshot date. Totals and counts add up across the snapshots inside a period, so a "
                "monthly total of a stock measure can be inflated; consider Day grain or a latest-snapshot filter.")
    return {"field": field.name, "name": humanize(field.display), "datatype": field.datatype, "table": field.table,
            "score": score, "note": note, "default_grain": DEFAULT_GRAIN, "snapshot": declared}


# ---------- dashboard filters (from the semantic plan, i.e. the BRD) ----------

def resolve_filters(model, recs):
    """Map the semantic plan's filters to this data source's fields. The plan lists, per fact star, the table and
    column of each filter; the star whose fact table is in this data source is the one that applies."""
    specs = next((r["filters"] for r in recs if r.get("kind") == "filters"), [])
    out = []
    for spec in specs:
        stars = spec.get("stars") or {}
        star = next((stars[f] for f in stars if f in model.tables), None)
        if not star:
            continue
        field = next((f for f in model.fields if f.table == star["table"] and f.physical == star["column"]), None)
        field = field or model.find_field(star["column"])
        if field is None or field.hidden:
            continue
        out.append({"field": field.name, "name": spec.get("label") or humanize(field.display),
                    "kind": "date" if field.datatype in DATE_TYPES else "categorical",
                    "snapshot": bool(star.get("snapshot")), "source": "semantic_plan.json"})
    return out


# ---------- main ----------

def build_catalog(model, sidecar_paths=None, include_base_measures=False):
    warnings = list(model.warnings)
    recs = load_sidecars(discover_sidecars(model.path, sidecar_paths))

    def lookup(ref):
        return model.formula_of(ref)

    kpis, used_ids, skipped = [], set(), []

    def unique_id(preferred):
        base = preferred or f"K{len(kpis) + 1:02d}"
        cand, n = base, 2
        while cand in used_ids:
            cand, n = f"{base}-{n}", n + 1
        used_ids.add(cand)
        return cand

    def add_kpi(field, origin, agg, cls, shape, formula, definition, caution, sidecar, name=None):
        kpi = {
            "id": unique_id((sidecar or {}).get("id")),
            "name": name or humanize(field.display),
            "field": field.name,
            "origin": origin,                     # calculated_field | base_measure
            "formula": formula,
            "definition": definition,
            "grain": (sidecar or {}).get("grain"),
            "notes": (sidecar or {}).get("note"),
            "shape": shape,                       # additive | ratio | level
            "formula_kind": cls,                  # aggregate | row | lod | base
            "agg": agg,                           # {"derivation": "User|Sum|Avg", "prefix": "usr|sum|avg"}
            "format": field.default_format,
            "datatype": field.datatype,
            "caution": caution,
            "comparison": comparison_choice(shape),
            "trend_by_grain": trend_by_grain(shape),
            "source_doc": (sidecar or {}).get("source"),
            "direction": (sidecar or {}).get("direction"),
            "group": (sidecar or {}).get("group"),
            "value": (sidecar or {}).get("value"),          # today's value, when the data-source build measured it
            "chart_max": (sidecar or {}).get("chart_max"),  # the largest value a chart mark is likely to show
            "value_format": (sidecar or {}).get("value_format"),
        }
        kpis.append(kpi)

    # 1) KPIs already defined in the data source as calculated fields
    for f in model.fields:
        if not (f.is_calc and not f.is_param and not f.hidden and f.datatype in NUMERIC and f.role == "measure"):
            continue
        cls = classify_formula(f.formula, lookup)
        is_record_count = f.display.strip().lower() in ("number of records", "record count")
        if cls == "literal" and not is_record_count:
            skipped.append({"name": f.display, "reason": "constant value (a threshold or helper), not a KPI"})
            continue
        if cls == "table_calc":
            skipped.append({"name": f.display, "reason": "uses table calculations, which need a specific view layout"})
            continue
        side = _match_sidecar(f, recs)
        shape = kpi_shape(f, "aggregate" if is_record_count else cls)
        caution = []
        if cls == "lod":
            agg = {"derivation": "Avg", "prefix": "avg"}
            caution.append("Level-of-detail (FIXED) KPI: each row carries the value for its own group, so charts show "
                           "the average across the rows in each mark. It is exact when compared at the level it was "
                           "defined at; check other breakdowns.")
        elif cls == "aggregate":
            agg = {"derivation": "User", "prefix": "usr"}
        else:  # row-level calculation (or record count)
            if shape in ("ratio", "level"):
                agg = {"derivation": "Avg", "prefix": "avg"}
            else:
                agg = {"derivation": "Sum", "prefix": "sum"}
        unknown = [r for r in formula_refs(f.formula) if model.find_field(r) is None]
        if unknown:
            caution.append("Formula references field(s) not found in the data source: " + ", ".join(sorted(set(unknown))))
        shown = re.sub(r"\[([^\]]+)\]", lambda m: f"[{model.find_field(m.group(1)).display}]" if model.find_field(m.group(1)) is not None
                       and model.find_field(m.group(1)).is_calc else m.group(0), f.formula)
        definition = (side or {}).get("definition") or f"Calculated field: {shown}"
        add_kpi(f, "calculated_field", agg, "row" if is_record_count else cls, shape, shown, definition, caution, side)

    have_defined = bool(kpis)

    # 2) Fall back to (or add) base measures
    if include_base_measures or not have_defined:
        for f in model.fields:
            if f.is_calc or f.is_param or f.hidden or f.role != "measure" or f.datatype not in NUMERIC:
                continue
            if _is_id_like(f, model) or set(tokens(f.display)) & {"latitude", "longitude", "lat", "lon", "long"}:
                continue
            shape = "level" if set(tokens(f.display)) & (LEVEL_TOKENS | RATIO_TOKENS) else "additive"
            avg = shape != "additive"
            agg = {"derivation": "Avg", "prefix": "avg"} if avg else {"derivation": "Sum", "prefix": "sum"}
            verb = "Average" if avg else "Total"
            side = _match_sidecar(f, recs)
            add_kpi(f, "base_measure", agg, "base", shape,
                    f"{'AVG' if avg else 'SUM'}([{f.display}])",
                    (side or {}).get("definition") or f"{verb} of {humanize(f.display)} across all rows",
                    [], side, name=f"{verb} {humanize(f.display)}")
        if not have_defined and kpis:
            warnings.append(
                "The data source has no KPI calculated fields, so the KPI list below is the plain numeric measures "
                "(each summed or averaged). To get real KPI definitions, add them to the data source first "
                "(tableau-datasource-builder-v2 turns a KPI dictionary or BRD into calculated fields)."
            )
        elif not kpis:
            warnings.append("No numeric measures or KPI calculated fields were found, so there is nothing to chart.")

    # sidecar KPIs that are not in the data source (informational)
    in_ds = {_norm(k["name"]) for k in kpis}
    ds_names = {f.name for f in model.fields}
    uniq, seen = [], set()
    for r in recs:
        if r.get("kind") or r.get("from_plan"):
            continue  # the semantic plan covers every star; kpis.json beside this data source says what belongs here
        key = _norm(r.get("name"))
        if not key or key in in_ds or key in seen:
            continue
        if r.get("internal") and f"[{r['internal']}]" in ds_names:
            continue
        seen.add(key)
        reason = "not present as a calculated field in this data source"
        if r.get("status") and r["status"] != "ok":
            reason = f"KPI dictionary status '{r['status']}': it was not added to the data source"
        uniq.append({"id": r.get("id"), "name": r["name"], "definition": r.get("definition"),
                     "reason": reason, "source": r.get("source")})

    # dimensions
    dim_fields = []
    for f in model.fields:
        if f.is_param or f.hidden or f.role != "dimension" or f.datatype not in CATEGORICAL:
            continue
        if f.is_calc and classify_formula(f.formula, lookup) in ("aggregate", "table_calc"):
            continue
        if re.search(r"\(.+\)\s*$", f.display) and _is_id_like(f, model):
            continue  # "batch_id (item_batch)": the same key repeated for a second joined table
        dim_fields.append(f)
    dims = [_dimension_record(f, model, dim_fields) for f in dim_fields]
    dims.sort(key=lambda d: -d["score"])  # stable: keeps data-source order within a score
    good = [d for d in dims if d["score"] >= 55]
    pick = good[:3] if len(good) >= 2 else dims[:3]
    picked = {d["field"] for d in pick}
    for d in dims:
        d["recommended"] = d["field"] in picked

    # dates
    snap = {_norm(r["field"]) for r in recs if r.get("kind") == "snapshot_date"}
    dates = [_date_record(f, snap) for f in model.fields
             if f.datatype in DATE_TYPES and not f.is_param and not f.hidden and not f.is_calc]
    dates.sort(key=lambda d: -d["score"])
    for i, d in enumerate(dates):
        d["recommended"] = (i == 0)

    if not dims:
        warnings.append("No categorical dimensions were found, so comparison charts are unavailable.")
    if not dates:
        warnings.append("No date fields were found, so trend charts are unavailable.")

    filters = resolve_filters(model, recs)

    conn = model.connections
    return {
        "schema": SCHEMA,
        "datasource": {
            "name": model.name,
            "file": os.path.basename(model.path),
            "fingerprint": model.fingerprint,
            "connections": conn,
            "tables": model.tables,
            "is_extract": model.is_extract,
            "field_count": len(model.fields),
        },
        "kpis": kpis,
        "dimensions": dims,
        "dates": dates,
        "grains": [{"key": g, "label": v[2]} for g, v in GRAINS.items()],
        "default_grain": DEFAULT_GRAIN,
        "not_in_datasource": uniq,
        "filters": filters,
        "skipped_fields": skipped,
        "warnings": warnings,
    }
