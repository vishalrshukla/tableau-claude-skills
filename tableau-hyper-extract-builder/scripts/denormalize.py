#!/usr/bin/env python3
"""
Merges multiple loaded tables into a single flat DataFrame using the ERD's
relationships, instead of relying on Tableau's own join/relationship XML to
relate separate physical tables at open time.

Why: a classic-join .tds generated over a real 7-table schema triggered a
persistent "invalid join" alert when Tableau auto-migrated it to its
logical/relationship model. Duplicate column names, XML malformedness,
disconnected tables, and join-key type mismatches were all checked and
ruled out as the cause, but the root cause inside Tableau's own validation
couldn't be pinned down without a way to inspect it directly. Rather than
keep guessing at undocumented internal behavior, this sidesteps the whole
problem: a single denormalized table has no join/relationship metadata for
Tableau to get wrong -- it opens correctly by construction.

Starts from the table with the most rows (the fact-table heuristic) and
repeatedly merges in tables connected via a relationship, always attaching
the "one"/dimension side onto whichever accumulator already has the
"many"/fact side -- broadcasting the dimension's attributes across matching
fact rows, never the reverse (which could duplicate rows).

Which side is which is decided by checking the *actual data* -- whichever
side of a relationship has a unique key is the dimension side -- rather than
trusting the ERD's from_table/to_table naming convention. Different ERD
authors use "from/to" to mean opposite things (parent-references-child vs.
this-table's-foreign-key-references-that-table's-primary-key are both
common phrasings for the same header names, implying opposite directions),
so the data itself is the only reliable signal.
"""


from erd_utils import dimension_side


def denormalize(dfs, erd, warn):
    """dfs: {table_name: DataFrame}, already loaded (and with derived
    columns already applied). erd: parsed erd.json dict. warn: callable(str),
    called for anything that couldn't be included. Returns (base_table_name,
    merged_df, tables_included)."""
    tables = [t for t in erd["tables"] if t in dfs]
    relationships = [r for r in erd["relationships"] if r["from_table"] in dfs and r["to_table"] in dfs]

    base_table = max(tables, key=lambda t: len(dfs[t]))
    merged = dfs[base_table].copy()
    covered = {base_table}
    included = [base_table]
    remaining = list(relationships)
    unique_cache = {}

    progressed = True
    while progressed and (set(tables) - covered):
        progressed = False
        for i, rel in enumerate(remaining):
            resolved = dimension_side(dfs, rel, unique_cache)
            if resolved is None:
                warn(
                    f"denormalize: neither '{rel['from_table']}.{rel['from_column']}' nor "
                    f"'{rel['to_table']}.{rel['to_column']}' is unique -- can't tell which side is the "
                    "dimension table, so this relationship is skipped"
                )
                remaining.pop(i)
                progressed = True
                break
            dim_table, dim_col, fact_table, fact_col = resolved
            if fact_table not in covered or dim_table in covered:
                continue  # only ever merge the dimension side onto an already-covered fact side

            other = dfs[dim_table]
            if fact_col not in merged.columns:
                warn(f"denormalize: '{fact_col}' not found on the table built so far (needed to attach "
                     f"'{dim_table}') -- that relationship is skipped")
                remaining.pop(i)
                progressed = True
                break

            overlap = [c for c in other.columns if c in merged.columns and c != dim_col]
            other_renamed = other.rename(columns={c: f"{c}_{dim_table}" for c in overlap})
            merged = merged.merge(other_renamed, how="left", left_on=fact_col, right_on=dim_col)
            if dim_col != fact_col and dim_col in merged.columns:
                merged = merged.drop(columns=[dim_col])  # redundant with fact_col -- same values by construction

            covered.add(dim_table)
            included.append(dim_table)
            remaining.pop(i)
            progressed = True
            break

    for t in sorted(set(tables) - covered):
        warn(f"denormalize: table '{t}' has no direct path from an already-included table with a unique "
             "key on one side -- its columns are not in the extract")

    return base_table, merged, included
