"""Generate a Tableau workbook (.twb XML) with one worksheet per selected KPI / analysis.

Every XML shape here was copied from Tableau-authored workbooks (the Superstore and World Indicators
samples that ship with Tableau Desktop) and is checked against Tableau's official schema by
validate_twb.py, and was opened in Tableau Desktop 2026.2 to confirm. See references/twb-xml-format.md for what was verified and where.

The data source is embedded as-is (its calculated KPI fields included), so the worksheets only ever
point at fields the data source already defines.
"""
import copy
import re
import sys

sys.dont_write_bytecode = True

from lxml import etree

from chart_rules import CHART_TYPES, GRAINS
from common import det_uuid, federated_name, formula_refs, qa, qt

# The workbook is written in file-format version 18.1: the format Tableau Desktop (2026.2 included) still writes for
# its own sample workbooks, and which opens in Tableau 2018.1 and later. Tableau 2026.2 rejected the newer
# "26.1 + ManifestByVersion" layout that its published schema describes; see references/twb-xml-format.md.

SUFFIX = {"nominal": "nk", "ordinal": "ok", "quantitative": "qk"}
_BAD_SHEET_CHARS = re.compile(r"[\[\]:*?/\\<>|\"\x00-\x1f]")


class BuildError(Exception):
    pass


# ---------- dependencies (columns + column-instances a worksheet touches) ----------

class Deps:
    def __init__(self, model):
        self.model = model
        self.columns = {}     # name -> Field
        self.instances = {}   # inst name -> dict

    def add_field(self, field, _seen=None):
        _seen = _seen if _seen is not None else set()
        if field.name in _seen:
            return
        _seen.add(field.name)
        self.columns[field.name] = field
        if field.is_calc:
            for ref in formula_refs(field.formula):
                dep = self.model.find_field(ref)
                if dep is not None:
                    self.add_field(dep, _seen)

    def instance(self, field, derivation, prefix, type_):
        self.add_field(field)
        inst = f"[{prefix}:{field.name[1:-1]}:{SUFFIX[type_]}]"
        self.instances[inst] = {"column": field.name, "derivation": derivation, "name": inst, "type": type_}
        return inst

    def xml(self, ds_name, indent):
        pad = " " * indent
        out = [f'{pad}<datasource-dependencies datasource={qa(ds_name)}>']
        for name in sorted(self.columns, key=str.lower):
            f = self.columns[name]
            attrs = []
            if f.caption:
                attrs.append(("caption", f.caption))
            attrs.append(("datatype", f.datatype))
            if f.default_format:
                attrs.append(("default-format", f.default_format))
            attrs += [("name", f.name), ("role", f.role), ("type", f.type)]
            head = " ".join(f"{k}={qa(v)}" for k, v in attrs)
            if f.is_calc:
                out.append(f'{pad}  <column {head}>')
                out.append(f'{pad}    <calculation class="tableau" formula={qa(f.formula)} />')
                out.append(f'{pad}  </column>')
            else:
                out.append(f'{pad}  <column {head} />')
        for name in sorted(self.instances, key=str.lower):
            i = self.instances[name]
            out.append(f'{pad}  <column-instance column={qa(i["column"])} derivation={qa(i["derivation"])} '
                       f'name={qa(i["name"])} pivot="key" type={qa(i["type"])} />')
        out.append(f'{pad}</datasource-dependencies>')
        return "\n".join(out)


# ---------- worksheet ----------

def _ref(ds, inst):
    return f"[{ds}].{inst}"


def _title_xml(text, size, pad):
    return (f'{pad}<layout-options>\n{pad}  <title>\n{pad}    <formatted-text>\n'
            f'{pad}      <run fontsize={qa(size)}>{qt(text)}</run>\n'
            f'{pad}    </formatted-text>\n{pad}  </title>\n{pad}</layout-options>')


def _top_n_filter(ds, dim_inst, n, expression):
    d, lvl = _ref(ds, dim_inst), dim_inst
    return (
        f'          <filter class="categorical" column={qa(d)}>\n'
        f'            <groupfilter count={qa(n)} end="top" function="end" units="records" '
        f'user:ui-marker="end" user:ui-top-by-field="true">\n'
        f'              <groupfilter direction="DESC" expression={qa(expression)} function="order" user:ui-marker="order">\n'
        f'                <groupfilter function="level-members" level={qa(lvl)} user:ui-enumeration="all" '
        f'user:ui-marker="enumerate" />\n'
        f'              </groupfilter>\n'
        f'            </groupfilter>\n'
        f'          </filter>'
    )


def worksheet_xml(*, name, title, title_size, ds, ds_caption, deps, rows, cols, mark, encodings=(),
                  filter_xml="", sort_xml="", slices=(), table_style="", pane_style="", sheet_key,
                  customized_label=""):
    enc = ""
    if encodings:
        enc = "\n            <encodings>\n" + "\n".join(f"              {e}" for e in encodings) + "\n            </encodings>"
    slices_xml = ""
    if slices:
        slices_xml = "\n          <slices>\n" + "\n".join(f"            <column>{qt(s)}</column>" for s in slices) + "\n          </slices>"
    style = f"\n        <style>\n{table_style}\n        </style>" if table_style else "\n        <style />"
    pstyle = f"\n            <style>\n{pane_style}\n            </style>" if pane_style else ""
    parts = [
        f'    <worksheet name={qa(name)}>',
        _title_xml(title, title_size, "      "),
        '      <table>',
        '        <view>',
        '          <datasources>',
        f'            <datasource caption={qa(ds_caption)} name={qa(ds)} />',
        '          </datasources>',
        deps.xml(ds, 10),
    ]
    if filter_xml:
        parts.append(filter_xml)
    if sort_xml:
        parts.append(sort_xml)
    body = "\n".join(parts) + slices_xml + "\n          <aggregation value=\"true\" />\n        </view>" + style + (
        '\n        <panes>\n'
        '          <pane selection-relaxation-option="selection-relaxation-allow">\n'
        '            <view>\n              <breakdown value="auto" />\n            </view>\n'
        f'            <mark class={qa(mark)} />{enc}{customized_label}{pstyle}\n'
        '          </pane>\n        </panes>\n'
        f'        <rows>{qt(rows)}</rows>\n'
        f'        <cols>{qt(cols)}</cols>\n'
        '      </table>\n'
        f'      <simple-id uuid={qa(det_uuid("sheet", ds, sheet_key))} />\n'
        '    </worksheet>'
    )
    return body


_LABELS_ON = ('              <style-rule element="mark">\n'
              '                <format attr="mark-labels-show" value="true" />\n'
              '                <format attr="mark-labels-cull" value="true" />\n'
              '              </style-rule>')


def card_style(field_ref=None, number_format=None):
    """KPI card text: big, bold, centred. Large totals get a whole-number format so they fit a card
    (Tableau shows ###### when the number is wider than the cell)."""
    fmt = (f'            <format attr="text-format" field={qa(field_ref)} value={qa(number_format)} />\n'
           if field_ref and number_format else "")
    return ('          <style-rule element="cell">\n'
            + fmt +
            '            <format attr="text-align" value="center" />\n'
            '          </style-rule>\n' + _CARD_DIV)


UNITS = ((1e12, "Tn", 4), (1e9, "Bn", 3), (1e6, "Mn", 2), (1e3, "K", 1))


def number_format(k):
    """Tableau number format for a KPI: K / Mn / Bn / Tn picked from the size the data-source build measured
    (kpi_values.json), a percentage for rates. None when the size is unknown. A percent / currency format already
    on the field wins."""
    own = k.get("format") or ""
    if own.startswith(("p", "c")):
        return own
    v = k.get("chart_max") if k.get("chart_max") is not None else k.get("value")
    try:
        a = abs(float(v))
    except (TypeError, ValueError):
        return None
    kind = (k.get("value_format") or "").lower()
    if kind == "percent":
        # a ratio shows as a percentage (6,680% is a real finding, not 66.8); only a formula that already
        # multiplies by 100 keeps a plain number
        already = re.search(r"\*\s*100(\.0*)?\b|\b100(\.0*)?\s*\*", k.get("formula") or "")
        return "n#,##0.0" if already else "p0.0%"
    if kind == "days":
        return "n#,##0"
    if kind == "ratio":
        return "n#,##0.00"
    for size, suffix, commas in UNITS:
        if a >= size:
            body = f"#,##0{',' * commas}.{'00' if a / size < 10 else '0'}{suffix}"
            return f"n{body};-{body}"
    if float(v).is_integer():
        return "n#,##0"           # a count such as 6 orders, not 6.00
    return "n#,##0.00" if a < 100 else "n#,##0"


def card_label(field_ref, size=20):
    """The card's number is drawn as a mark label, as in a card verified in Tableau 2026.2: a big cell value
    that is wider than the cell turns into ######, a label does not."""
    return ('\n            <customized-label>\n              <formatted-text>\n'
            f'                <run bold="true" fontcolor="#1f3b57" fontsize="{size}">{qt("<" + field_ref + ">")}</run>\n'
            '              </formatted-text>\n            </customized-label>')


_CARD_LABELS = ('              <style-rule element="mark">\n'
                '                <format attr="mark-color" value="#1f3b57" />\n'
                '                <format attr="mark-labels-show" value="true" />\n'
                '                <format attr="mark-labels-cull" value="false" />\n'
                '              </style-rule>')


_CARD_DIV = (
               '          <style-rule element="table-div">\n'
               '            <format attr="line-visibility" scope="cols" value="off" />\n'
               '            <format attr="line-visibility" scope="rows" value="off" />\n'
               '          </style-rule>')


def window_xml(name, ds, first):
    maximized = ' maximized="true"' if first is True else ""
    return (
        f'    <window class="worksheet"{maximized} name={qa(name)}>\n'
        '      <cards>\n'
        '        <edge name="left">\n          <strip size="160">\n'
        '            <card type="pages" />\n            <card type="filters" />\n            <card type="marks" />\n'
        '          </strip>\n        </edge>\n'
        '        <edge name="top">\n'
        '          <strip size="2147483647">\n            <card type="columns" />\n          </strip>\n'
        '          <strip size="2147483647">\n            <card type="rows" />\n          </strip>\n'
        '          <strip size="31">\n            <card type="title" />\n          </strip>\n'
        '        </edge>\n      </cards>\n'
        f'      <simple-id uuid={qa(det_uuid("window", ds, name))} />\n'
        '    </window>'
    )


# ---------- dashboard ----------
# Structure copied from a generated workbook that was opened and checked in Tableau Desktop 2026.2
# (fixed-size dashboard, vertical flow of horizontal flow rows, `fixed-size`/`is-fixed` on each row so
# unequal heights are honoured, worksheet zones referenced by name).

DASH_WIDTH = 1400
_ZONE_STYLE = ("<zone-style><format attr='border-color' value='#d9d9d9' /><format attr='border-style' value='solid' />"
               "<format attr='border-width' value='1' /><format attr='margin' value='4' /></zone-style>")
_PLAIN_STYLE = ("<zone-style><format attr='border-color' value='#000000' /><format attr='border-style' value='none' />"
                "<format attr='border-width' value='0' /><format attr='margin' value='2' /></zone-style>")


LATEST_SNAPSHOT = "[Calculation_latest_snapshot]"


def latest_snapshot_column(date_field):
    """A workbook calculated field: TRUE on rows of the latest snapshot date. FIXED is computed after context
    filters, so with the reference-date filter in context it means 'latest within the selection'. Filtering on this
    field (not on the date itself) leaves the date column with one filter, which Tableau can share across sheets."""
    el = etree.Element("column")
    for k, v in (("caption", "Latest snapshot"), ("datatype", "boolean"), ("name", LATEST_SNAPSHOT),
                 ("role", "dimension"), ("type", "nominal")):
        el.set(k, v)
    calc = etree.SubElement(el, "calculation")
    calc.set("class", "tableau")
    calc.set("formula", f"{date_field.name} = {{FIXED : MAX({date_field.name})}}")
    return el


def _true_filter(ds, inst):
    return (f'          <filter class="categorical" column={qa(_ref(ds, inst))}>\n'
            f'            <groupfilter function="member" level={qa(inst)} member="true" user:ui-domain="database" '
            f'user:ui-enumeration="inclusive" user:ui-marker="enumerate" />\n'
            f'          </filter>')


def _dash_filter(ds, inst, group, context=False):
    """A dashboard-wide quick filter: the same categorical filter, with the same filter-group, on every sheet it
    applies to (the pattern of a dashboard verified in Tableau 2026.2). A context filter is applied before Top N."""
    ctx = ' context="true"' if context else ""
    return (f'          <filter class="categorical" column={qa(_ref(ds, inst))}{ctx} filter-group="{group}">\n'
            f'            <groupfilter function="level-members" level={qa(inst)} user:ui-enumeration="all" '
            f'user:ui-marker="enumerate" />\n'
            f'          </filter>')


def plan_dashboard(sheets, cards_per_row=4, charts_per_row=2, max_charts=8):
    """Rows of sheet names: KPI cards first, then one comparison and one trend per KPI, in KPI order."""
    cards = [s["name"] for s in sheets if s["analysis"] == "KPI card"]
    charts, seen = [], set()
    for kind in ("Trend", "Comparison"):
        for s in sheets:
            if s["analysis"].startswith(kind) and (s["kpi"], kind) not in seen:
                seen.add((s["kpi"], kind))
                charts.append(s["name"])
    charts = charts[:max_charts]
    rows = [("card", cards[i:i + cards_per_row]) for i in range(0, len(cards), cards_per_row)]
    rows += [("chart", charts[i:i + charts_per_row]) for i in range(0, len(charts), charts_per_row)]
    return rows


def dashboard_xml(name, title, subtitle, rows, ds, ds_caption, filter_zones=(), deps_xml="", legends=None):
    heights = {"title": 60, "filters": 56, "card": 140, "chart": 300}
    if filter_zones:
        rows = [("filters", list(filter_zones))] + list(rows)
    total = heights["title"] + sum(heights[k] for k, _ in rows)
    ids = iter(range(3, 10_000))
    y = 0

    def unit(px):
        return int(round(px * 100000 / total))

    parts, row_y = [], 0
    tid, sid, rid = next(ids), next(ids), next(ids)
    h = unit(heights["title"])
    parts.append(
        f"<zone h='{h}' id='{rid}' w='100000' x='0' y='0' param='horz' type-v2='layout-flow' "
        f"fixed-size='{heights['title']}' is-fixed='true'>"
        f"<zone h='{h}' id='{tid}' w='60000' x='0' y='0' type-v2='text'><formatted-text>"
        f"<run fontsize='18' bold='true' fontcolor='#1f3b57'>{xml_escape(title)}</run></formatted-text>{_PLAIN_STYLE}</zone>"
        f"<zone h='{h}' id='{sid}' w='40000' x='60000' y='0' type-v2='text'><formatted-text>"
        f"<run fontsize='9' fontcolor='#666666'>{xml_escape(subtitle)}</run></formatted-text>{_PLAIN_STYLE}</zone></zone>")
    row_y = h
    for kind, names in rows:
        h = unit(heights[kind])
        width = 100000 // max(1, len(names))
        if kind == "filters":
            inner = "".join(
                f"<zone h='{h}' id='{next(ids)}' w='{width}' x='{i * width}' y='{row_y}' mode={qa(mode)} "
                f"name={qa(sheet)} param={qa(ref)} type-v2='filter'>{_PLAIN_STYLE}</zone>"
                for i, (sheet, ref, mode) in enumerate(names))
            parts.append(f"<zone h='{h}' id='{next(ids)}' w='100000' x='0' y='{row_y}' param='horz' "
                         f"type-v2='layout-flow' fixed-size='{heights[kind]}' is-fixed='true'>{inner}</zone>")
            row_y += h
            continue
        # pin each zone's width: Tableau ignores equal widths in a flow container unless they are fixed
        legends = legends or {}
        legend_px = 190
        px = max(120, (DASH_WIDTH - 16 - legend_px * sum(1 for n in names if n in legends)) // max(1, len(names)))
        zones_xml = []
        for i, n in enumerate(names):
            zones_xml.append(
                f"<zone h='{h}' id='{next(ids)}' w='{width}' x='{i * width}' y='{row_y}' name={qa(n)} "
                f"fixed-size='{px}' is-fixed='true'>"
                f"<layout-cache minheight='60' minwidth='120' type-h='scalable' type-w='scalable' />{_ZONE_STYLE}</zone>")
            if n in legends:
                # the colour legend of a sheet coloured by a dimension, right of the chart
                zones_xml.append(
                    f"<zone h='{h}' id='{next(ids)}' w='{unit(legend_px)}' x='{i * width}' y='{row_y}' name={qa(n)} "
                    f"param={qa(legends[n])} type-v2='color' fixed-size='{legend_px}' is-fixed='true'>{_PLAIN_STYLE}</zone>")
        inner = "".join(zones_xml)
        parts.append(f"<zone h='{h}' id='{next(ids)}' w='100000' x='0' y='{row_y}' param='horz' type-v2='layout-flow' "
                     f"fixed-size='{heights[kind]}' is-fixed='true'>{inner}</zone>")
        row_y += h
    zones = (f"<zones><zone h='100000' id='1' type-v2='layout-basic' w='100000' x='0' y='0'>"
             f"<zone h='100000' id='2' w='100000' x='0' y='0' param='vert' type-v2='layout-flow'>"
             + "".join(parts) + "</zone></zone></zones>")
    return (f"    <dashboard name={qa(name)}><layout-options><title><formatted-text><run>{xml_escape(name)}</run>"
            f"</formatted-text></title></layout-options>"
            f"<size maxheight='{total}' maxwidth='{DASH_WIDTH}' minheight='{total}' minwidth='{DASH_WIDTH}' sizing-mode='fixed' />"
            f"<datasources><datasource caption={qa(ds_caption)} name={qa(ds)} /></datasources>"
            + deps_xml + zones + f"<simple-id uuid={qa(det_uuid('dashboard', ds, name))} /></dashboard>")


def dashboard_window_xml(name, ds, sheet_names, active=True):
    vps = "".join(f"<viewpoint name={qa(n)}><zoom type='entire-view' /></viewpoint>" for n in sheet_names)
    maxed = " maximized='true'" if active else ""
    return (f"    <window class='dashboard'{maxed} name={qa(name)}><viewpoints>{vps}</viewpoints>"
            f"<active id='-1' /><simple-id uuid={qa(det_uuid('dashboard-window', ds, name))} /></window>")


def xml_escape(text):
    return (str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


# ---------- datasource embedding ----------

_FCP = re.compile(r"^_\.fcp\.[^.]+\.(true|false)\.\.\.(.+)$")


def flatten_feature_flags(root):
    """Data sources saved by Tableau Desktop carry pairs of alternates named `_.fcp.<Feature>.true...<name>` and
    `_.fcp.<Feature>.false...<name>`: a reader with the feature on takes the first, one with it off takes the second.
    The workbook this skill writes declares none of those features (see references/twb-xml-format.md), so keep the
    `.false` alternates (renamed to their plain name) and drop the `.true` ones. Does nothing for data sources
    without such elements, which is everything the data-source skills write."""
    for el in list(root.iter()):
        if not isinstance(el.tag, str):
            continue
        m = _FCP.match(el.tag)
        if m and el.getparent() is not None:
            if m.group(1) == "true":
                el.getparent().remove(el)
                continue
            el.tag = m.group(2)
        for attr in list(el.attrib):
            am = _FCP.match(attr)
            if am:
                value = el.attrib.pop(attr)
                if am.group(1) == "false":
                    el.set(am.group(2), value)


def workbook_datasource(model, ds_name, formats=None, captions=None, extra_columns=()):
    """A copy of the .tds <datasource> shaped for a workbook: named `federated.<id>`, tds-only
    attributes and the .tds manifest dropped. Everything else (connection, fields, KPI calculations) is untouched."""
    ds = copy.deepcopy(model.root)
    caption = model.name
    for col in ds.iter("{*}column", "column"):
        if formats and col.get("name") in formats:
            col.set("default-format", formats[col.get("name")])
        if captions and col.get("name") in captions:
            col.set("caption", captions[col.get("name")])
    if extra_columns:
        cols = [c for c in ds if isinstance(c.tag, str) and etree.QName(c).localname == "column"]
        anchor = cols[-1] if cols else None
        for el in extra_columns:
            if anchor is not None:
                anchor.addnext(el)
                anchor = el
            else:
                ds.append(el)
    for attr in ("formatted-name", "caption", "name"):
        ds.attrib.pop(attr, None)
    for child in list(ds):
        if isinstance(child.tag, str) and etree.QName(child).localname == "document-format-change-manifest":
            ds.remove(child)
    new = etree.Element("datasource", nsmap=ds.nsmap)
    new.set("caption", caption)
    new.set("inline", ds.get("inline", "true"))
    new.set("name", ds_name)
    new.set("version", ds.get("version", "18.1"))
    if ds.get("source-platform"):
        new.set("source-platform", ds.get("source-platform"))
    new.text, new.tail = ds.text, None
    for child in list(ds):
        new.append(child)
    flatten_feature_flags(new)
    text = etree.tostring(new, encoding="unicode")
    text = text.replace(' xmlns:user="http://www.tableausoftware.com/xml/user"', "", 1)
    lines = [l for l in text.splitlines() if l.strip() != ""]
    return "\n".join("    " + l for l in lines), caption


# ---------- sheet naming ----------

def unique_sheet_name(base, used):
    base = _BAD_SHEET_CHARS.sub(" ", base)
    base = re.sub(r"\s+", " ", base).strip()
    if len(base) > 60:
        base = base[:59].rstrip() + "…"
    name, n = base, 2
    while name.lower() in used:
        name, n = f"{base} ({n})", n + 1
    used.add(name.lower())
    return name


# ---------- the plan -> workbook ----------

def build_workbook(model, plan):
    """plan: dict from selection.resolve_plan. Returns (xml_text, sheets, skipped)."""
    ds_name = federated_name(model.fingerprint + "|" + (model.name or ""))
    formats = {}
    for entry in plan["kpis"]:
        k = entry["kpi"]
        fmt = number_format(k)
        f = model.find_field(k["field"])
        if fmt and f is not None:
            formats[f.name] = fmt
            f.default_format = fmt  # worksheet dependencies repeat the column's format
    # dashboard filters show the field's name, so give filter fields the BRD's label (in this workbook only)
    captions = {}
    for flt in (plan.get("filters") or []) if plan.get("dashboard") else []:
        f = model.find_field(flt["field"])
        if f is not None and flt.get("name"):
            captions[f.name] = flt["name"]
            f.caption = flt["name"]
    snap = plan.get("snapshot_date")
    extra = []
    if snap and model.find_field(snap["field"]) is not None:
        el = latest_snapshot_column(model.find_field(snap["field"]))
        extra.append(el)
        if model.find_field(LATEST_SNAPSHOT) is None:
            from tds_reader import Field
            lf = Field(copy.deepcopy(el))
            model.fields.append(lf)
            model.by_name[lf.name] = lf
    ds_xml, ds_caption = workbook_datasource(model, ds_name, formats, captions, extra)
    used_names, sheets, skipped, sheet_xml = set(), [], [], []

    def fld(ref):
        f = model.find_field(ref)
        if f is None:
            raise BuildError(f"field {ref} is not in the data source")
        return f

    def kpi_instance(deps, k):
        f = fld(k["field"])
        a = k["agg"]
        return deps.instance(f, a["derivation"], a["prefix"], "quantitative")

    filt = plan.get("filters") if plan.get("dashboard") else []
    filter_zone = {}  # filter-group -> [(sheet that carries it, field reference, zone mode)]

    def filter_instance(deps, flt):
        f = fld(flt["field"])
        if flt["kind"] == "date":
            # the date as a list of values: exact dates for a snapshot (pick one), months for anything else
            return deps.instance(f, "None", "none", "nominal") if flt.get("snapshot") else deps.instance(f, "MY", "my", "ordinal")
        return deps.instance(f, "None", "none", "nominal")

    def dash_filters(deps, kind, sheet, taken=()):
        """The dashboard's filters for one sheet. Categorical filters: the same filter with the same filter-group on
        every sheet. Date filters: one data-source-wide filter (<shared-views>, written once for the workbook), so
        each sheet only lists the field; for a snapshot date it is a context filter, so 'latest snapshot' on cards
        and bars means latest within the selection. Both patterns were checked in Tableau 2026.3."""
        xs, refs = [], []
        for g, flt in enumerate(filt, start=1):
            inst = filter_instance(deps, flt)
            ref = _ref(ds_name, inst)
            if ref in taken:
                continue  # the sheet already filters this field (Top N); one filter per field
            if flt["kind"] != "date":
                xs.append(_dash_filter(ds_name, inst, g))
            refs.append(ref)
            mode = "checkdropdown"
            filter_zone.setdefault(g, []).append((sheet, ref, mode))
        return "\n".join(xs), refs

    def latest_snapshot(deps):
        """Filter to the latest snapshot (the 'Latest snapshot' calculated field is TRUE), so stock KPIs are not
        added up across snapshots."""
        if not snap:
            return "", []
        inst = deps.instance(fld(LATEST_SNAPSHOT), "None", "none", "nominal")
        return _true_filter(ds_name, inst), [_ref(ds_name, inst)]

    def top_n_expression(k):
        """What 'Top N by' ranks on. Base / per-row measures are ranked by SUM/AVG of the field (the form Tableau
        writes itself); an already-aggregated KPI is ranked by its own formula."""
        if k["agg"]["prefix"] == "usr":
            return fld(k["field"]).formula
        fn = "SUM" if k["agg"]["prefix"] == "sum" else "AVG"
        return f"{fn}({k['field']})"

    for entry in plan["kpis"]:
        k = entry["kpi"]
        kid, kname = k["id"], k["name"]
        base_key = f"{kid}"

        if entry["card"]:
            deps = Deps(model)
            inst = kpi_instance(deps, k)
            snap_filter, snap_slices = latest_snapshot(deps)
            name = unique_sheet_name(f"{kid} {kname}", used_names)
            dash_xml_f, dash_slices = dash_filters(deps, "card", name, snap_slices)
            snap_filter = "\n".join(x for x in (snap_filter, dash_xml_f) if x)
            snap_slices = snap_slices + dash_slices
            sheet_xml.append(worksheet_xml(
                name=name, title=kname + (" (latest snapshot)" if snap else ""), title_size=12, ds=ds_name,
                ds_caption=ds_caption, deps=deps, filter_xml=snap_filter, slices=snap_slices,
                rows="", cols="", mark="Text", encodings=[f'<text column={qa(_ref(ds_name, inst))} />'],
                table_style=card_style(_ref(ds_name, inst), formats.get(fld(k["field"]).name) or k.get("format") or (
                    "n#,##0" if k.get("shape") == "additive" else None)),
                customized_label=card_label(_ref(ds_name, inst)), pane_style=_CARD_LABELS,
                sheet_key=f"{base_key}|card"))
            sheets.append({"name": name, "kpi": kid, "analysis": "KPI card", "chart": "KPI card",
                           "fields": [k["field"]]})

        if entry["comparison"]:
            for dim_entry in plan["dimensions"]:
                d = dim_entry["dim"]
                chart = entry.get("comparison_chart") or k["comparison"]["best"]
                deps = Deps(model)
                kinst = kpi_instance(deps, k)
                dinst = deps.instance(fld(d["field"]), "None", "none", "nominal")
                top_n = dim_entry.get("top_n")
                filter_xml, slices, note = "", [], None
                if top_n:
                    expr = top_n_expression(k)
                    if expr is None:
                        note = "Top N skipped (aggregate KPI): all members are shown, sorted high to low"
                        skipped.append({"sheet": f"{kid} by {d['name']}", "reason": note})
                    else:
                        filter_xml = _top_n_filter(ds_name, dinst, int(top_n), expr)
                        slices = [_ref(ds_name, dinst)]
                snap_filter, snap_slices = latest_snapshot(deps)
                if snap_filter:
                    filter_xml = "\n".join(x for x in (filter_xml, snap_filter) if x)
                    slices = slices + snap_slices
                sort_xml = (f'          <computed-sort column={qa(_ref(ds_name, dinst))} direction="DESC" '
                            f'using={qa(_ref(ds_name, kinst))} />')
                horizontal = (chart == "bar")
                rows, cols = (_ref(ds_name, dinst), _ref(ds_name, kinst)) if horizontal else (_ref(ds_name, kinst), _ref(ds_name, dinst))
                name = unique_sheet_name(f"{kid} {kname} by {d['name']}", used_names)
                dxf, dsl = dash_filters(deps, "comparison", name, slices)
                top_applied = bool(slices) and slices[0] == _ref(ds_name, dinst)
                if dxf:
                    filter_xml = "\n".join(x for x in (filter_xml, dxf) if x)
                    slices = slices + dsl
                title = (f"{kname} by {d['name']}" + (f" (Top {top_n})" if top_applied else "")
                         + (" (latest snapshot)" if snap else ""))
                sheet_xml.append(worksheet_xml(
                    name=name, title=title, title_size=14, ds=ds_name, ds_caption=ds_caption, deps=deps,
                    rows=rows, cols=cols, mark=CHART_TYPES[chart]["mark"], filter_xml=filter_xml, sort_xml=sort_xml,
                    slices=slices, pane_style=_LABELS_ON, sheet_key=f"{base_key}|cmp|{d['field']}"))
                sheets.append({"name": name, "kpi": kid, "analysis": f"Comparison by {d['name']}",
                               "chart": CHART_TYPES[chart]["label"]
                               + (f", Top {top_n}" if top_applied else "")
                               + (", latest snapshot" if snap else ""),
                               "fields": [k["field"], d["field"]]})

        if entry["trend"]:
            for t in plan["trends"]:
                date = t["date"]
                grain = t["grain"]
                chart = entry.get("trend_chart") or k["trend_by_grain"][grain]["best"]
                deriv, prefix, glabel = GRAINS[grain]
                deps = Deps(model)
                kinst = kpi_instance(deps, k)
                tinst = deps.instance(fld(date["field"]), deriv, prefix, "quantitative")
                name = unique_sheet_name(f"{kid} {kname} trend - {date['name']} ({glabel})", used_names)
                labels = _LABELS_ON if (chart == "column" and grain in ("year", "quarter")) else ""
                dxf, dsl = dash_filters(deps, "trend", name)
                sheet_xml.append(worksheet_xml(
                    name=name, title=f"{kname} by {date['name']} ({glabel})", title_size=14, ds=ds_name,
                    ds_caption=ds_caption, deps=deps, rows=_ref(ds_name, kinst), cols=_ref(ds_name, tinst),
                    filter_xml=dxf, slices=dsl,
                    mark=CHART_TYPES[chart]["mark"], pane_style=labels, sheet_key=f"{base_key}|trend|{date['field']}|{grain}"))
                sheets.append({"name": name, "kpi": kid, "analysis": f"Trend by {date['name']} ({glabel})",
                               "chart": CHART_TYPES[chart]["label"], "fields": [k["field"], date["field"]]})

    if not sheets:
        raise BuildError("nothing to build: the selection produced no worksheets")

    shared = ""
    date_filters = [f for f in filt if f["kind"] == "date"]
    if date_filters:
        sdeps = Deps(model)
        fx = []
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

    # Only the plain-named features this file actually uses, exactly as Tableau lists them in its own 18.1
    # workbooks: simple-id elements on worksheets/windows, and computed-sort sorts.
    manifest = ("  <document-format-change-manifest>\n"
                "    <SheetIdentifierTracking />\n"
                "    <SortTagCleanup />\n"
                "    <WindowsPersistSimpleIdentifiers />\n"
                "  </document-format-change-manifest>\n")
    head = ('<workbook source-build="0.0.0 (0000.0.0.0)" source-platform="win" version="18.1" '
            'xmlns:user="http://www.tableausoftware.com/xml/user">\n')

    dash = plan.get("dashboard")
    dash_xml = ""
    if dash:
        rows = plan_dashboard(sheets)
        dname = unique_sheet_name(dash.get("name") or "Dashboard", used_names)
        on_dash = [n for _, names in rows for n in names]
        zones, ddeps = [], Deps(model)
        for g in sorted(filter_zone):
            carriers = filter_zone[g]
            sheet, ref, mode = next((c for c in carriers if c[0] in on_dash), carriers[0])
            zones.append((sheet, ref, mode))
            filter_instance(ddeps, filt[g - 1])
        dash_xml = ('  <dashboards>\n' + dashboard_xml(dname, dash.get("title") or dname, dash.get("subtitle") or "",
                                                     rows, ds_name, ds_caption, zones,
                                                     ddeps.xml(ds_name, 0) if zones else "")
                    + '\n  </dashboards>\n')
        windows = "\n".join([dashboard_window_xml(dname, ds_name, on_dash)]
                            + [window_xml(s["name"], ds_name, False) for s in sheets])
        sheets.append({"name": dname, "kpi": "", "analysis": "Dashboard",
                       "chart": f"{len(on_dash)} sheets", "fields": []})
    else:
        windows = "\n".join(window_xml(s["name"], ds_name, i == 0) for i, s in enumerate(sheets))
    xml = (
        "<?xml version='1.0' encoding='utf-8' ?>\n\n"
        + head + manifest +
        '  <preferences>\n'
        '    <preference name="ui.encoding.shelf.height" value="24" />\n'
        '    <preference name="ui.shelf.height" value="26" />\n'
        '  </preferences>\n'
        '  <datasources>\n' + ds_xml + '\n  </datasources>\n'
        + shared +
        '  <worksheets>\n' + "\n".join(sheet_xml) + '\n  </worksheets>\n'
        + dash_xml +
        '  <windows source-height="30">\n' + windows + '\n  </windows>\n'
        '</workbook>\n'
    )
    return xml, sheets, skipped
