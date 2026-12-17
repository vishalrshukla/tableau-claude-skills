#!/usr/bin/env python3
"""
Run a generated SQL file (the semantic views) against the database in .env.

Changes the database, so it refuses to run without --yes. The skill shows the
SQL to the user and passes --yes only after they agree. Statements run in one
transaction (Postgres / Oracle / SQL Server batches split on GO): if one fails,
nothing is kept.

After a successful run, --check counts the rows of every view it created, so a
view that is valid SQL but returns nothing is noticed straight away.

Usage:
    python apply_sql.py --env .env --sql semantic/<name>_semantic_views.sql --yes [--check]
"""
import argparse
import re
import sys
import warnings

import db_connect
import load_source

warnings.filterwarnings("ignore", message="pandas only supports SQLAlchemy")


def split_statements(sql, db_type):
    lines = [ln for ln in sql.splitlines() if not ln.strip().startswith("--")]
    text = "\n".join(lines)
    if db_type == "sqlserver":
        parts = re.split(r"^\s*GO\s*$", text, flags=re.M | re.I)
    else:
        parts = re.split(r";\s*$", text, flags=re.M)
    return [p.strip().rstrip(";") for p in parts if p.strip()]


def created_views(statements):
    out = []
    for s in statements:
        m = re.search(r"CREATE\s+(?:OR\s+(?:REPLACE|ALTER)\s+)?VIEW\s+([^\s(]+)", s, re.I)
        if m:
            out.append(m.group(1))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", required=True)
    ap.add_argument("--sql", required=True)
    ap.add_argument("--yes", action="store_true", help="confirm: the user agreed to run this SQL")
    ap.add_argument("--check", action="store_true", help="count rows in each created view afterwards")
    ap.add_argument("--dry-run", action="store_true",
                    help="run everything (and --check) inside a transaction, then roll back: proves the SQL works "
                         "without changing the database (Postgres and SQL Server; Oracle DDL auto-commits)")
    args = ap.parse_args()

    source = load_source.load_source_config(args.env)
    if source["source_type"] != "database":
        print("ERROR: .env is a files source; views can only be created in a database.", file=sys.stderr)
        sys.exit(2)
    with open(args.sql, encoding="utf-8") as f:
        statements = split_statements(f.read(), source["db_type"])
    views = created_views(statements)
    print(f"{len(statements)} statement(s), {len(views)} view(s): {', '.join(views)}")
    if args.dry_run and source["db_type"] == "oracle":
        print("ERROR: Oracle commits DDL immediately, so a dry run is not possible.", file=sys.stderr)
        sys.exit(2)
    if not args.yes and not args.dry_run:
        print("Not run: pass --yes once the user has agreed to create these objects.", file=sys.stderr)
        sys.exit(3)

    conn = db_connect.connect(source["db_type"], source["cfg"])
    try:
        cur = conn.cursor()
        for i, s in enumerate(statements, 1):
            try:
                cur.execute(s)
            except Exception as e:  # noqa: BLE001
                conn.rollback()
                print(f"ERROR in statement {i}: {str(e).strip().splitlines()[0]}\n{s[:400]}", file=sys.stderr)
                print("Rolled back: nothing was created.", file=sys.stderr)
                sys.exit(1)
        if args.check:
            for v in views:
                cur.execute(f"SELECT COUNT(*) FROM {v}")
                print(f"  {v}: {cur.fetchone()[0]:,} rows")
        if args.dry_run:
            conn.rollback()
            print("Dry run OK: every statement ran; rolled back, nothing was kept.")
        else:
            conn.commit()
            print("Committed.")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
