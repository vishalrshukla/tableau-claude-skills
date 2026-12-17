#!/usr/bin/env python3
"""
Shared ERD-relationship helper used by both key_constraints.py (embedding
ASSUMED PRIMARY KEY/FOREIGN KEY into the .hyper) and denormalize.py.
"""


def dimension_side(dfs, rel, unique_cache):
    """Returns (dim_table, dim_col, fact_table, fact_col) for a relationship,
    deciding direction from which side is actually a valid primary key in
    the data (non-null and unique) -- not from the ERD's from_table/to_table
    naming convention, since different ERD authors use "from/to" to mean
    opposite things (parent-references-child vs. this-table's-FK-
    references-that-table's-PK are both common phrasings for the same
    header names, implying opposite directions for the same words).
    Returns None if neither side qualifies."""
    ft, fc, tt, tc = rel["from_table"], rel["from_column"], rel["to_table"], rel["to_column"]

    def is_valid_key(table, col):
        key = (table, col)
        if key not in unique_cache:
            df = dfs.get(table)
            unique_cache[key] = bool(
                df is not None and col in df.columns
                and df[col].notna().all() and not df[col].duplicated().any()
            )
        return unique_cache[key]

    from_valid = is_valid_key(ft, fc)
    to_valid = is_valid_key(tt, tc)
    if to_valid and not from_valid:
        return tt, tc, ft, fc
    if from_valid:
        return ft, fc, tt, tc
    return None
