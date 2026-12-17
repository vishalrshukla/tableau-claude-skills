"""Shared helpers for the tableau-development skill (standard library only)."""
import hashlib
import re
import sys
import uuid
from xml.sax.saxutils import escape

sys.dont_write_bytecode = True

SKILL_NS = "tableau-development"


def setup_console():
    """Windows consoles default to a legacy code page; never crash on a symbol."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


# ---------- names ----------

def strip_brackets(name):
    name = (name or "").strip()
    return name[1:-1] if name.startswith("[") and name.endswith("]") else name


def humanize(identifier):
    """available_qty -> Available Qty ; itemName -> Item Name ; leaves 'Already Nice' alone."""
    s = strip_brackets(identifier)
    if not s:
        return s
    if " " in s and not re.search(r"[_]", s):
        return s
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", s)
    s = re.sub(r"[_\-]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return " ".join(w if w.isupper() and len(w) > 1 else w[:1].upper() + w[1:] for w in s.split(" "))


def tokens(name):
    """Lower-case word tokens of a field name (splits snake_case, camelCase, spaces)."""
    s = strip_brackets(name)
    s = re.sub(r"\(.*?\)", " ", s)  # drop the "(table)" disambiguation suffix
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", s)
    return [t for t in re.split(r"[^A-Za-z0-9]+", s.lower()) if t]


def slug(text, maxlen=40):
    s = re.sub(r"[^A-Za-z0-9]+", "-", text or "").strip("-").lower()
    return (s or "x")[:maxlen].strip("-") or "x"


def fingerprint(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()[:16]


# ---------- deterministic ids (same inputs -> same workbook bytes) ----------

def det_uuid(*parts):
    u = uuid.uuid5(uuid.NAMESPACE_URL, SKILL_NS + "/" + "|".join(str(p) for p in parts))
    return "{" + str(u).upper() + "}"


def federated_name(seed):
    """Tableau writes 'federated.' + 28 base-36 characters; mimic that, deterministically."""
    n = int(hashlib.sha256(("ds|" + str(seed)).encode("utf-8")).hexdigest(), 16)
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while len(out) < 28:
        n, r = divmod(n, 36)
        out += digits[r]
    return "federated." + out


# ---------- xml ----------

_ATTR_ENT = {'"': "&quot;", "\n": "&#10;", "\r": "&#13;", "\t": "&#9;"}


def qa(value):
    """XML attribute value, double-quoted."""
    return '"' + escape(str(value), _ATTR_ENT) + '"'


def qt(value):
    """XML text node."""
    return escape(str(value))


# ---------- Tableau formulas ----------

AGG_FUNCS = {
    "SUM", "AVG", "COUNT", "COUNTD", "MIN", "MAX", "MEDIAN", "ATTR", "STDEV", "STDEVP", "VAR", "VARP",
    "PERCENTILE", "CORR", "COVAR", "COVARP", "COLLECT", "AVERAGE",
}
TABLE_CALC_FUNCS = {
    "WINDOW_SUM", "WINDOW_AVG", "WINDOW_MAX", "WINDOW_MIN", "WINDOW_COUNT", "WINDOW_MEDIAN", "WINDOW_STDEV",
    "WINDOW_STDEVP", "WINDOW_VAR", "WINDOW_VARP", "WINDOW_PERCENTILE", "WINDOW_CORR", "WINDOW_COVAR",
    "WINDOW_COVARP", "RUNNING_SUM", "RUNNING_AVG", "RUNNING_MAX", "RUNNING_MIN", "RUNNING_COUNT", "LOOKUP",
    "PREVIOUS_VALUE", "INDEX", "FIRST", "LAST", "SIZE", "RANK", "RANK_DENSE", "RANK_MODIFIED", "RANK_UNIQUE",
    "RANK_PERCENTILE", "TOTAL", "SCRIPT_REAL", "SCRIPT_INT", "SCRIPT_STR", "SCRIPT_BOOL",
}
_NUMBER = re.compile(r"^[+-]?\d+(\.\d+)?$")


def _blank_strings_and_comments(f):
    out, i, n = [], 0, len(f)
    while i < n:
        c = f[i]
        if c in "\"'":
            q, j = c, i + 1
            while j < n and f[j] != q:
                j += 1
            out.append(" ")
            i = j + 1
        elif f.startswith("//", i):
            j = f.find("\n", i)
            i = n if j < 0 else j
        elif f.startswith("/*", i):
            j = f.find("*/", i)
            i = n if j < 0 else j + 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _replace_lod_blocks(f):
    """Replace every {FIXED|INCLUDE|EXCLUDE ... : ...} block (nesting-aware) with __LOD__."""
    out, i, n = [], 0, len(f)
    while i < n:
        if f[i] == "{":
            depth, j = 1, i + 1
            while j < n and depth:
                depth += (f[j] == "{") - (f[j] == "}")
                j += 1
            out.append(" __LOD__ ")
            i = j
        else:
            out.append(f[i])
            i += 1
    return "".join(out)


def _call_has_scalar_form(text, start):
    """MIN(a, b) / MAX(a, b) with two arguments is a row-level scalar function, not an aggregate."""
    depth, i, n = 1, start, len(text)
    while i < n and depth:
        c = text[i]
        depth += (c == "(") - (c == ")")
        if c == "," and depth == 1:
            return True
        i += 1
    return False


def formula_refs(formula):
    """Field names referenced as [Name] in a formula (parameter references [Parameters].[X] are skipped)."""
    text = _blank_strings_and_comments(formula or "")
    refs = []
    for m in re.finditer(r"\[([^\]]+)\](?:\.\[([^\]]+)\])?", text):
        if m.group(2) is not None:
            if m.group(1) == "Parameters":
                continue
            refs.append(m.group(2))
        else:
            refs.append(m.group(1))
    return refs


def classify_formula(formula, lookup=None, _stack=None):
    """Return one of: literal | row | lod | aggregate | table_calc.

    Tableau decides how a calculated measure is dragged onto a shelf from its formula:
      aggregate  -> already aggregated (SUM(..)/SUM(..)); used as-is
      row / lod  -> a per-row value (a FIXED level-of-detail result counts as per-row); needs SUM/AVG on the shelf
    `lookup(name)` may return another calculated field's formula so references are resolved
    (a formula that divides two aggregate KPIs is itself an aggregate).
    """
    _stack = _stack or set()
    text = _blank_strings_and_comments(formula or "")
    text = _replace_lod_blocks(text)
    if _NUMBER.match(text.strip()):
        return "literal"

    has_lod = "__LOD__" in text
    kind = "row"
    for m in re.finditer(r"\b([A-Za-z_][A-Za-z_0-9]*)\s*\(", text):
        fn = m.group(1).upper()
        if fn in TABLE_CALC_FUNCS:
            return "table_calc"
        if fn in AGG_FUNCS:
            if fn in ("MIN", "MAX") and _call_has_scalar_form(text, m.end()):
                continue
            kind = "aggregate"
    if kind != "aggregate" and lookup:
        for ref in formula_refs(formula):
            if ref in _stack:
                continue
            other = lookup(ref)
            if other is None:
                continue
            sub = classify_formula(other, lookup, _stack | {ref})
            if sub == "table_calc":
                return "table_calc"
            if sub == "aggregate":
                kind = "aggregate"
                break
            if sub == "lod":
                has_lod = True
    if kind == "aggregate":
        return "aggregate"
    return "lod" if has_lod else "row"
