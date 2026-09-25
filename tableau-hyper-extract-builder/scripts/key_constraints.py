#!/usr/bin/env python3
"""
Plans and generates ASSUMED PRIMARY KEY / ASSUMED FOREIGN KEY constraints for
the .hyper tables this skill writes, from the ERD's relationships.

Why: a .hyper file written with no key metadata at all gave Tableau's
classic-join .tds no way to validate a join's cardinality, which is the
likely reason it kept getting flagged as an "invalid join" (see
references/tds-xml-format.md for the full story). Hyper's SQL supports
ASSUMED PRIMARY KEY / ASSUMED FOREIGN KEY -- real constraint declarations
that aren't enforced on insert (so a bad value doesn't fail the build) but
ARE stored as metadata Tableau reads. Confirmed two ways: empirically, this
exact syntax was tested directly against the installed Hyper engine and
works; and per Tableau's own documentation, Tableau Server 2021.4+ builds a
data source's relationships directly from the foreign keys declared in a
.hyper file.

CREATE TABLE goes through raw SQL (tableauhyperapi's typed
catalog.create_table() has no way to express these constraints), so
Inserter needs a matching TableDefinition -- in particular, the primary key
column must be marked NOT_NULLABLE in both, or Hyper's insert protocol
breaks with an opaque low-level error (found empirically: a nullability
mismatch between the two produced "unexpected end-of-file" from the
Inserter, not a helpful message).
"""
from erd_utils import dimension_side

SQL_TYPE_NAMES = {
    "BIG_INT": "BIGINT",
    "DOUBLE": "DOUBLE PRECISION",
    "BOOL": "BOOLEAN",
    "DATE": "DATE",
    "TIMESTAMP": "TIMESTAMP",
    "TEXT": "TEXT",
}


def sql_type_name(hyper_type):
    # str(a SqlType instance) gives e.g. "TEXT", "BIG_INT", "DOUBLE", "BOOL", "DATE", "TIMESTAMP"
    # (verified directly against the installed tableauhyperapi -- not the same spelling as the
    # SqlType.xxx() constructor names, so this mapping is not just cosmetic)
    return SQL_TYPE_NAMES.get(str(hyper_type), "TEXT")


def plan_key_constraints(dfs, erd):
    """dfs: {table: DataFrame} already loaded. erd: parsed erd.json dict.
    Returns {table: {"primary_key": col_or_None, "foreign_keys": [(col, ref_table, ref_col), ...]}}.
    A table can get at most one ASSUMED PRIMARY KEY (its natural key, if any
    relationship establishes one) and any number of ASSUMED FOREIGN KEYs
    (one per relationship where it's the "many" side)."""
    tables = [t for t in erd["tables"] if t in dfs]
    relationships = [r for r in erd["relationships"] if r["from_table"] in dfs and r["to_table"] in dfs]
    plan = {t: {"primary_key": None, "foreign_keys": []} for t in tables}
    unique_cache = {}

    for rel in relationships:
        resolved = dimension_side(dfs, rel, unique_cache)
        if resolved is None:
            continue
        dim_table, dim_col, fact_table, fact_col = resolved
        plan[dim_table]["primary_key"] = dim_col
        plan[fact_table]["foreign_keys"].append((fact_col, dim_table, dim_col))

    return plan


def topological_order(dfs, key_plan):
    """Returns dfs' table names ordered so a referenced table always comes
    before anything with a foreign key pointing at it -- Hyper (like most
    databases) requires the referenced table to already exist when a
    foreign key constraint is declared on the table being created."""
    tables = list(dfs.keys())
    deps = {t: set() for t in tables}
    for t, plan in key_plan.items():
        if t not in deps:
            continue
        for _fk_col, ref_table, _ref_col in plan.get("foreign_keys", []):
            if ref_table in deps:
                deps[t].add(ref_table)

    ordered = []
    visited = set()
    in_progress = set()

    def visit(t):
        if t in visited or t in in_progress:
            return  # already placed, or a cycle -- either way, stop recursing
        in_progress.add(t)
        for dep in deps.get(t, ()):
            visit(dep)
        in_progress.discard(t)
        visited.add(t)
        ordered.append(t)

    for t in tables:
        visit(t)
    return ordered


def _quote(name):
    return '"' + name.replace('"', '""') + '"'


def create_table_sql(table_name, columns_meta, key_plan, schema="Extract"):
    """columns_meta: the list infer_table_definition() returns (name, hyper_type, ...).
    key_plan: this table's entry from plan_key_constraints(), or None."""
    key_plan = key_plan or {"primary_key": None, "foreign_keys": []}
    pk_col = key_plan["primary_key"]
    available = {c["name"] for c in columns_meta}

    col_defs = []
    for col in columns_meta:
        not_null = " NOT NULL" if col["name"] == pk_col else ""
        col_defs.append(f"{_quote(col['name'])} {sql_type_name(col['hyper_type'])}{not_null}")

    constraints = []
    if pk_col and pk_col in available:
        constraints.append(f"ASSUMED PRIMARY KEY ({_quote(pk_col)})")
    for fk_col, ref_table, ref_col in key_plan["foreign_keys"]:
        if fk_col in available:
            constraints.append(
                f"ASSUMED FOREIGN KEY ({_quote(fk_col)}) REFERENCES "
                f"{_quote(schema)}.{_quote(ref_table)}({_quote(ref_col)})"
            )

    body = ",\n  ".join(col_defs + constraints)
    return f'CREATE TABLE {_quote(schema)}.{_quote(table_name)} (\n  {body}\n)'
