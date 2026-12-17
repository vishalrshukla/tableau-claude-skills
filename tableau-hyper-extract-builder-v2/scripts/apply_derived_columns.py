#!/usr/bin/env python3
"""
Apply derived_columns.json against a dict of already-loaded {table: DataFrame}.

Each entry is one of two kinds:

  row_expr:
    Evaluated with DataFrame.eval() against the target table's own columns
    (including earlier-applied new columns in the same table, since entries
    run in list order).
    {"table": "orders", "column": "total_amount", "kind": "row_expr",
     "expr": "price * quantity", "definition": "...", "grain": "row"}

    Optionally, "joins" borrows columns from other tables first (e.g. a unit
    cost that lives on a dimension table, not the fact table), left-joined
    in on a key that must be unique on the other side -- this is refused
    rather than silently fanning out the row count if it isn't:
    {"table": "inventory_balance", "column": "inventory_value", "kind": "row_expr",
     "joins": [{"table": "item_master", "left_key": "item_id",
                "right_key": "item_id", "columns": ["standard_cost"]}],
     "expr": "available_qty * standard_cost", "definition": "...", "grain": "row"}

  aggregate:
    Groups source_table by group_by, aggregates agg_column with agg_func,
    then maps the result onto `table` via join_key_on_target. This one
    mechanism covers all three real cases -- a same-table window/transform
    (source_table == table), a cross-table aggregate landing at a coarser
    table's own natural grain (broadcast: false), and a cross-table
    aggregate broadcast onto every matching row of a finer table
    (broadcast: true) -- because mapping a group-indexed Series onto a key
    column produces exactly the right shape in every case; `broadcast` is
    the *stated* intent, used for the log, and is cross-checked against
    what actually happened (duplicate values landing on multiple rows).
    {"table": "customers", "column": "lifetime_value", "kind": "aggregate",
     "source_table": "orders", "group_by": "customer_id",
     "agg_column": "total_amount", "agg_func": "sum",
     "join_key_on_target": "customer_id", "broadcast": false,
     "definition": "...", "grain": "..."}

`table` must already be one of the loaded DataFrames (i.e. in tablelist.*) --
this never creates a new table. Every entry is applied independently; one
entry's failure is recorded and does not stop the rest, matching the
resilient per-table build behaviour in build_hyper.py.

Returns a list of result records (see apply_all()) for build_log.py to render.
"""
import argparse
import json
import sys

AGG_FUNC_ALLOWLIST = {"sum", "mean", "count", "min", "max", "nunique", "median"}


def _apply_row_expr(dfs, spec):
    table = spec["table"]
    if table not in dfs:
        raise ValueError(f"table '{table}' was not loaded (check tablelist.*)")
    df = dfs[table]

    joins = spec.get("joins") or []
    if not joins:
        df[spec["column"]] = df.eval(spec["expr"])
        return {"rows_affected": len(df), "distinct_groups": None, "duplicated": False}

    # Row-level formula that needs columns borrowed from other tables (e.g. a
    # unit cost that lives on a dimension table, not the fact table itself).
    # Left-joined in on a key, requiring that key to be unique on the other
    # side -- this must stay row-preserving, not a fan-out join.
    working = df.reset_index(drop=True).copy()
    working["__orig_idx"] = working.index
    for j in joins:
        other_table = j["table"]
        if other_table not in dfs:
            raise ValueError(f"join table '{other_table}' was not loaded (check tablelist.*)")
        other_df = dfs[other_table]
        for key in (j["right_key"], *j["columns"]):
            if key not in other_df.columns:
                raise ValueError(f"'{key}' not found in join table '{other_table}'")
        if other_df[j["right_key"]].duplicated().any():
            raise ValueError(
                f"join table '{other_table}' has duplicate values in '{j['right_key']}' -- "
                "joining on it would change row count, so it's refused rather than silently fanning out"
            )
        other = other_df[[j["right_key"]] + j["columns"]]
        working = working.merge(other, how="left", left_on=j["left_key"], right_on=j["right_key"], suffixes=("", "_joined"))

    working = working.sort_values("__orig_idx").reset_index(drop=True)
    result = working.eval(spec["expr"])
    df[spec["column"]] = list(result)
    return {"rows_affected": len(df), "distinct_groups": None, "duplicated": False}


def _apply_aggregate(dfs, spec):
    table = spec["table"]
    source_table = spec["source_table"]
    if table not in dfs:
        raise ValueError(f"table '{table}' was not loaded (check tablelist.*)")
    if source_table not in dfs:
        raise ValueError(f"source_table '{source_table}' was not loaded (check tablelist.*)")

    agg_func = spec["agg_func"]
    if agg_func not in AGG_FUNC_ALLOWLIST:
        raise ValueError(f"agg_func '{agg_func}' not allowed -- use one of {sorted(AGG_FUNC_ALLOWLIST)}")

    group_by = spec["group_by"]
    agg_column = spec["agg_column"]
    src = dfs[source_table]
    if group_by not in src.columns:
        raise ValueError(f"group_by column '{group_by}' not found in source_table '{source_table}'")
    if agg_column not in src.columns:
        raise ValueError(f"agg_column '{agg_column}' not found in source_table '{source_table}'")

    agg_series = src.groupby(group_by)[agg_column].agg(agg_func)

    target = dfs[table]
    join_key = spec["join_key_on_target"]
    if join_key not in target.columns:
        raise ValueError(f"join_key_on_target '{join_key}' not found in table '{table}' "
                          "(it must already exist as a raw or earlier-derived column)")

    mapped = target[join_key].map(agg_series)
    target[spec["column"]] = mapped

    rows_affected = len(target)
    non_null = mapped.notna().sum()
    distinct_groups = target.loc[mapped.notna(), join_key].nunique()
    duplicated = non_null > distinct_groups  # more rows carry a value than there are distinct groups -> broadcast happened

    if non_null < rows_affected:
        note = f"{rows_affected - non_null} row(s) had no matching '{group_by}' in {source_table} -> null"
    else:
        note = None

    return {
        "rows_affected": int(rows_affected),
        "distinct_groups": int(distinct_groups),
        "duplicated": bool(duplicated),
        "note": note,
    }


def apply_all(dfs, specs):
    """Applies every spec against dfs in place (adding columns to the
    DataFrames already in the dict). Returns a list of per-column result
    records, in spec order, for logging."""
    results = []
    for spec in specs:
        record = {
            "table": spec.get("table"),
            "column": spec.get("column"),
            "kind": spec.get("kind"),
            "definition": spec.get("definition"),
            "grain": spec.get("grain"),
            "status": "ok",
            "message": None,
        }
        try:
            if spec["kind"] == "row_expr":
                detail = _apply_row_expr(dfs, spec)
            elif spec["kind"] == "aggregate":
                if spec.get("source_table") == spec.get("table") and not spec.get("broadcast", True):
                    raise ValueError("source_table == table requires broadcast: true (a same-table aggregate can't reduce its own row count)")
                detail = _apply_aggregate(dfs, spec)
            else:
                raise ValueError(f"unknown kind '{spec.get('kind')}' -- expected 'row_expr' or 'aggregate'")
            record.update(detail)
        except Exception as e:
            record["status"] = "error"
            record["message"] = str(e)
        results.append(record)
    return results


def main():
    ap = argparse.ArgumentParser(description="Debug helper: apply derived_columns.json against CSVs and print the result.")
    ap.add_argument("derived_columns_json")
    ap.add_argument("--table", action="append", required=True,
                     help="name=path.csv, repeatable, one per table referenced in derived_columns.json")
    args = ap.parse_args()

    import pandas as pd
    dfs = {}
    for entry in args.table:
        name, path = entry.split("=", 1)
        dfs[name] = pd.read_csv(path)

    with open(args.derived_columns_json) as f:
        specs = json.load(f)

    results = apply_all(dfs, specs)
    for r in results:
        print(json.dumps(r))
    if any(r["status"] == "error" for r in results):
        sys.exit(1)


if __name__ == "__main__":
    main()
