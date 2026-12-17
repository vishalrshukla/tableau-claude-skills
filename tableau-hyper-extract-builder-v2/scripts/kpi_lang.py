"""
Tokenizer, parser, transforms, type inference and Tableau printer for KPI
formulas. Accepts the SQL-flavoured formulas typical of KPI dictionaries
(SUM(a*b) WHERE ... GROUP BY ...) and Tableau syntax (IF/THEN/END, {FIXED ...})
in the same grammar, so both a dictionary formula and a hand-written Tableau
formula go through one validation path.

Nodes are plain tuples; the first element is the kind:
  ('num', s) ('str', s) ('kw', s) ('star',) ('field', name)
  ('ref', kind, printed, dtype, extra, orig)   kind: col | kpi | const
  ('unres', name)
  ('call', NAME, [args], distinct) ('bin', op, l, r) ('un', op, e) ('paren', e)
  ('isnull', e, neg) ('in', e, [items], neg) ('between', e, lo, hi, neg)
  ('if', [(cond, then)], else) ('case', subject, [(when, then)], else)
  ('lod', KIND, [dims], e)
"""
import re


class ParseError(Exception):
    pass


class TranslateError(Exception):
    pass


# ---------- function tables ----------

AGG_FUNCS = {"SUM", "AVG", "MIN", "MAX", "COUNT", "COUNTD", "MEDIAN", "STDEV", "STDEVP", "VAR", "VARP",
             "ATTR", "PERCENTILE", "CORR", "COVAR", "COVARP", "COLLECT"}
TABLE_CALC_FUNCS = {"WINDOW_SUM", "WINDOW_AVG", "WINDOW_MIN", "WINDOW_MAX", "WINDOW_MEDIAN", "WINDOW_COUNT",
                    "WINDOW_STDEV", "WINDOW_VAR", "WINDOW_PERCENTILE", "RUNNING_SUM", "RUNNING_AVG",
                    "RUNNING_MIN", "RUNNING_MAX", "RUNNING_COUNT", "LOOKUP", "PREVIOUS_VALUE", "RANK",
                    "RANK_DENSE", "RANK_MODIFIED", "RANK_UNIQUE", "RANK_PERCENTILE", "INDEX", "FIRST",
                    "LAST", "SIZE", "TOTAL"}
ROW_FUNCS = {"ABS", "ACOS", "ASIN", "ATAN", "ATAN2", "CEILING", "COS", "DEGREES", "DIV", "EXP", "FLOOR", "LN",
             "LOG", "PI", "POWER", "RADIANS", "ROUND", "SIGN", "SIN", "SQRT", "SQUARE", "TAN", "ZN", "IFNULL",
             "ISNULL", "IIF", "ASCII", "CHAR", "CONTAINS", "ENDSWITH", "FIND", "LEFT", "LEN", "LOWER", "LTRIM",
             "MID", "REPLACE", "RIGHT", "RTRIM", "STARTSWITH", "TRIM", "UPPER", "DATE", "DATEADD", "DATEDIFF",
             "DATENAME", "DATEPARSE", "DATEPART", "DATETIME", "DATETRUNC", "DAY", "ISDATE", "MAKEDATE",
             "MAKEDATETIME", "MONTH", "NOW", "QUARTER", "TODAY", "WEEK", "YEAR", "INT", "FLOAT", "STR"}
ALL_FUNCS = AGG_FUNCS | TABLE_CALC_FUNCS | ROW_FUNCS

SQL_TO_TAB = {"AVERAGE": "AVG", "STDDEV": "STDEV", "STDDEV_SAMP": "STDEV", "STDDEV_POP": "STDEVP",
              "VARIANCE": "VAR", "VAR_SAMP": "VAR", "VAR_POP": "VARP", "CEIL": "CEILING", "NVL": "IFNULL",
              "LENGTH": "LEN", "SUBSTRING": "MID", "SUBSTR": "MID"}

INT_FUNCS = {"COUNT", "COUNTD", "DATEDIFF", "LEN", "YEAR", "MONTH", "DAY", "QUARTER", "WEEK", "INDEX", "SIZE",
             "RANK", "RANK_DENSE", "RANK_MODIFIED", "RANK_UNIQUE", "DATEPART", "FIND", "INT", "WINDOW_COUNT",
             "RUNNING_COUNT"}
REAL_FUNCS = {"AVG", "STDEV", "STDEVP", "VAR", "VARP", "MEDIAN", "PERCENTILE", "SQRT", "POWER", "LN", "LOG",
              "EXP", "FLOAT", "RANK_PERCENTILE", "WINDOW_AVG", "WINDOW_STDEV", "WINDOW_VAR", "RUNNING_AVG",
              "WINDOW_MEDIAN", "WINDOW_PERCENTILE", "CORR", "COVAR", "COVARP"}
BOOL_FUNCS = {"ISNULL", "CONTAINS", "STARTSWITH", "ENDSWITH", "ISDATE"}
STR_FUNCS = {"STR", "LEFT", "RIGHT", "MID", "UPPER", "LOWER", "TRIM", "LTRIM", "RTRIM", "REPLACE", "CHAR", "DATENAME"}
DATE_FUNCS = {"DATEADD", "DATETRUNC", "TODAY", "DATE", "MAKEDATE"}
DATETIME_FUNCS = {"NOW", "DATETIME", "MAKEDATETIME"}
DATE_TYPES = ("date", "datetime")


def is_agg_call(n):
    if n[0] != "call":
        return False
    if n[1] in ("MIN", "MAX") and len(n[2]) > 1:
        return False
    return n[1] in AGG_FUNCS or n[1] in TABLE_CALC_FUNCS


# ---------- tokenizer ----------

_TOKEN_RE = re.compile(r"""
    (?P<ws>\s+)
  | (?P<STR>'(?:[^']|'')*'|"[^"]*")
  | (?P<NUM>\d+(?:\.\d+)?)
  | (?P<FIELD>\[[^\]]+\])
  | (?P<IDENT>[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)
  | (?P<OP><=|>=|<>|!=|==|=|<|>|\+|-|\*|/|%|\^)
  | (?P<PUNCT>[(),{}:])
  | (?P<OTHER>.)
""", re.X | re.S)


def tokenize(text):
    toks = []
    for m in _TOKEN_RE.finditer(text):
        kind = m.lastgroup
        if kind == "ws":
            continue
        if kind == "OTHER":
            raise ParseError(f"unsupported character '{m.group()}'")
        toks.append((kind, m.group()))
    return toks


def split_clauses(tokens):
    """Split top-level WHERE / GROUP BY / HAVING / ORDER BY off the body."""
    depth, marks = 0, []
    for i, (k, t) in enumerate(tokens):
        if k == "PUNCT" and t in "({":
            depth += 1
        elif k == "PUNCT" and t in ")}":
            depth -= 1
        elif depth == 0 and k == "IDENT":
            up = t.upper()
            if up == "WHERE":
                marks.append((i, "WHERE", 1))
            elif up == "HAVING":
                marks.append((i, "HAVING", 1))
            elif up in ("GROUP", "ORDER") and i + 1 < len(tokens) and tokens[i + 1][1].upper() == "BY":
                marks.append((i, up + " BY", 2))
    if not marks:
        return tokens, {}
    body = tokens[:marks[0][0]]
    clauses = {}
    for j, (i, name, width) in enumerate(marks):
        end = marks[j + 1][0] if j + 1 < len(marks) else len(tokens)
        if name in clauses:
            raise ParseError(f"more than one {name} clause")
        clauses[name] = tokens[i + width:end]
    return body, clauses


# ---------- parser ----------

class Parser:
    def __init__(self, toks):
        self.toks, self.i = toks, 0

    def peek(self, k=0):
        j = self.i + k
        return self.toks[j] if j < len(self.toks) else (None, None)

    def is_kw(self, w, k=0):
        t = self.peek(k)
        return t[0] == "IDENT" and t[1].upper() == w

    def is_p(self, ch, k=0):
        t = self.peek(k)
        return t[0] == "PUNCT" and t[1] == ch

    def is_op(self, ops, k=0):
        t = self.peek(k)
        return t[0] == "OP" and t[1] in ops

    def expect_kw(self, w):
        if not self.is_kw(w):
            raise ParseError(f"expected {w} but found '{self.peek()[1]}'")
        self.i += 1

    def expect_p(self, ch):
        if not self.is_p(ch):
            raise ParseError(f"expected '{ch}' but found '{self.peek()[1]}'")
        self.i += 1

    def parse_all(self):
        if not self.toks:
            raise ParseError("empty formula")
        e = self.expr()
        if self.i < len(self.toks):
            raise ParseError(f"unexpected '{self.peek()[1]}'")
        return e

    def expr(self):
        left = self.and_()
        while self.is_kw("OR"):
            self.i += 1
            left = ("bin", "OR", left, self.and_())
        return left

    def and_(self):
        left = self.not_()
        while self.is_kw("AND"):
            self.i += 1
            left = ("bin", "AND", left, self.not_())
        return left

    def not_(self):
        if self.is_kw("NOT"):
            self.i += 1
            return ("un", "NOT", self.not_())
        return self.cmp()

    def cmp(self):
        left = self.add()
        if self.is_op({"=", "==", "<>", "!=", "<", ">", "<=", ">="}):
            op = self.peek()[1]
            self.i += 1
            return ("bin", op, left, self.add())
        if self.is_kw("IS"):
            self.i += 1
            neg = False
            if self.is_kw("NOT"):
                neg = True
                self.i += 1
            self.expect_kw("NULL")
            return ("isnull", left, neg)
        neg = False
        if self.is_kw("NOT") and (self.is_kw("IN", 1) or self.is_kw("BETWEEN", 1)):
            neg = True
            self.i += 1
        if self.is_kw("IN"):
            self.i += 1
            self.expect_p("(")
            items = [self.expr()]
            while self.is_p(","):
                self.i += 1
                items.append(self.expr())
            self.expect_p(")")
            return ("in", left, items, neg)
        if self.is_kw("BETWEEN"):
            self.i += 1
            lo = self.add()
            self.expect_kw("AND")
            return ("between", left, lo, self.add(), neg)
        return left

    def add(self):
        left = self.mul()
        while self.is_op({"+", "-"}):
            op = self.peek()[1]
            self.i += 1
            left = ("bin", op, left, self.mul())
        return left

    def mul(self):
        left = self.unary()
        while self.is_op({"*", "/", "%"}):
            op = self.peek()[1]
            self.i += 1
            left = ("bin", op, left, self.unary())
        return left

    def unary(self):
        if self.is_op({"-", "+"}):
            op = self.peek()[1]
            self.i += 1
            return ("un", op, self.unary())
        base = self.primary()
        if self.is_op({"^"}):
            self.i += 1
            return ("bin", "^", base, self.unary())
        return base

    def primary(self):
        kind, text = self.peek()
        if kind is None:
            raise ParseError("formula ends unexpectedly")
        if kind == "NUM":
            self.i += 1
            return ("num", text)
        if kind == "STR":
            self.i += 1
            return ("str", text)
        if kind == "FIELD":
            self.i += 1
            return ("field", text[1:-1])
        if kind == "PUNCT" and text == "(":
            self.i += 1
            e = self.expr()
            self.expect_p(")")
            return ("paren", e)
        if kind == "PUNCT" and text == "{":
            return self.lod()
        if kind == "IDENT":
            up = text.upper()
            if up == "IF":
                return self.if_()
            if up == "CASE":
                return self.case_()
            if up in ("NULL", "TRUE", "FALSE"):
                self.i += 1
                return ("kw", up)
            if self.is_p("(", 1):
                return self.call()
            self.i += 1
            return ("field", text)
        raise ParseError(f"unexpected '{text}'")

    def call(self):
        name = self.peek()[1].split(".")[-1].upper()
        self.i += 1
        self.expect_p("(")
        distinct, args = False, []
        if self.is_kw("DISTINCT"):
            distinct = True
            self.i += 1
        if self.is_op({"*"}) and self.is_p(")", 1):
            self.i += 1
            args = [("star",)]
        elif not self.is_p(")"):
            args.append(self.expr())
            while self.is_p(","):
                self.i += 1
                args.append(self.expr())
        self.expect_p(")")
        return ("call", name, args, distinct)

    def if_(self):
        self.i += 1
        cond = self.expr()
        self.expect_kw("THEN")
        branches = [(cond, self.expr())]
        while self.is_kw("ELSEIF"):
            self.i += 1
            c = self.expr()
            self.expect_kw("THEN")
            branches.append((c, self.expr()))
        else_ = None
        if self.is_kw("ELSE"):
            self.i += 1
            else_ = self.expr()
        self.expect_kw("END")
        return ("if", branches, else_)

    def case_(self):
        self.i += 1
        subject = None if self.is_kw("WHEN") else self.expr()
        whens = []
        while self.is_kw("WHEN"):
            self.i += 1
            w = self.expr()
            self.expect_kw("THEN")
            whens.append((w, self.expr()))
        if not whens:
            raise ParseError("CASE without WHEN")
        else_ = None
        if self.is_kw("ELSE"):
            self.i += 1
            else_ = self.expr()
        self.expect_kw("END")
        return ("case", subject, whens, else_)

    def lod(self):
        self.i += 1
        kind, dims = "FIXED", []
        if self.is_kw("FIXED") or self.is_kw("INCLUDE") or self.is_kw("EXCLUDE"):
            kind = self.peek()[1].upper()
            self.i += 1
            if not self.is_p(":"):
                dims.append(self.expr())
                while self.is_p(","):
                    self.i += 1
                    dims.append(self.expr())
            self.expect_p(":")
        e = self.expr()
        self.expect_p("}")
        return ("lod", kind, dims, e)


def parse(tokens):
    return Parser(tokens).parse_all()


# ---------- tree helpers ----------

def children(n):
    k = n[0]
    if k == "call":
        return list(n[2])
    if k == "bin":
        return [n[2], n[3]]
    if k in ("un", "paren", "isnull"):
        return [n[2] if k == "un" else n[1]]
    if k == "in":
        return [n[1]] + list(n[2])
    if k == "between":
        return [n[1], n[2], n[3]]
    if k == "if":
        out = [x for c, t in n[1] for x in (c, t)]
        return out + ([n[2]] if n[2] else [])
    if k == "case":
        out = [n[1]] if n[1] else []
        out += [x for w, t in n[2] for x in (w, t)]
        return out + ([n[3]] if n[3] else [])
    if k == "lod":
        return list(n[2]) + [n[3]]
    return []


def map_children(n, f):
    k = n[0]
    if k == "call":
        return ("call", n[1], [f(a) for a in n[2]], n[3])
    if k == "bin":
        return ("bin", n[1], f(n[2]), f(n[3]))
    if k == "un":
        return ("un", n[1], f(n[2]))
    if k == "paren":
        return ("paren", f(n[1]))
    if k == "isnull":
        return ("isnull", f(n[1]), n[2])
    if k == "in":
        return ("in", f(n[1]), [f(x) for x in n[2]], n[3])
    if k == "between":
        return ("between", f(n[1]), f(n[2]), f(n[3]), n[4])
    if k == "if":
        return ("if", [(f(c), f(t)) for c, t in n[1]], f(n[2]) if n[2] else None)
    if k == "case":
        return ("case", f(n[1]) if n[1] else None, [(f(w), f(t)) for w, t in n[2]], f(n[3]) if n[3] else None)
    if k == "lod":
        return ("lod", n[1], [f(d) for d in n[2]], f(n[3]))
    return n


def walk(n):
    yield n
    for c in children(n):
        yield from walk(c)


# ---------- resolve / normalize / date math / where / group by ----------

def resolve(n, res):
    """res(name) -> ('col'|'kpi'|'const', printed, dtype, extra) | ('inline', node) | None"""
    if n[0] == "field":
        r = res(n[1])
        if r is None:
            return ("unres", n[1])
        if r[0] == "inline":
            return ("paren", r[1])
        return ("ref", r[0], r[1], r[2], r[3], n[1])
    return map_children(n, lambda c: resolve(c, res))


def normalize(n):
    n = map_children(n, normalize)
    if n[0] == "field" and n[1].upper() in ("CURRENT_DATE", "TODAY"):
        return ("call", "TODAY", [], False)
    if n[0] == "unres" and n[1].upper() in ("CURRENT_DATE", "TODAY"):
        return ("call", "TODAY", [], False)
    if n[0] != "call":
        return n
    name, args, distinct = n[1], n[2], n[3]
    name = SQL_TO_TAB.get(name, name)
    if distinct and name != "COUNT":
        raise TranslateError(f"DISTINCT is only supported inside COUNT, not {name}")
    if name == "COUNT" and distinct:
        name = "COUNTD"
    if name == "COUNT" and args and args[0][0] == "star":
        return ("call", "SUM", [("num", "1")], False)
    if name == "NULLIF":
        # Tableau has no NULLIF. x / NULLIF(y, 0) needs nothing: Tableau already returns NULL for x / 0.
        if len(args) != 2:
            raise TranslateError("NULLIF needs two arguments")
        if args[1] == ("num", "0"):
            return args[0]
        return ("if", [(("bin", "=", args[0], args[1]), ("kw", "NULL"))], args[0])
    if name == "COALESCE":
        if len(args) < 2:
            raise TranslateError("COALESCE needs at least two arguments")
        out = args[-1]
        for a in reversed(args[:-1]):
            out = ("call", "IFNULL", [a, out], False)
        return out
    return ("call", name, args, False)


def infer(n):
    k = n[0]
    if k == "num":
        return "real" if "." in n[1] else "integer"
    if k == "str":
        return "string"
    if k == "kw":
        return "boolean" if n[1] in ("TRUE", "FALSE") else "integer"
    if k == "ref":
        return n[3]
    if k == "paren":
        return infer(n[1])
    if k == "un":
        return "boolean" if n[1] == "NOT" else infer(n[2])
    if k in ("isnull", "in", "between"):
        return "boolean"
    if k == "bin":
        op = n[1]
        if op in ("=", "==", "<>", "!=", "<", ">", "<=", ">=", "AND", "OR"):
            return "boolean"
        lt, rt = infer(n[2]), infer(n[3])
        if op == "/" or op == "^":
            return "real"
        if op in ("+", "-") and lt in DATE_TYPES and rt in DATE_TYPES:
            return "integer"
        if op in ("+", "-") and lt in DATE_TYPES:
            return lt
        if lt == "string" and op == "+":
            return "string"
        return "integer" if lt == "integer" and rt == "integer" else "real"
    if k == "if":
        for _, t in n[1]:
            return infer(t)
    if k == "case":
        return infer(n[2][0][1])
    if k == "lod":
        return infer(n[3])
    if k == "call":
        name, args = n[1], n[2]
        if name in INT_FUNCS:
            return "integer"
        if name in REAL_FUNCS:
            return "real"
        if name in BOOL_FUNCS:
            return "boolean"
        if name in STR_FUNCS:
            return "string"
        if name in DATE_FUNCS:
            return "date"
        if name in DATETIME_FUNCS:
            return "datetime"
        if name == "ROUND" and len(args) > 1:
            return "real"
        if args:
            t = infer(args[0])
            return "real" if name == "SUM" and t not in ("integer",) else t
    return "real"


def date_math(n):
    """date - date -> DATEDIFF('day', ...); date +/- number -> DATEADD('day', ...)."""
    n = map_children(n, date_math)
    if n[0] == "bin" and n[1] in ("+", "-"):
        lt, rt = infer(n[2]), infer(n[3])
        if n[1] == "-" and lt in DATE_TYPES and rt in DATE_TYPES:
            return ("call", "DATEDIFF", [("str", "'day'"), n[3], n[2]], False)
        if lt in DATE_TYPES and rt in ("integer", "real"):
            amount = n[3]
            if n[1] == "-":
                amount = ("num", "-" + amount[1]) if amount[0] == "num" else ("un", "-", amount)
            return ("call", "DATEADD", [("str", "'day'"), amount, n[2]], False)
    return n


def has_agg(n):
    """True if the expression contains an aggregate outside any LOD, or references an aggregate KPI."""
    if n[0] == "lod":
        return False
    if is_agg_call(n):
        return True
    if n[0] == "ref" and n[1] == "kpi" and n[4] == "agg":
        return True
    return any(has_agg(c) for c in children(n))


def push_where(n, cond):
    if is_agg_call(n):
        return ("call", n[1], [("if", [(cond, n[2][0])], None)] + list(n[2][1:]), n[3])
    return map_children(n, lambda c: push_where(c, cond))


def apply_where(body, cond):
    if any(is_agg_call(x) for x in walk(cond)):
        raise TranslateError("the WHERE condition contains an aggregate; that needs manual review")
    if any(x[0] == "ref" and x[1] == "kpi" for x in walk(body)) and not any(is_agg_call(x) for x in walk(body)):
        raise TranslateError("WHERE cannot be pushed into references to other KPIs")
    if any(is_agg_call(x) for x in walk(body)):
        return push_where(body, cond)
    return ("if", [(cond, body)], None)


def check_mixing(n):
    """Field names used outside an aggregate in a formula that also aggregates (Tableau rejects this)."""
    if not has_agg(n):
        return []
    bad = []

    def go(x, in_agg):
        if x[0] == "ref" and x[1] == "col" and not in_agg:
            bad.append(x[5] or x[2])
        elif x[0] == "lod":
            return
        else:
            inside = in_agg or is_agg_call(x)
            for c in children(x):
                go(c, inside)

    go(n, False)
    return bad


def unknown_functions(n):
    return sorted({x[1] for x in walk(n) if x[0] == "call" and x[1] not in ALL_FUNCS})


def agg_kind(n):
    if n[0] == "lod":
        return "lod"
    if has_agg(n):
        return "agg"
    if any(x[0] == "lod" for x in walk(n)):
        return "lod"
    return "row"


# ---------- Tableau printer ----------

def tab(n):
    k = n[0]
    if k in ("num", "str"):
        return n[1]
    if k == "kw":
        return n[1]
    if k == "star":
        return "*"
    if k == "ref":
        return f"[{n[2]}]"
    if k in ("unres", "field"):
        return f"[{n[1]}]"
    if k == "paren":
        return f"({tab(n[1])})"
    if k == "un":
        return f"NOT {tab(n[2])}" if n[1] == "NOT" else f"{n[1]}{tab(n[2])}"
    if k == "bin":
        return f"{tab(n[2])} {n[1]} {tab(n[3])}"
    if k == "call":
        return f"{n[1]}({', '.join(tab(a) for a in n[2])})"
    if k == "isnull":
        return f"NOT ISNULL({tab(n[1])})" if n[2] else f"ISNULL({tab(n[1])})"
    if k == "in":
        body = f"{tab(n[1])} IN ({', '.join(tab(i) for i in n[2])})"
        return f"NOT ({body})" if n[3] else body
    if k == "between":
        body = f"({tab(n[1])} >= {tab(n[2])} AND {tab(n[1])} <= {tab(n[3])})"
        return f"NOT {body}" if n[4] else body
    if k == "if":
        parts = [f"IF {tab(n[1][0][0])} THEN {tab(n[1][0][1])}"]
        parts += [f"ELSEIF {tab(c)} THEN {tab(t)}" for c, t in n[1][1:]]
        if n[2]:
            parts.append(f"ELSE {tab(n[2])}")
        return " ".join(parts + ["END"])
    if k == "case":
        if n[1] is None:
            branches = [(w, t) for w, t in n[2]]
            parts = [f"IF {tab(branches[0][0])} THEN {tab(branches[0][1])}"]
            parts += [f"ELSEIF {tab(w)} THEN {tab(t)}" for w, t in branches[1:]]
        else:
            parts = [f"CASE {tab(n[1])}"] + [f"WHEN {tab(w)} THEN {tab(t)}" for w, t in n[2]]
        if n[3]:
            parts.append(f"ELSE {tab(n[3])}")
        return " ".join(parts + ["END"])
    if k == "lod":
        dims = ", ".join(tab(d) for d in n[2])
        return f"{{{n[1]} {dims} : {tab(n[3])}}}" if dims else f"{{{n[1]} : {tab(n[3])}}}"
    raise TranslateError(f"cannot print node {k}")


def role_and_type(dtype):
    if dtype in ("integer", "real"):
        return "measure", "quantitative"
    if dtype in DATE_TYPES:
        return "dimension", "ordinal"
    return "dimension", "nominal"
