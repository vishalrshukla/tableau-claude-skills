"""
KPI formula -> portable SQL, for the semantic layer.

Reuses kpi_lang's tokenizer and parser (the same grammar translate_kpis.py
uses for Tableau), so one KPI definition gives both a Tableau calculated
field and an SQL metric. Accepts SQL-flavoured dictionary logic
(SUM(a*b) WHERE ...), plain SQL written for the semantic layer
(sql_expression), and simple Tableau syntax (IF/THEN/END, COUNTD, ZN, IIF).

Columns can be written bare (available_qty) or qualified with the table they
live in (lookup_table.column, e.g. products.unit_cost). Resolution against the datasets is the
caller's job: sql_of() takes a function that maps each field name to the
SQL text to print, or raises SqlError.

What is not translated, on purpose (the KPI is reported as needs_review and
a person writes sql_expression for it):
  - FIXED / INCLUDE / EXCLUDE level-of-detail expressions and GROUP BY
  - Tableau date functions (DATEADD, DATEDIFF, DATETRUNC, TODAY): date
    arithmetic is dialect-specific, so it is written by hand
  - table calculations
"""
import re

import kpi_lang as L


class SqlError(Exception):
    pass


SQL_FUNC = {"COUNTD": None, "IFNULL": "COALESCE", "AVG": "AVG", "SUM": "SUM", "MIN": "MIN", "MAX": "MAX",
            "COUNT": "COUNT", "ABS": "ABS", "ROUND": "ROUND", "FLOOR": "FLOOR", "CEILING": "CEILING",
            "POWER": "POWER", "SQRT": "SQRT", "LN": "LN", "EXP": "EXP", "UPPER": "UPPER", "LOWER": "LOWER",
            "TRIM": "TRIM", "LTRIM": "LTRIM", "RTRIM": "RTRIM", "NULLIF": "NULLIF", "COALESCE": "COALESCE",
            "MEDIAN": None, "STDEV": "STDDEV_SAMP", "STDEVP": "STDDEV_POP", "VAR": "VAR_SAMP", "VARP": "VAR_POP",
            "LEN": "CHAR_LENGTH", "GREATEST": "GREATEST", "LEAST": "LEAST", "AGG": "AGG"}
HAND_WRITTEN = {"DATEADD", "DATEDIFF", "DATETRUNC", "DATEPART", "DATENAME", "TODAY", "NOW", "MAKEDATE",
                "DATEPARSE", "LOOKUP", "RUNNING_SUM", "WINDOW_SUM", "RANK", "INDEX", "TOTAL"}
AGG_SQL = {"SUM", "AVG", "MIN", "MAX", "COUNT", "STDDEV_SAMP", "STDDEV_POP", "VAR_SAMP", "VAR_POP", "AGG"}


def parse_formula(text):
    """Returns (body_tree, where_tree or None). Raises kpi_lang.ParseError for free text."""
    toks = L.tokenize(text)
    body, clauses = L.split_clauses(toks)
    for bad in ("HAVING", "ORDER BY", "GROUP BY"):
        if bad in clauses:
            raise L.ParseError(f"{bad} is not supported in a metric; write sql_expression by hand")
    tree = L.parse(body)
    where = L.parse(clauses["WHERE"]) if "WHERE" in clauses else None
    return tree, where


def field_names(tree):
    """Every field / column name the tree mentions, as written (may be qualified)."""
    return sorted({n[1] for n in L.walk(tree) if n[0] == "field"})


def _push_where(n, cond):
    if L.is_agg_call(n) or (n[0] == "call" and n[1] in ("COUNTD",)):
        if n[2] and n[2][0][0] == "star":
            inner = ("num", "1")
            return ("call", "SUM" if n[1] == "COUNT" else n[1], [("if", [(cond, inner)], None)], n[3])
        return ("call", n[1], [("if", [(cond, n[2][0])], None)] + list(n[2][1:]), n[3])
    return L.map_children(n, lambda c: _push_where(c, cond))


def apply_where(tree, where):
    if where is None:
        return tree
    if any(L.is_agg_call(x) for x in L.walk(where)):
        raise SqlError("the WHERE condition contains an aggregate; write sql_expression by hand")
    if not any(L.is_agg_call(x) for x in L.walk(tree)):
        raise SqlError("WHERE needs an aggregate in the formula to filter")
    return _push_where(tree, where)


def sql_of(n, col):
    """Print a kpi_lang tree as portable SQL. col(name) -> SQL text for that field, or raises SqlError."""
    k = n[0]
    if k in ("num", "str"):
        if k == "str" and n[1].startswith('"'):
            return "'" + n[1][1:-1].replace("'", "''") + "'"
        return n[1]
    if k == "kw":
        return n[1]
    if k == "star":
        return "*"
    if k == "field":
        return col(n[1])
    if k == "paren":
        return f"({sql_of(n[1], col)})"
    if k == "un":
        return f"NOT {sql_of(n[2], col)}" if n[1] == "NOT" else f"{n[1]}{sql_of(n[2], col)}"
    if k == "bin":
        op = {"==": "=", "!=": "<>"}.get(n[1], n[1])
        if op == "^":
            return f"POWER({sql_of(n[2], col)}, {sql_of(n[3], col)})"
        return f"{sql_of(n[2], col)} {op} {sql_of(n[3], col)}"
    if k == "isnull":
        return f"{sql_of(n[1], col)} IS NOT NULL" if n[2] else f"{sql_of(n[1], col)} IS NULL"
    if k == "in":
        body = f"{sql_of(n[1], col)} {'NOT IN' if n[3] else 'IN'} ({', '.join(sql_of(i, col) for i in n[2])})"
        return body
    if k == "between":
        return f"{sql_of(n[1], col)} {'NOT BETWEEN' if n[4] else 'BETWEEN'} {sql_of(n[2], col)} AND {sql_of(n[3], col)}"
    if k == "if":
        parts = ["CASE"] + [f"WHEN {sql_of(c, col)} THEN {sql_of(t, col)}" for c, t in n[1]]
        if n[2] is not None:
            parts.append(f"ELSE {sql_of(n[2], col)}")
        return " ".join(parts + ["END"])
    if k == "case":
        head = "CASE" if n[1] is None else f"CASE {sql_of(n[1], col)}"
        parts = [head] + [f"WHEN {sql_of(w, col)} THEN {sql_of(t, col)}" for w, t in n[2]]
        if n[3] is not None:
            parts.append(f"ELSE {sql_of(n[3], col)}")
        return " ".join(parts + ["END"])
    if k == "lod":
        raise SqlError("level-of-detail expressions ({FIXED ...}) have no portable SQL form; write sql_expression")
    if k == "call":
        name, args, distinct = n[1], n[2], n[3]
        if name in HAND_WRITTEN:
            raise SqlError(f"{name} is date or table-calculation logic; write sql_expression by hand")
        a = [sql_of(x, col) for x in args]
        if name == "COUNTD" or (name == "COUNT" and distinct):
            return f"COUNT(DISTINCT {a[0]})"
        if name == "ZN":
            return f"COALESCE({a[0]}, 0)"
        if name == "IIF":
            return f"CASE WHEN {a[0]} THEN {a[1]}" + (f" ELSE {a[2]}" if len(a) > 2 else "") + " END"
        if name == "ISNULL" and len(a) == 1:
            return f"{a[0]} IS NULL"
        if name == "MEDIAN":
            return f"PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY {a[0]})"
        target = SQL_FUNC.get(name, name)
        if target is None:
            raise SqlError(f"no portable SQL for {name}")
        return f"{target}({', '.join(a)})"
    raise SqlError(f"cannot print {k}")


def has_aggregate(n):
    return any(x[0] == "call" and (L.is_agg_call(x) or x[1] in ("COUNTD", "AGG")) for x in L.walk(n))


# --- fallback for hand-written SQL that kpi_lang cannot parse (FILTER, INTERVAL, CAST ... AS, ...) ---

_SQL_TOKEN = re.compile(r"""
    (?P<STR>'(?:[^']|'')*')
  | (?P<QID>"[^"]+"(?:\."[^"]+")*)
  | (?P<ID>[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)
  | (?P<OTHER>.)
""", re.X | re.S)
SQL_WORDS = {
    "SELECT", "FROM", "WHERE", "AND", "OR", "NOT", "IN", "IS", "NULL", "CASE", "WHEN", "THEN", "ELSE", "END",
    "AS", "DISTINCT", "BETWEEN", "LIKE", "ILIKE", "FILTER", "INTERVAL", "DAY", "DAYS", "MONTH", "MONTHS",
    "YEAR", "YEARS", "WEEK", "HOUR", "MINUTE", "SECOND", "QUARTER", "TRUE", "FALSE", "CAST", "DATE",
    "TIMESTAMP", "TIME", "INTEGER", "INT", "BIGINT", "DECIMAL", "NUMERIC", "FLOAT", "REAL", "DOUBLE",
    "PRECISION", "VARCHAR", "CHAR", "TEXT", "BOOLEAN", "OVER", "PARTITION", "BY", "ORDER", "ASC", "DESC",
    "WITHIN", "GROUP", "CURRENT_DATE", "CURRENT_TIMESTAMP", "EXTRACT", "ESCAPE", "ALL", "ANY", "SOME",
    "EXISTS", "NULLS", "FIRST", "LAST", "ROWS", "RANGE", "UNBOUNDED", "PRECEDING", "FOLLOWING", "CURRENT", "ROW",
}


def scan_identifiers(sql):
    """[(start, end, text)] for identifiers that are column references (not keywords, not function names)."""
    out = []
    toks = list(_SQL_TOKEN.finditer(sql))
    for i, m in enumerate(toks):
        if m.lastgroup not in ("ID", "QID"):
            continue
        text = m.group()
        if m.lastgroup == "ID" and text.upper() in SQL_WORDS:
            continue
        j = i + 1
        while j < len(toks) and toks[j].group().isspace():
            j += 1
        if j < len(toks) and toks[j].group() == "(":
            continue  # function name
        out.append((m.start(), m.end(), text.replace('"', "")))
    return out


def rewrite_identifiers(sql, col):
    """Replace every column reference with col(name). col raises SqlError for unknown names."""
    pieces, last = [], 0
    for s, e, name in scan_identifiers(sql):
        pieces.append(sql[last:s])
        pieces.append(col(name))
        last = e
    pieces.append(sql[last:])
    return "".join(pieces)
