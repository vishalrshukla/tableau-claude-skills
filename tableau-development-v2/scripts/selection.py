"""Turn a user's choices into a build plan.

Choices reach the builder three ways, all normalized to the same dict:
  * kpi_selection.json  - downloaded from the HTML catalog page
  * the Markdown catalog - with `- [x]` boxes ticked by hand
  * command-line / chat values - `--kpis K01,K03 --dimensions category_name --trend as_of_date:month`

See references/selection-format.md.
"""
import json
import re
import sys

sys.dont_write_bytecode = True

from chart_rules import COMPARISON_OPTIONS, DEFAULT_GRAIN, GRAINS, TREND_OPTIONS

SCHEMA = "tableau-development/selection/v1"


class SelectionError(Exception):
    pass


def _norm(s):
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


# ---------- reading a selection file ----------

def parse_md_selection(text):
    """Read ticked `- [x]` boxes from the Markdown catalog (each box carries a hidden <!-- kind:key --> marker)."""
    sel = {"schema": SCHEMA, "kpis": [], "dimensions": [], "trends": [], "analyses": {"card": True, "comparison": True, "trend": True}}
    grain = DEFAULT_GRAIN
    dates = []
    for line in text.splitlines():
        m = re.search(r"<!--\s*(\w+):([^>]*?)\s*-->", line)
        if not m:
            continue
        kind, key = m.group(1), m.group(2).strip()
        if kind == "grain":
            g = re.search(r"`([a-zA-Z]+)`", line)
            if g:
                grain = g.group(1).lower()
            continue
        ticked = re.match(r"\s*[-*]\s*\[[xX]\]", line) is not None
        is_box = re.match(r"\s*[-*]\s*\[[ xX]\]", line) is not None
        if not is_box:
            continue
        if kind == "analysis":
            sel["analyses"][key] = ticked
        elif not ticked:
            continue
        elif kind == "kpi":
            sel["kpis"].append({"id": key})
        elif kind == "dim":
            sel["dimensions"].append({"field": key})
        elif kind == "date":
            dates.append(key)
    sel["trends"] = [{"field": d, "grain": grain} for d in dates]
    return sel


def load_selection_file(path):
    with open(path, encoding="utf-8-sig") as fh:
        text = fh.read()
    if path.lower().endswith(".md"):
        return parse_md_selection(text)
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise SelectionError(f"{path} is not valid JSON ({e}). Expected the file downloaded from the catalog page.")


# ---------- resolving against the catalog ----------

def _find_kpi(catalog, key):
    k = _norm(key)
    for kpi in catalog["kpis"]:
        if _norm(kpi["id"]) == k:
            return kpi
    for kpi in catalog["kpis"]:
        if _norm(kpi["name"]) == k:
            return kpi
    return None


def _find_dim(catalog, key):
    k = _norm(key)
    for d in catalog["dimensions"]:
        if _norm(d["field"]) == k or _norm(d["name"]) == k:
            return d
    return None


def _find_date(catalog, key):
    k = _norm(key)
    for d in catalog["dates"]:
        if _norm(d["field"]) == k or _norm(d["name"]) == k:
            return d
    return None


def selection_from_cli(catalog, kpis=None, dimensions=None, trends=None, no_card=False, no_comparison=False, no_trend=False):
    """kpis/dimensions: comma list or 'all' / 'recommended'; trends: list of 'field[:grain]' or 'recommended'."""
    sel = {"schema": SCHEMA, "kpis": [], "dimensions": [], "trends": [],
           "analyses": {"card": not no_card, "comparison": not no_comparison, "trend": not no_trend}}
    if kpis:
        ids = [k["id"] for k in catalog["kpis"]] if kpis.strip().lower() == "all" else [x.strip() for x in kpis.split(",") if x.strip()]
        sel["kpis"] = [{"id": i} for i in ids]
    if dimensions:
        low = dimensions.strip().lower()
        if low == "recommended":
            fields = [d["field"] for d in catalog["dimensions"] if d.get("recommended")]
        elif low == "all":
            fields = [d["field"] for d in catalog["dimensions"] if d["tier"] != "id"]
        else:
            fields = [x.strip() for x in dimensions.split(",") if x.strip()]
        sel["dimensions"] = [{"field": f} for f in fields]
    for t in trends or []:
        if t.strip().lower() == "recommended":
            for d in catalog["dates"]:
                if d.get("recommended"):
                    sel["trends"].append({"field": d["field"], "grain": catalog.get("default_grain", DEFAULT_GRAIN)})
        else:
            fld, _, grain = t.partition(":")
            sel["trends"].append({"field": fld.strip(), "grain": (grain or catalog.get("default_grain", DEFAULT_GRAIN)).strip().lower()})
    return sel


def resolve_plan(catalog, sel):
    """Validate a normalized selection against the catalog and produce the plan the builder consumes."""
    warnings = []
    analyses = {"card": True, "comparison": True, "trend": True}
    analyses.update(sel.get("analyses") or {})

    if sel.get("fingerprint") and sel["fingerprint"] != catalog["datasource"]["fingerprint"]:
        raise SelectionError("this selection was made for a different version of the data source. "
                             "Re-run the catalog step and select again.")

    kpi_entries, unknown = [], []
    seen = set()
    for item in sel.get("kpis") or []:
        item = {"id": item} if isinstance(item, str) else item
        kpi = _find_kpi(catalog, item.get("id") or item.get("name") or "")
        if kpi is None:
            unknown.append(item.get("id") or item.get("name"))
            continue
        if kpi["id"] in seen:
            continue
        seen.add(kpi["id"])
        cc, tc = item.get("comparison_chart"), item.get("trend_chart")
        if cc and cc not in COMPARISON_OPTIONS:
            warnings.append(f"{kpi['id']}: unknown comparison chart '{cc}', using the best fit"); cc = None
        if tc and tc not in TREND_OPTIONS:
            warnings.append(f"{kpi['id']}: unknown trend chart '{tc}', using the best fit"); tc = None
        kpi_entries.append({
            "kpi": kpi,
            "card": bool(item.get("card", analyses["card"])),
            "comparison": bool(item.get("comparison", analyses["comparison"])),
            "trend": bool(item.get("trend", analyses["trend"])),
            "comparison_chart": cc, "trend_chart": tc,
        })
    if unknown:
        valid = ", ".join(k["id"] for k in catalog["kpis"])
        raise SelectionError(f"unknown KPI id(s): {', '.join(str(u) for u in unknown)}. Valid ids: {valid}")
    if not kpi_entries:
        raise SelectionError("no KPIs selected. Choose at least one KPI.")

    dim_entries, unknown = [], []
    for item in sel.get("dimensions") or []:
        item = {"field": item} if isinstance(item, str) else item
        d = _find_dim(catalog, item.get("field") or item.get("name") or "")
        if d is None:
            unknown.append(item.get("field") or item.get("name"))
            continue
        top_n = item["top_n"] if "top_n" in item else d.get("top_n")
        try:
            top_n = int(top_n) if top_n not in (None, "", 0) else None
        except (TypeError, ValueError):
            warnings.append(f"{d['name']}: Top N '{top_n}' is not a number, showing all members"); top_n = None
        if all(e["dim"]["field"] != d["field"] for e in dim_entries):
            dim_entries.append({"dim": d, "top_n": top_n})
    if unknown:
        valid = ", ".join(d["name"] for d in catalog["dimensions"])
        raise SelectionError(f"unknown dimension(s): {', '.join(str(u) for u in unknown)}. Available: {valid}")

    trend_entries, unknown = [], []
    for item in sel.get("trends") or []:
        item = {"field": item} if isinstance(item, str) else item
        d = _find_date(catalog, item.get("field") or item.get("name") or "")
        if d is None:
            unknown.append(item.get("field") or item.get("name"))
            continue
        grain = (item.get("grain") or catalog.get("default_grain", DEFAULT_GRAIN)).lower()
        if grain not in GRAINS:
            raise SelectionError(f"unknown date grain '{grain}'. Use one of: {', '.join(GRAINS)}")
        trend_entries.append({"date": d, "grain": grain})
    if unknown:
        valid = ", ".join(d["name"] for d in catalog["dates"])
        raise SelectionError(f"unknown date field(s): {', '.join(str(u) for u in unknown)}. Available: {valid}")

    if any(e["comparison"] for e in kpi_entries) and not dim_entries:
        warnings.append("comparison analysis was requested but no dimension was selected, so no comparison sheets are built")
    if any(e["trend"] for e in kpi_entries) and not trend_entries:
        warnings.append("trend analysis was requested but no date field was selected, so no trend sheets are built")

    # a date the semantic layer marks as a snapshot date: cards and comparisons read the latest snapshot only
    snapshot = next((d for d in catalog.get("dates", []) if d.get("snapshot")), None)
    return {"kpis": kpi_entries, "dimensions": dim_entries, "trends": trend_entries,
            "name": sel.get("workbook_name"), "warnings": warnings, "snapshot_date": snapshot,
            "filters": catalog.get("filters", [])}
