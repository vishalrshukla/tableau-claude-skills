"""Render the catalog dict as an interactive HTML page and a Markdown checklist."""
import json
import os
import sys

sys.dont_write_bytecode = True

from chart_rules import CHART_TYPES

TEMPLATE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "catalog_template.html")
SHAPE_LABEL = {"additive": "total / count", "ratio": "ratio / rate", "level": "average / level"}


def render_html(catalog):
    with open(TEMPLATE, encoding="utf-8") as fh:
        html = fh.read()
    # JSON inside a <script> block: make sure nothing in the data can close the tag or break the line
    data = json.dumps(catalog, ensure_ascii=False).replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    name = catalog["datasource"]["name"].replace("&", "&amp;").replace("<", "&lt;")
    html = html.replace("<title>KPI &amp; Analysis Catalog</title>", f"<title>KPI catalog - {name}</title>")
    return html.replace("__CATALOG_JSON__", data)


def _n(count, noun):
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _one_line(text, limit=170):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def render_md(catalog, html_name=None):
    ds = catalog["datasource"]
    conn = "; ".join(f"{c.get('class')}{' @ ' + c['server'] if c.get('server') else ''}" for c in ds.get("connections") or [])
    L = [f"# KPI and analysis catalog: {ds['name']}", "",
         f"Data source `{ds['file']}`{' · ' + conn if conn else ''}{' · extract' if ds.get('is_extract') else ''} · "
         f"{_n(len(catalog['kpis']), 'KPI')} · {_n(len(catalog['dimensions']), 'dimension')} · {_n(len(catalog['dates']), 'date field')}", ""]
    for w in catalog.get("warnings") or []:
        L += [f"> **Note:** {w}", ""]
    L += ["## How to choose", "",
          "Tick the boxes you want by changing `[ ]` to `[x]` (edit this file in any text editor and save it), then tell Claude "
          "it is ready. Or just reply in chat with the KPI ids, for example: "
          "*KPIs K01, K03; compare by category_name; trend by as_of_date monthly.*"]
    if html_name:
        L += ["", f"For a clickable version with per-KPI chart choices, open `{html_name}` in a browser."]
    L += ["", "## 1. KPIs", ""]
    if not catalog["kpis"]:
        L += ["_No KPIs were found in this data source._", ""]
    for k in catalog["kpis"]:
        origin = "KPI field" if k["origin"] == "calculated_field" else "base measure"
        L.append(f"- [ ] **{k['id']}** {k['name']} · {SHAPE_LABEL.get(k['shape'], k['shape'])} · {origin} <!-- kpi:{k['id']} -->")
        if k.get("definition") and not str(k["definition"]).startswith("Calculated field:"):
            L.append(f"  - {_one_line(k['definition'])}")
        L.append(f"  - Formula: `{_one_line(k['formula'], 200)}`")
        L.append(f"  - Best charts: comparison {CHART_TYPES[k['comparison']['best']]['label'].lower()}; "
                 f"trend {CHART_TYPES[k['trend_by_grain']['month']['best']]['label'].lower()} (monthly)")
        for c in k.get("caution") or []:
            L.append(f"  - ⚠ {_one_line(c, 260)}")
    L += ["", "## 2. What to build for each selected KPI", "",
          "- [x] KPI card (the number itself) <!-- analysis:card -->",
          "- [x] Comparison across the dimensions ticked in section 3 <!-- analysis:comparison -->",
          "- [x] Trend over the date fields ticked in section 4 <!-- analysis:trend -->", "",
          "## 3. Compare across dimensions", ""]
    if not catalog["dimensions"]:
        L += ["_No categorical dimensions were found._", ""]
    for d in catalog["dimensions"]:
        tick = "x" if d.get("recommended") else " "
        L.append(f"- [{tick}] **{d['name']}**{' (recommended)' if d['tier'] == 'recommended' else ''}: {d['why']} <!-- dim:{d['field']} -->")
    L += ["", "## 4. Trend over time", ""]
    if not catalog["dates"]:
        L += ["_No date fields were found, so trend charts are unavailable._", ""]
    for d in catalog["dates"]:
        tick = "x" if d.get("recommended") else " "
        L.append(f"- [{tick}] **{d['name']}**{' (recommended)' if d.get('recommended') else ''} <!-- date:{d['field']} -->")
        if d.get("note"):
            L.append(f"  - {d['note']}")
    grains = ", ".join(g["key"] for g in catalog["grains"])
    L += ["", f"- Trend grain ({grains}): `{catalog.get('default_grain', 'month')}` <!-- grain:trend -->", "",
          "## Chart choice, in short", "",
          "| Analysis | Chart | Why |", "|---|---|---|",
          "| Comparison | Horizontal bar, sorted high to low | Length is the most accurate way to compare categories; long labels stay readable |",
          "| Trend of a total or count | Columns for year/quarter, line for month/week/day | Few periods read best as columns, many as a line |",
          "| Trend of a rate, percentage or average | Line | Direction and change matter more than each value |",
          "| KPI card | Big number | The value at a glance |", ""]
    if catalog.get("not_in_datasource"):
        L += ["## Documented KPIs that are not in this data source", "",
              "These appear in a KPI document next to the data source but are not calculated fields in it, so they "
              "cannot be built here until they are added to the data source.", ""]
        for n in catalog["not_in_datasource"]:
            L.append(f"- {n['name']}{' (' + n['id'] + ')' if n.get('id') else ''}: {n['reason']}")
        L.append("")
    return "\n".join(L)
