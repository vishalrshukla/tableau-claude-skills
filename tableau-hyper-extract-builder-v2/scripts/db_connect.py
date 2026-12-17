#!/usr/bin/env python3
"""
Build a live DB connection for Postgres, Oracle, or SQL Server from a
resolved (db_type, cfg) pair -- see load_source.py for how those get
resolved from the unified .env (SOURCE_TYPE, connection strings, or
individual DB_* fields).

This is used two ways by the skill:
  1. To pull data into pandas when building a Hyper extract from a database.
  2. To read connection attributes (server/port/dbname/username) -- never the
     password -- for logging. Nothing here ever writes a password to any
     output file.
"""
import argparse
import sys
import subprocess

import load_source


PIP_PACKAGE = {
    "postgres": "psycopg2-binary",
    "oracle": "oracledb",
    "sqlserver": "pyodbc",
}


def load_env(env_path):
    """Back-compat / standalone-CLI helper: resolve a .env straight to
    (db_type, cfg), erroring if it isn't a database source. Delegates to
    load_source.load_source_config so the alias-matching and inference
    rules live in exactly one place."""
    source = load_source.load_source_config(env_path)
    if source["source_type"] != "database":
        raise ValueError(f"{env_path} resolves to SOURCE_TYPE=files, not a database source")
    return source["db_type"], source["cfg"]


def ensure_driver(db_type):
    pkg = PIP_PACKAGE[db_type]
    try:
        if db_type == "postgres":
            import psycopg2  # noqa
        elif db_type == "oracle":
            import oracledb  # noqa
        elif db_type == "sqlserver":
            import pyodbc  # noqa
    except ImportError:
        print(f"Installing {pkg} ...", file=sys.stderr)
        subprocess.run([sys.executable, "-m", "pip", "install", pkg], check=True)


def connect(db_type, cfg):
    """Returns a DB-API connection. Caller is responsible for closing it."""
    ensure_driver(db_type)
    if db_type == "postgres":
        import psycopg2
        return psycopg2.connect(
            host=cfg["DB_HOST"], port=cfg["DB_PORT"], dbname=cfg["DB_NAME"],
            user=cfg["DB_USER"], password=cfg["DB_PASSWORD"],
        )
    if db_type == "oracle":
        import oracledb
        dsn = oracledb.makedsn(
            cfg["DB_HOST"], cfg["DB_PORT"],
            service_name=cfg.get("DB_SERVICE_NAME"), sid=cfg.get("DB_SID"),
        )
        return oracledb.connect(user=cfg["DB_USER"], password=cfg["DB_PASSWORD"], dsn=dsn)
    if db_type == "sqlserver":
        import pyodbc
        driver = cfg.get("DB_ODBC_DRIVER", "{ODBC Driver 18 for SQL Server}")
        conn_str = (
            f"DRIVER={driver};SERVER={cfg['DB_HOST']},{cfg['DB_PORT']};"
            f"DATABASE={cfg['DB_NAME']};UID={cfg['DB_USER']};PWD={cfg['DB_PASSWORD']};"
            f"TrustServerCertificate={cfg.get('DB_TRUST_SERVER_CERT', 'yes')}"
        )
        return pyodbc.connect(conn_str)
    raise ValueError(db_type)


def public_connection_attrs(db_type, cfg):
    """Attributes safe to log or embed in a .tds -- never the password."""
    attrs = {"server": cfg["DB_HOST"], "port": cfg["DB_PORT"], "username": cfg["DB_USER"]}
    if db_type == "oracle":
        attrs["service"] = cfg.get("DB_SERVICE_NAME") or cfg.get("DB_SID")
    else:
        attrs["dbname"] = cfg["DB_NAME"]
    return attrs


def list_tables(db_type, cfg, schema=None):
    """Best-effort table listing, used by run_build.py for a pre-flight
    connectivity check before pulling real data."""
    conn = connect(db_type, cfg)
    try:
        cur = conn.cursor()
        if db_type == "postgres":
            cur.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = %s ORDER BY table_name",
                (schema or "public",),
            )
        elif db_type == "sqlserver":
            cur.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = ? ORDER BY table_name",
                (schema or "dbo",),
            )
        else:  # oracle
            cur.execute("SELECT table_name FROM user_tables ORDER BY table_name")
        return [row[0] for row in cur.fetchall()]
    finally:
        conn.close()


def main():
    ap = argparse.ArgumentParser(description="Test connectivity to a DB defined in a .env file.")
    ap.add_argument("env_file")
    ap.add_argument("--query", help="Optional query to test, e.g. 'SELECT 1'")
    ap.add_argument("--list-tables", action="store_true", help="List tables instead of running a query")
    ap.add_argument("--schema", help="Schema to list tables from (default: public/dbo, or all for Oracle's own user)")
    args = ap.parse_args()

    db_type, cfg = load_env(args.env_file)
    print(f"DB_TYPE={db_type}  attrs={public_connection_attrs(db_type, cfg)}")

    if args.list_tables:
        for name in list_tables(db_type, cfg, schema=args.schema):
            print(name)
        return

    conn = connect(db_type, cfg)
    try:
        cur = conn.cursor()
        cur.execute(args.query or "SELECT 1")
        print("Connection OK. Sample result:", cur.fetchone())
    finally:
        conn.close()


if __name__ == "__main__":
    main()
