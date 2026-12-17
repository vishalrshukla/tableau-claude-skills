"""Read a Tableau data source (.tds, or .tdsx package) into a plain model.

The model carries what the other scripts need: the fields (name, caption, type, role,
calculated-field formula), a connection summary for display, and any packaged files
(an extract or CSVs) that must travel with a workbook built on the data source.

Nothing here modifies the input files.
"""
import os
import re
import sys
import zipfile

sys.dont_write_bytecode = True

from lxml import etree

from common import fingerprint, strip_brackets

INTERNAL_PREFIXES = ("[__", "[:")


class DataSourceError(Exception):
    pass


class Field:
    def __init__(self, el):
        a = el.get
        self.name = a("name")
        self.caption = a("caption")
        self.datatype = a("datatype") or "string"
        self.role = a("role") or "dimension"
        self.type = a("type") or "nominal"
        self.hidden = (a("hidden") == "true")
        self.default_format = a("default-format")
        self.is_param = a("param-domain-type") is not None
        calc = el.find("calculation")
        self.formula = calc.get("formula") if calc is not None and calc.get("class", "tableau") == "tableau" else None
        self.attrs = dict(el.attrib)
        self.table = None  # source table, when the data source has a <cols> map
        self.physical = None

    @property
    def is_calc(self):
        return self.formula is not None

    @property
    def display(self):
        return self.caption or strip_brackets(self.name)

    @property
    def is_internal(self):
        return self.name.startswith(INTERNAL_PREFIXES)

    def __repr__(self):
        return f"Field({self.name}, {self.datatype}/{self.role}{', calc' if self.is_calc else ''})"


class Extra:
    """A file that must be copied into the workbook package."""

    def __init__(self, arcname, source_path=None, zip_path=None, member=None):
        self.arcname, self.source_path, self.zip_path, self.member = arcname, source_path, zip_path, member

    def write_to(self, zout):
        if self.source_path:
            zout.write(self.source_path, self.arcname)
        else:
            with zipfile.ZipFile(self.zip_path) as zin, zin.open(self.member) as fin:
                with zout.open(self.arcname, "w") as fout:
                    while True:
                        chunk = fin.read(1 << 20)
                        if not chunk:
                            break
                        fout.write(chunk)


class DataSourceModel:
    def __init__(self):
        self.path = None
        self.kind = None  # 'tds' | 'tdsx'
        self.stem = None
        self.raw_text = ""
        self.root = None
        self.fingerprint = None
        self.name = None
        self.fields = []
        self.by_name = {}
        self.by_caption = {}
        self.duplicates = []
        self.connections = []
        self.tables = []
        self.join_keys = set()
        self.is_extract = False
        self.metadata_field_count = 0  # fields read from <metadata-records> rather than <column> (Tableau-saved .tds)
        self.extras = []
        self.warnings = []

    def find_field(self, ref):
        """Resolve '[name]', 'name' or a caption to a Field (or None)."""
        if ref is None:
            return None
        key = ref if ref.startswith("[") else f"[{ref}]"
        f = self.by_name.get(key)
        if f is not None:
            return f
        f = self.by_caption.get(strip_brackets(ref).lower())
        return f

    def formula_of(self, ref):
        f = self.find_field(ref)
        return f.formula if f is not None and f.is_calc else None


def _read_tds_from_zip(path):
    with zipfile.ZipFile(path) as z:
        names = [n for n in z.namelist() if not n.endswith("/")]
        tds_names = [n for n in names if n.lower().endswith(".tds")]
        if not tds_names:
            raise DataSourceError(f"{os.path.basename(path)} is a zip but contains no .tds file")
        tds_names.sort(key=lambda n: (n.count("/"), n))
        member = tds_names[0]
        text = z.read(member).decode("utf-8-sig")
        extras = [Extra(n, zip_path=path, member=n) for n in names if n != member]
    return member, text, extras


def _summarize_connections(root):
    conns = []
    for c in root.iter("connection"):
        cls = c.get("class")
        if cls in (None, "federated"):
            continue
        conns.append({k: c.get(k) for k in ("class", "server", "port", "dbname", "filename", "directory") if c.get(k)})
    seen, out = set(), []
    for c in conns:
        key = tuple(sorted(c.items()))
        if key not in seen:
            seen.add(key)
            out.append(c)
    return out


def _collect_tables_and_keys(root):
    tables = []
    for rel in root.iter("relation"):
        if rel.get("type") in ("table", "text") and rel.get("name") and rel.get("name") not in tables:
            tables.append(rel.get("name"))
    keys = set()
    for expr in root.iter("expression"):
        op = expr.get("op") or ""
        m = re.fullmatch(r"\[([^\]]+)\]\.\[([^\]]+)\]", op)
        if m:
            keys.add((m.group(1), m.group(2)))
    return tables, keys


def _localize_loose_references(model, base_dir):
    """A loose .tds may point at an extract / CSV folder next to it. Bundle those files into the
    workbook package and repoint the connection, the same way a .tdsx packages them."""
    used_arc = set()
    for conn in model.root.iter("connection"):
        cls = conn.get("class")
        if cls == "hyper":
            for attr in ("dbname", "filename"):
                v = conn.get(attr)
                if not v:
                    continue
                src = v if os.path.isabs(v) else os.path.join(base_dir, v)
                if os.path.isfile(src):
                    arc = "Data/Datasources/" + os.path.basename(src)
                    conn.set(attr, arc)
                    if arc not in used_arc:
                        used_arc.add(arc)
                        model.extras.append(Extra(arc, source_path=src))
                else:
                    model.warnings.append(f"extract file '{v}' was not found next to the .tds; the workbook still points at it")
        elif cls == "textscan":
            d = conn.get("directory")
            if not d:
                continue
            src_dir = d if os.path.isabs(d) else os.path.join(base_dir, d)
            if os.path.isdir(src_dir):
                rel_dir = "Data/Datasources/" + os.path.basename(os.path.normpath(src_dir))
                conn.set("directory", rel_dir)
                wanted = {r.get("name") for r in model.root.iter("relation") if r.get("type") == "table" and r.get("name")}
                for fn in sorted(wanted):
                    fp = os.path.join(src_dir, fn)
                    arc = f"{rel_dir}/{fn}"
                    if os.path.isfile(fp) and arc not in used_arc:
                        used_arc.add(arc)
                        model.extras.append(Extra(arc, source_path=fp))
            else:
                model.warnings.append(f"CSV folder '{d}' was not found; the workbook still points at it")
        elif conn.get("filename"):
            # some other file-based source (an Excel workbook, ...): only extracts and CSV folders are packaged
            model.warnings.append(
                f"the data file '{conn.get('filename')}' is referenced by path and is not packaged into the workbook; "
                "keep it where Tableau can find it, or use a .tdsx that contains it")


_META_TYPES = ("string", "integer", "real", "date", "datetime", "boolean")


def _add_metadata_fields(model, cols_map):
    """Data sources saved by Tableau Desktop write a <column> only for fields the author customised (renamed, hidden,
    re-typed, calculated); every other field is described in <metadata-records>. Add those fields, never replacing a
    <column>, so a data source without a metadata block (everything the data-source skills write) is read exactly as
    before. Role and type follow Tableau's own defaults: a field whose default aggregation is Sum/Avg is a measure,
    dates are ordinal dimensions, everything else is a nominal dimension.
    """
    added = 0
    for rec in model.root.iter("metadata-record"):
        if rec.get("class") != "column":
            continue
        name = rec.findtext("local-name")
        ltype = (rec.findtext("local-type") or "").strip().lower()
        if not name or not name.startswith("[") or ltype not in _META_TYPES or name in model.by_name:
            continue
        agg = (rec.findtext("aggregation") or "").strip().lower()
        measure = agg in ("sum", "avg", "average") if agg else ltype in ("integer", "real")
        if ltype not in ("integer", "real"):
            measure = False
        role = "measure" if measure else "dimension"
        type_ = "quantitative" if measure else ("ordinal" if ltype in ("date", "datetime") else "nominal")
        el = etree.Element("column", name=name, datatype=ltype, role=role)
        el.set("type", type_)
        f = Field(el)
        if f.is_internal:
            continue
        if name in cols_map:
            f.table, f.physical = cols_map[name]
        else:
            parent = (rec.findtext("parent-name") or "").strip()
            f.table = parent[1:-1] if parent.startswith("[") and parent.endswith("]") else (parent or None)
            f.physical = rec.findtext("remote-name")
        model.fields.append(f)
        model.by_name[name] = f
        model.by_caption.setdefault(f.display.lower(), f)
        added += 1
    model.metadata_field_count = added
    return added


def load_datasource(path):
    path = os.path.abspath(path)
    if not os.path.isfile(path):
        raise DataSourceError(f"data source not found: {path}")
    ext = os.path.splitext(path)[1].lower()
    m = DataSourceModel()
    m.path, m.stem = path, os.path.splitext(os.path.basename(path))[0]

    if ext == ".tdsx":
        m.kind = "tdsx"
        _member, text, m.extras = _read_tds_from_zip(path)
    elif ext == ".tds":
        m.kind = "tds"
        with open(path, "rb") as fh:
            text = fh.read().decode("utf-8-sig")
    else:
        raise DataSourceError(f"expected a .tds or .tdsx file, got '{ext or path}'")

    m.raw_text = text
    m.fingerprint = fingerprint(text)
    try:
        m.root = etree.fromstring(text.encode("utf-8"))
    except etree.XMLSyntaxError as e:
        raise DataSourceError(f"the .tds is not well-formed XML: {e}")
    if etree.QName(m.root).localname != "datasource":
        raise DataSourceError("the file's root element is not <datasource>; is this a workbook (.twb) instead?")

    m.name = m.root.get("caption") or m.root.get("formatted-name") or m.stem
    m.connections = _summarize_connections(m.root)
    m.tables, m.join_keys = _collect_tables_and_keys(m.root)
    m.is_extract = m.root.find("extract") is not None or any(c.get("class") == "hyper" for c in m.connections)

    cols_map = {}
    for mp in m.root.iter("map"):
        k, v = mp.get("key"), mp.get("value")
        mm = re.fullmatch(r"\[([^\]]+)\]\.\[([^\]]+)\]", v or "")
        if k and mm:
            cols_map[k] = (mm.group(1), mm.group(2))

    for el in m.root.findall("column"):
        f = Field(el)
        if not f.name or f.is_internal:
            continue
        if f.name in m.by_name:
            m.duplicates.append(f.name)
            continue
        if f.name in cols_map:
            f.table, f.physical = cols_map[f.name]
        m.fields.append(f)
        m.by_name[f.name] = f
        m.by_caption.setdefault(f.display.lower(), f)

    _add_metadata_fields(m, cols_map)

    if not m.fields:
        raise DataSourceError(
            "this data source lists no fields (<column> elements), so the KPIs and dimensions cannot be "
            "identified. It looks like a bare connection or a relationships-model .tds that leaves the schema "
            "to Tableau. Rebuild it with the data-source skill (which writes every field), or point at a "
            ".tdsx that includes them."
        )
    if m.duplicates:
        m.warnings.append(
            "these field names appear more than once in the data source (one per joined table) and only the "
            "first is used: " + ", ".join(sorted(set(m.duplicates)))
        )
    if m.kind == "tds":
        _localize_loose_references(m, os.path.dirname(path))
    if any(etree.QName(e).localname.startswith("_.fcp.") for e in m.root.iter() if isinstance(e.tag, str)):
        m.warnings.append(
            "this data source was saved by Tableau Desktop (it carries _.fcp.* feature-flag elements): fields it keeps "
            "only in its metadata block are read, and the legacy variant of each flag pair is used when it is embedded"
        )
    return m
