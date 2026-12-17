#!/usr/bin/env python3
"""
Find the table inside a CSV or Excel input, wherever it sits.

Real input workbooks rarely start with a header in cell A1 of the first
sheet: a title block, a "Summary" or "Read_Me" sheet, or a header row a few
lines down are all common. locate_table() looks at every sheet (or the one
given) and the first rows of each for a header row that names the columns a
parser needs, and returns that table as a DataFrame with the right header.

Nothing here knows about any project. Callers pass the alias groups they
need (for example the table-name aliases of tablelist.*), and the best
matching sheet wins.

Header names are compared after normalize_key(): lower case, text in
brackets dropped ("From Table (many)" -> "from_table"), and every run of
non-alphanumeric characters turned into one underscore.
"""
import os
import re

import pandas as pd

HEADER_SCAN_ROWS = 25


def normalize_key(s):
    s = re.sub(r"\(.*?\)|\[.*?\]", " ", str(s))
    s = re.sub(r"[^0-9a-zA-Z]+", "_", s.strip().lower())
    return s.strip("_")


def find_column(columns_normalized, aliases):
    """columns_normalized: {normalized header: real header}. First alias that matches wins."""
    for alias in aliases:
        key = normalize_key(alias)
        if key in columns_normalized:
            return columns_normalized[key]
    return None


def _read_raw(path, sheet):
    lower = path.lower()
    if lower.endswith((".xlsx", ".xlsm", ".xls")):
        return pd.read_excel(path, sheet_name=sheet, header=None, dtype=object)
    if lower.endswith((".csv", ".tsv", ".txt")):
        import csv
        with open(path, encoding="utf-8-sig", newline="") as f:
            text = f.read()
        if lower.endswith(".tsv"):
            sep = "\t"
        else:
            # count candidate delimiters over the first lines: a title row above the header must not decide it
            head = text.splitlines()[:30]
            sep = max([",", ";", "\t", "|"], key=lambda c: sum(line.count(c) for line in head))
        rows = list(csv.reader(text.splitlines(), delimiter=sep))
        width = max((len(r) for r in rows), default=0)
        rows = [[(v if v.strip() != "" else None) for v in r] + [None] * (width - len(r)) for r in rows]
        return pd.DataFrame(rows, dtype=object)
    raise ValueError(f"unsupported file type: {path}")


def sheet_names(path):
    if path.lower().endswith((".xlsx", ".xlsm", ".xls")):
        return list(pd.ExcelFile(path).sheet_names)
    return [None]


def _score_header(cells, alias_groups):
    norm = {normalize_key(c): c for c in cells if c is not None and str(c).strip() and str(c) != "nan"}
    found = 0
    for group in alias_groups:
        if find_column(norm, group) is not None:
            found += 1
    return found, norm


def locate_table(path, alias_groups, required=None, sheet=None, prefer_sheet_words=()):
    """
    alias_groups: {canonical: [aliases]} the caller would like to find.
    required: canonical keys that must all be present (default: all keys).
    Returns (DataFrame with proper header, sheet name or None, {canonical: real header or None}).
    Raises ValueError naming what was looked for when no sheet qualifies.
    """
    required = list(required if required is not None else alias_groups.keys())
    candidates = [sheet] if sheet is not None else sheet_names(path)
    best = None
    for sh in candidates:
        raw = _read_raw(path, sh if sh is not None else 0) if path.lower().endswith((".xlsx", ".xlsm", ".xls")) \
            else _read_raw(path, None)
        for i in range(min(HEADER_SCAN_ROWS, len(raw))):
            cells = list(raw.iloc[i].values)
            norm = {normalize_key(c): c for c in cells if c is not None and str(c).strip() and str(c) != "nan"}
            resolved = {k: find_column(norm, v) for k, v in alias_groups.items()}
            if any(resolved[k] is None for k in required):
                continue
            score = sum(1 for v in resolved.values() if v is not None)
            bonus = 1 if sh and any(w in str(sh).lower() for w in prefer_sheet_words) else 0
            key = (score + bonus, -i)
            if best is None or key > best[0]:
                best = (key, sh, i, resolved)
    if best is None:
        looked = {k: alias_groups[k] for k in required}
        raise ValueError(
            f"no sheet/header row in {os.path.basename(path)} has the columns needed: {looked}. "
            f"Sheets looked at: {candidates}. Add the real header names to the alias list, or pass --sheet."
        )
    _, sh, header_row, resolved = best
    raw = _read_raw(path, sh if sh is not None else 0) if path.lower().endswith((".xlsx", ".xlsm", ".xls")) \
        else _read_raw(path, None)
    header = [str(c) if c is not None and str(c) != "nan" else f"_col{j}" for j, c in enumerate(raw.iloc[header_row])]
    df = raw.iloc[header_row + 1:].copy()
    df.columns = header
    df = df.dropna(how="all")
    return df.reset_index(drop=True), sh, resolved


def cell(row, col):
    """Stripped string value of row[col], or None for blank / NaN / missing column."""
    if col is None:
        return None
    v = row.get(col) if hasattr(row, "get") else row[col]
    if v is None:
        return None
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    s = str(v).strip()
    if s.endswith(".0") and s[:-2].isdigit():
        s = s[:-2]
    return s or None


TRUE_WORDS = {"yes", "y", "true", "1", "x", "include", "included", "in", "in scope", "selected"}
FALSE_WORDS = {"no", "n", "false", "0", "exclude", "excluded", "out", "out of scope", "not selected"}


def truthy(value):
    """True / False for yes-no style cells, None when blank or unrecognized."""
    if value is None:
        return None
    v = str(value).strip().lower()
    if v in TRUE_WORDS or v.startswith("yes"):
        return True
    if v in FALSE_WORDS or v.startswith("no"):
        return False
    return None
