#!/usr/bin/env python3
"""
Read this skill's unified .env and return a normalized source config:

    {"source_type": "files", "files_dir": "/abs/path or None"}
    {"source_type": "database", "db_type": "postgres", "cfg": {...}}

`cfg` uses the same key shape db_connect.py's connect()/public_connection_attrs()
expect (DB_HOST/DB_PORT/DB_NAME/DB_USER/DB_PASSWORD/...), regardless of
whether the .env supplied a connection string or individual fields.

See references/env-format.md for the full format. In short: SOURCE_TYPE is
optional (inferred from which keys are present), and a single connection
string is accepted under several common key names, not just one.
"""
import argparse
import sys
from urllib.parse import urlsplit, unquote

from dotenv import dotenv_values

CONN_STRING_KEYS = [
    "DB_CONNECTION_STRING", "DATABASE_URL", "DB_URL", "CONNECTION_STRING", "SUPABASE_DB_URL",
]

DB_INDICATOR_KEYS = {"DB_TYPE", "DB_HOST", "DB_USER", "DB_PASSWORD", "DB_NAME",
                      "DB_SERVICE_NAME", "DB_SID"} | set(CONN_STRING_KEYS)

URI_SCHEME_TO_DB_TYPE = {
    "postgres": "postgres", "postgresql": "postgres",
    "oracle": "oracle",
    "mssql": "sqlserver", "sqlserver": "sqlserver",
}

DEFAULT_PORT = {"postgres": "5432", "oracle": "1521", "sqlserver": "1433"}

REQUIRED_KEYS = {
    "postgres": ["DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD"],
    "oracle": ["DB_HOST", "DB_PORT", "DB_USER", "DB_PASSWORD"],  # + DB_SERVICE_NAME or DB_SID, checked separately
    "sqlserver": ["DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD"],
}


def infer_source_type(raw):
    explicit = (raw.get("SOURCE_TYPE") or "").strip().lower()
    if explicit in ("files", "database"):
        return explicit
    if explicit:
        raise ValueError(f"SOURCE_TYPE must be 'files' or 'database', got '{explicit}'")
    if any(raw.get(k) for k in DB_INDICATOR_KEYS):
        return "database"
    return "files"


def parse_connection_string(conn_str):
    """Returns (db_type, cfg) parsed from a scheme://user:pass@host:port/dbname URI.
    Only postgres has a reliably standard URI scheme -- Oracle/SQL Server connection
    strings, if used, still need an explicit DB_TYPE alongside them."""
    parts = urlsplit(conn_str)
    scheme = parts.scheme.lower()
    db_type = URI_SCHEME_TO_DB_TYPE.get(scheme)
    if db_type is None:
        raise ValueError(
            f"Unrecognized connection string scheme '{parts.scheme}'. Set DB_TYPE explicitly "
            "alongside the connection string, or use individual DB_* fields instead."
        )
    cfg = {
        "DB_HOST": parts.hostname or "",
        "DB_PORT": str(parts.port) if parts.port else "",
        "DB_NAME": parts.path.lstrip("/") if parts.path else "",
        "DB_USER": unquote(parts.username) if parts.username else "",
        "DB_PASSWORD": unquote(parts.password) if parts.password else "",
    }
    return db_type, cfg


def _validate_required(db_type, cfg):
    missing = [k for k in REQUIRED_KEYS[db_type] if not cfg.get(k)]
    if db_type == "oracle" and not (cfg.get("DB_SERVICE_NAME") or cfg.get("DB_SID")):
        missing.append("DB_SERVICE_NAME or DB_SID")
    if missing:
        raise ValueError(f"Missing required connection info for {db_type}: {missing}")


def load_source_config(env_path):
    raw = dotenv_values(env_path)
    source_type = infer_source_type(raw)
    data_source_name = (raw.get("DATA_SOURCE_NAME") or "").strip() or None

    if source_type == "files":
        files_dir = (raw.get("FILES_DIR") or "").strip() or None
        return {"source_type": "files", "files_dir": files_dir, "data_source_name": data_source_name}

    conn_str = None
    conn_str_key = None
    for key in CONN_STRING_KEYS:
        if raw.get(key):
            conn_str, conn_str_key = raw[key].strip(), key
            break

    db_type = (raw.get("DB_TYPE") or "").strip().lower() or None
    cfg = {}

    if conn_str:
        parsed_type, parsed_cfg = parse_connection_string(conn_str)
        db_type = db_type or parsed_type
        cfg.update(parsed_cfg)

    # Individual DB_* fields fill in / override anything the connection string didn't set,
    # so a user can mix a connection string with e.g. an explicit DB_PASSWORD override.
    for key in ("DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD", "DB_SERVICE_NAME", "DB_SID"):
        if raw.get(key):
            cfg[key] = raw[key]

    if not db_type:
        raise ValueError(
            "Could not determine DB_TYPE. Set DB_TYPE=postgres|oracle|sqlserver explicitly, "
            f"or use a connection string (checked keys: {CONN_STRING_KEYS}) with a "
            "postgres(ql):// scheme -- the only one inferred automatically."
        )
    if db_type not in DEFAULT_PORT:
        raise ValueError(f"DB_TYPE must be one of {list(DEFAULT_PORT)}, got '{db_type}'")

    if not cfg.get("DB_PORT"):
        cfg["DB_PORT"] = DEFAULT_PORT[db_type]
    _validate_required(db_type, cfg)

    for opt_key in ("DB_ODBC_DRIVER", "DB_TRUST_SERVER_CERT"):
        if raw.get(opt_key):
            cfg[opt_key] = raw[opt_key]

    schema = (raw.get("DB_SCHEMA") or "").strip() or None

    return {
        "source_type": "database", "db_type": db_type, "cfg": cfg, "schema": schema,
        "data_source_name": data_source_name, "_conn_str_key": conn_str_key,
    }


def describe(source, mask_password=True):
    """Human-readable summary safe to print -- never includes DB_PASSWORD."""
    if source["source_type"] == "files":
        return f"files (FILES_DIR={source['files_dir'] or '<input folder>'})"
    cfg = source["cfg"]
    bits = {k: v for k, v in cfg.items() if k != "DB_PASSWORD"}
    if mask_password and cfg.get("DB_PASSWORD"):
        bits["DB_PASSWORD"] = "***"
    schema_note = f", schema={source['schema']}" if source.get("schema") else ""
    return f"database ({source['db_type']}){schema_note} {bits}"


def main():
    ap = argparse.ArgumentParser(description="Resolve this skill's unified .env into a source config (for debugging).")
    ap.add_argument("env_file")
    args = ap.parse_args()

    try:
        source = load_source_config(args.env_file)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)

    print(describe(source))


if __name__ == "__main__":
    main()
