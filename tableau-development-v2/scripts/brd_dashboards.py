"""Build the dashboards a BRD defines (from the semantic plan's "dashboards"), on one data source -- normally the
KPI summary table from tableau-hyper-extract-builder-v2, which holds every KPI including cross-fact ratios.

Only what the BRD lists is built. Each BRD dashboard becomes one Tableau dashboard:
    title + purpose / filter row / KPI tiles / the BRD's visuals / a note of what is not available and why.

Visual types (the plan's vocabulary):
    tiles      a KPI card per dashboard KPI
    bars       one horizontal bar chart per metric x dimension, sorted high to low
    share      each member's % of the total (vertical columns: Tableau's default 'table across' gives the share)
    top        top n members of a dimension by a metric
    trend      monthly line of each metric
    time_bars  monthly bars of a metric, coloured by a dimension (e.g. inflow vs outflow by transaction type)

The XML pieces are the ones verified in Tableau (see references/twb-xml-format.md); this module only arranges them.
"""
import copy
import hashlib

from lxml import etree

from chart_rules import GRAINS
from common import federated_name, qa
from twb_builder import (BuildError, Deps, _CARD_LABELS, _LABELS_ON, _dash_filter, _ref, _top_n_filter,
                         card_label, card_style, dashboard_window_xml, dashboard_xml, number_format, unique_sheet_name,
                         window_xml, workbook_datasource, worksheet_xml)


def _norm(s):
    return "".join(ch for ch in str(s or "").lower() if ch.isalnum())


def find_kpi(catalog, ref):
    """A plan metric reference ({ref, id, name, metric}) -> the catalog KPI in this data source, or None."""
    keys = {_norm(ref.get(k)) for k in ("id", "metric", "name", "ref") if ref.get(k)}
    for k in catalog["kpis"]:
        if _norm(k["id"]) in keys or _norm(k["name"]) in keys:
            return k
    return None


def build_brd_workbook(model, catalog, dashboards, filters, date_field=None):
    """dashboards: the plan's "dashboards"; filters: catalog["filters"]. Returns (xml, sheets, notes)."""
    ds_name = federated_name(model.fingerprint + "|" + (model.name or ""))
    notes = []

    def fld(ref):
        f = model.find_field(ref)
        if f is None:
            raise BuildError(f"field {ref} is not in the data source")
        return f

    def dim_field(col):
        f = model.find_field(col) or next((x for x in model.fields if x.physical == col), None)
        if f is None:
            raise BuildError(f"dimension {col} is not in the data source")
        return f

    # KPIs used anywhere, their number formats, and the share-of-total calcs
    used = {}
    for d in dashboards:
        for ref in d["kpis"] + [m for v in d["visuals"] for m in v["metrics"]]:
            k = find_kpi(catalog, ref) if ref.get("status") == "ok" else None
            if k:
                used[k["id"]] = k
    formats = {}
    for k in used.values():
        f = model.find_field(k["field"])
        fmt = number_format(k)
        if fmt and f is not None:
            formats[f.name] = fmt
            f.default_format = fmt
    captions = {}
    for flt in filters:
        f = model.find_field(flt["field"])
        if f is not None and flt.get("name"):
            captions[f.name] = flt["name"]
            f.caption = flt["name"]
    extra, share_field = [], {}
    from tds_reader import Field
    for d in dashboards:
        for v in d["visuals"]:
            if v["type"] != "share":
                continue
            for ref in v["metrics"]:
                k = find_kpi(catalog, ref)
                if not k or k["id"] in share_field:
                    continue
                base = fld(k["field"])
                el = etree.Element("column")
                internal = "[Calculation_share_" + hashlib.sha1(k["id"].encode()).hexdigest()[:10] + "]"
                for a, val in (("caption", f"{k['name']} % of total"), ("datatype", "real"), ("default-format", "p0.0%"),
                               ("name", internal), ("role", "measure"), ("type", "quantitative")):
                    el.set(a, val)
                calc = etree.SubElement(el, "calculation")
                calc.set("class", "tableau")
                calc.set("formula", f"{base.name} / TOTAL({base.name})")
                extra.append(el)
                nf = Field(copy.deepcopy(el))
                model.fields.append(nf)
                model.by_name[nf.name] = nf
                share_field[k["id"]] = nf
    ds_xml, ds_caption = workbook_datasource(model, ds_name, formats, captions, extra)

    date = fld(date_field) if date_field else None
    used_names, sheet_xml, sheets, by_key, legends, legend_fields = set(), [], [], {}, {}, {}
    filter_zone = {}

    def _non_null(inst):
        """Hide members where the KPI is empty: the summary table has rows of other datasets on which this
        dimension is NULL, and Tableau would show them as a 'Null' bar."""
        return (f'          <filter class="quantitative" column={qa(_ref(ds_name, inst))} included-values="non-null" />')

    def kinst(deps, k):
        return deps.instance(fld(k["field"]), k["agg"]["derivation"], k["agg"]["prefix"], "quantitative")

    def filter_instance(deps, flt):
        f = fld(flt["field"])
        if flt["kind"] == "date":
            return deps.instance(f, "None", "none", "nominal") if flt.get("snapshot") else deps.instance(f, "MY", "my", "ordinal")
        return deps.instance(f, "None", "none", "nominal")

    def with_filters(deps, sheet, fx, sl):
        for g, flt in enumerate(filters, start=1):
            inst = filter_instance(deps, flt)
            ref = _ref(ds_name, inst)
            if ref in sl:
                continue
            if flt["kind"] != "date":
                fx = "\n".join(x for x in (fx, _dash_filter(ds_name, inst, g)) if x)
            sl = sl + [ref]
            filter_zone.setdefault(g, []).append(sheet)
        return fx, sl

    def add_sheet(key, name, title, deps, kind, **kw):
        if key in by_key:
            return by_key[key]
        name = unique_sheet_name(name, used_names)
        fx, sl = with_filters(deps, name, kw.pop("filter_xml", ""), kw.pop("slices", []))
        sheet_xml.append(worksheet_xml(name=name, title=title, title_size=kw.pop("title_size", 13), ds=ds_name,
                                       ds_caption=ds_caption, deps=deps, filter_xml=fx, slices=sl,
                                       sheet_key="brd|" + "|".join(map(str, key)), **kw))
        sheets.append({"name": name, "kind": kind})
        by_key[key] = name
        return name

    def card(k):
        deps = Deps(model)
        i = kinst(deps, k)
        r = _ref(ds_name, i)
        return add_sheet(("card", k["id"]), f"{k['id']} {k['name']}", k["name"], deps, "card", title_size=12,
                         rows="", cols="", mark="Text", encodings=[f"<text column={qa(r)} />"],
                         table_style=card_style(r, formats.get(fld(k["field"]).name)),
                         customized_label=card_label(r), pane_style=_CARD_LABELS)

    def bars(k, col, top=None, title=None):
        deps = Deps(model)
        i = kinst(deps, k)
        f = dim_field(col)
        di = deps.instance(f, "None", "none", "nominal")
        fx, sl = _non_null(i), []
        if top:
            expr = fld(k["field"]).formula if k["agg"]["prefix"] == "usr" else f"SUM({k['field']})"
            fx, sl = fx + "\n" + _top_n_filter(ds_name, di, int(top), expr), [_ref(ds_name, di)]
        label = captions.get(f.name) or f.display.replace("_", " ")
        t = title or (f"Top {top} {label} by {k['name']}" if top else f"{k['name']} by {label}")
        return add_sheet(("bars", k["id"], f.name, top), t, t, deps, "bars",
                         rows=_ref(ds_name, di), cols=_ref(ds_name, i), mark="Bar", filter_xml=fx, slices=sl,
                         sort_xml=f'          <computed-sort column={qa(_ref(ds_name, di))} direction="DESC" '
                                  f'using={qa(_ref(ds_name, i))} />',
                         pane_style=_LABELS_ON)

    def share(k, col, title=None):
        sf = share_field.get(k["id"])
        deps = Deps(model)
        i = deps.instance(sf, "User", "usr", "quantitative")
        f = dim_field(col)
        di = deps.instance(f, "None", "none", "nominal")
        label = captions.get(f.name) or f.display.replace("_", " ")
        t = title or f"{k['name']} share by {label}"
        # dimension on Columns: the share calc's default 'table across' then runs across the members
        return add_sheet(("share", k["id"], f.name), t, t, deps, "share", filter_xml=_non_null(i),
                         rows=_ref(ds_name, i), cols=_ref(ds_name, di), mark="Bar", pane_style=_LABELS_ON)

    def trend(k, title=None):
        if date is None:
            raise BuildError("no date field for trends")
        deps = Deps(model)
        i = kinst(deps, k)
        deriv, prefix, glabel = GRAINS["month"]
        ti = deps.instance(date, deriv, prefix, "quantitative")
        t = title or f"{k['name']} by month"
        return add_sheet(("trend", k["id"]), t, t, deps, "trend", filter_xml=_non_null(i),
                         rows=_ref(ds_name, i), cols=_ref(ds_name, ti), mark="Line")

    def time_bars(k, col, title=None):
        if date is None:
            raise BuildError("no date field for monthly bars")
        deps = Deps(model)
        i = kinst(deps, k)
        deriv, prefix, glabel = GRAINS["month"]
        ti = deps.instance(date, deriv, prefix, "quantitative")
        f = dim_field(col)
        ci = deps.instance(f, "None", "none", "nominal")
        t = title or f"{k['name']} by month and {f.display.replace('_', ' ')}"
        sheet = add_sheet(("time_bars", k["id"], f.name), t, t, deps, "time_bars", filter_xml=_non_null(i),
                         rows=_ref(ds_name, i), cols=_ref(ds_name, ti), mark="Bar",
                         encodings=[f"<color column={qa(_ref(ds_name, ci))} />"])
        legends[sheet] = _ref(ds_name, ci)
        legend_fields[sheet] = f
        return sheet

    def plain(ref):
        if ref.get("status") == "needs_review":
            return "not in the semantic model yet"
        if ref.get("status") == "unknown":
            return "not a KPI of the model"
        return "not in this data source"

    built = []
    for d in dashboards:
        cards, charts, missing = [], [], []
        for ref in d["kpis"]:
            k = find_kpi(catalog, ref) if ref.get("status") == "ok" else None
            if k:
                cards.append(card(k))
            else:
                missing.append(f"{ref.get('id') or ref.get('ref')} {ref.get('name')}: " + plain(ref))
        for v in d["visuals"]:
            if v["type"] == "tiles":
                continue
            for ref in v["metrics"]:
                k = find_kpi(catalog, ref) if ref.get("status") == "ok" else None
                if not k:
                    missing.append(f"{v.get('title') or v['type']}: {ref.get('name')} is {plain(ref)}")
                    continue
                try:
                    if v["type"] == "bars":
                        charts += [bars(k, c) for c in v.get("by") or []]
                    elif v["type"] == "top":
                        charts += [bars(k, c, top=v.get("n") or 10, title=v.get("title")) for c in v.get("by") or []]
                    elif v["type"] == "share":
                        charts += [share(k, c, title=v.get("title")) for c in v.get("by") or []]
                    elif v["type"] == "trend":
                        charts.append(trend(k, title=None if len(v["metrics"]) > 1 else v.get("title")))
                    elif v["type"] == "time_bars":
                        charts += [time_bars(k, c, title=v.get("title")) for c in v.get("color") or []]
                except BuildError as e:
                    missing.append(f"{v.get('title') or v['type']}: {e}")
        for nb in d.get("not_built") or []:
            missing.append(f"{nb['visual']}: {nb['why']}")
        built.append({"dash": d, "cards": cards, "charts": charts, "missing": missing})
        notes += [f"{d['id']} {d['name']}: {m}" for m in missing]

    if not sheets:
        raise BuildError("nothing to build: none of the BRD dashboards' KPIs are in this data source")

    # data-source-wide date filters (the verified <shared-views> form); categorical ones are already on every sheet
    shared = ""
    date_filters = [f for f in filters if f["kind"] == "date"]
    if date_filters:
        sdeps, fx = Deps(model), []
        for flt in date_filters:
            inst = filter_instance(sdeps, flt)
            ctx = ' context="true"' if flt.get("snapshot") else ""
            fx.append(f'      <filter class="categorical" column={qa(_ref(ds_name, inst))}{ctx}>\n'
                      f'        <groupfilter function="level-members" level={qa(inst)} user:ui-enumeration="all" '
                      f'user:ui-marker="enumerate" />\n      </filter>')
        shared = ('  <shared-views>\n'
                  f'    <shared-view name={qa(ds_name)}>\n'
                  f'      <datasources>\n        <datasource caption={qa(ds_caption)} name={qa(ds_name)} />\n      </datasources>\n'
                  + sdeps.xml(ds_name, 6) + "\n" + "\n".join(fx) + '\n    </shared-view>\n  </shared-views>\n')

    dash_xml, windows, dash_names = [], [], []
    for n, b in enumerate(built):
        d = b["dash"]
        rows = [("card", b["cards"][i:i + 4]) for i in range(0, len(b["cards"]), 4)]
        rows += [("chart", b["charts"][i:i + 2]) for i in range(0, len(b["charts"]), 2)]
        on_dash = [s for _, names in rows for s in names]
        if not on_dash:
            notes.append(f"{d['id']} {d['name']}: nothing to show yet, dashboard not built")
            continue
        wanted = d.get("filters", "all")
        zones, ddeps = [], Deps(model)
        for g, flt in enumerate(filters, start=1):
            if wanted != "all" and flt["name"] not in wanted:
                continue
            carriers = filter_zone.get(g) or []
            sheet = next((c for c in carriers if c in on_dash), carriers[0] if carriers else None)
            if sheet is None:
                continue
            inst = filter_instance(ddeps, flt)
            zones.append((sheet, _ref(ds_name, inst), "checkdropdown"))
        for s_ in on_dash:
            if s_ in legend_fields:
                ddeps.instance(legend_fields[s_], "None", "none", "nominal")
        dname = unique_sheet_name(f"{d['id']} {d['name']}" if d.get("id") else d["name"], used_names)
        subtitle = d.get("purpose") or ""
        if b["missing"]:
            subtitle += ("  " if subtitle else "") + "Not shown yet: " + "; ".join(b["missing"])
        dash_xml.append(dashboard_xml(dname, d["name"], subtitle[:900], rows, ds_name, ds_caption, zones,
                                      ddeps.xml(ds_name, 0) if (zones or any(x in legend_fields for x in on_dash)) else "",
                                      {s: legends[s] for s in on_dash if s in legends}))
        windows.append(dashboard_window_xml(dname, ds_name, on_dash, active=(n == 0)))
        dash_names.append(dname)
    windows += [window_xml(s["name"], ds_name, False) for s in sheets]

    manifest = ("  <document-format-change-manifest>\n"
                "    <SheetIdentifierTracking />\n"
                "    <SortTagCleanup />\n"
                "    <WindowsPersistSimpleIdentifiers />\n"
                "  </document-format-change-manifest>\n")
    head = ('<workbook source-build="0.0.0 (0000.0.0.0)" source-platform="win" version="18.1" '
            'xmlns:user="http://www.tableausoftware.com/xml/user">\n')
    xml = ("<?xml version='1.0' encoding='utf-8' ?>\n\n" + head + manifest +
           '  <preferences>\n'
           '    <preference name="ui.encoding.shelf.height" value="24" />\n'
           '    <preference name="ui.shelf.height" value="26" />\n'
           '  </preferences>\n'
           '  <datasources>\n' + ds_xml + '\n  </datasources>\n'
           + shared +
           '  <worksheets>\n' + "\n".join(sheet_xml) + '\n  </worksheets>\n'
           '  <dashboards>\n' + "\n".join(dash_xml) + '\n  </dashboards>\n'
           '  <windows source-height="30">\n' + "\n".join(windows) + '\n  </windows>\n'
           '</workbook>\n')
    return xml, sheets + [{"name": n, "kind": "dashboard"} for n in dash_names], notes
