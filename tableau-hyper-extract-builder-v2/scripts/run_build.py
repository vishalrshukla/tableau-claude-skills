#!/usr/bin/env python3
"""
Main entry point. Points at a folder containing the four input files
(ERD.*, .env, tablelist.*, data_dictionary.*) and produces a .hyper extract
plus a build log.

Usage:
    python run_build.py --folder <path> [--output out.hyper]
        [--erd <path> | --erd-json erd.json] [--table-list <path>]
        [--data-dictionary <path>] [--derived-columns derived_columns.json]
        [--env <path>]

PDF/image ERDs and free-form data-dictionary formulas both need a judgment
call this script can't make on its own -- see the errors this script raises
for exactly what to do (read the file with Claude's Read tool, hand-author
the JSON, re-run).
"""
import argparse
import json
import os
import re
import sys

import parse_erd
import parse_table_list
import parse_data_dictionary
import load_source
import build_hyper
import build_tds
import build_tdsx
from build_log import BuildLog

STRUCTURED_ERD_EXTS = {"csv", "xlsx", "xls"}
VISUAL_ERD_EXTS = {"pdf", "png", "jpg", "jpeg"}
DATA_FILE_EXTS_PRIORITY = ["csv", "xlsx", "xls", "json"]


def find_input_file(folder, prefix, required, extensions=None):
    try:
        names = os.listdir(folder)
    except OSError as e:
        raise ValueError(f"cannot read folder '{folder}': {e}")

    candidates = []
    for name in names:
        stem, ext = os.path.splitext(name)
        if stem.lower() != prefix.lower():
            continue
        if extensions and ext.lower().lstrip(".") not in extensions:
            continue
        candidates.append(os.path.join(folder, name))

    if not candidates:
        if required:
            raise ValueError(f"no '{prefix}.*' file found in {folder}")
        return None
    if len(candidates) > 1:
        raise ValueError(
            f"multiple '{prefix}.*' files found in {folder}: {candidates} -- "
            "pass an explicit path to disambiguate"
        )
    return candidates[0]


def sanitize_filename(name):
    """Makes a data source name safe as a filename -- strips characters
    Windows (the strictest common case) rejects in a path segment, but keeps
    spaces/punctuation otherwise, since this is a human-chosen display name,
    not an identifier."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip().strip(".")
    return cleaned or "output"


def resolve_file_source(files_dir, table_name):
    for ext in DATA_FILE_EXTS_PRIORITY:
        candidate = os.path.join(files_dir, f"{table_name}.{ext}")
        if os.path.isfile(candidate):
            return candidate
    return None


def load_erd(args, folder, requested_tables, log):
    # ERD.* commonly documents a whole schema, well beyond just the tables
    # this particular build requests (e.g. 21 tables/35 relationships in the
    # ERD, 7 tables requested) -- the log only shows the relationships that
    # actually touch two requested tables, not the full schema, so it stays
    # scannable instead of drowning the relevant joins in irrelevant ones.
    def log_relevant(relationships):
        requested = set(requested_tables)
        log.set_erd_relationships([
            r for r in relationships if r["from_table"] in requested and r["to_table"] in requested
        ])

    if args.erd_json:
        with open(args.erd_json) as f:
            erd = json.load(f)
        log_relevant(erd["relationships"])
        return erd

    erd_path = args.erd or find_input_file(
        folder, "ERD", required=False, extensions=STRUCTURED_ERD_EXTS | VISUAL_ERD_EXTS
    )
    if erd_path is None:
        if len(requested_tables) == 1:
            log.set_erd_not_needed()
        else:
            log.set_erd_missing()
        return None

    ext = os.path.splitext(erd_path)[1].lstrip(".").lower()
    if ext in STRUCTURED_ERD_EXTS:
        erd = parse_erd.parse_erd_file(erd_path)
        log_relevant(erd["relationships"])
        return erd
    if ext in VISUAL_ERD_EXTS:
        raise ValueError(
            f"ERD file '{erd_path}' is a {ext} -- it needs to be read visually, not parsed by "
            "script. Open it with the Read tool, transcribe the relationships into erd.json "
            "using the schema in references/erd-format.md, then re-run with --erd-json erd.json."
        )
    raise ValueError(f"unrecognized ERD file extension '.{ext}' for '{erd_path}'")


def load_data_dictionary(args, folder, requested_tables, log):
    dd_path = args.data_dictionary or find_input_file(
        folder, "data_dictionary", required=False, extensions={"csv", "xlsx", "xls"}
    )
    if dd_path is None:
        return {}, []

    rows = parse_data_dictionary.parse_data_dictionary_file(dd_path)

    in_scope, out_of_scope = [], []
    for row in rows:
        (in_scope if row["table"] in requested_tables else out_of_scope).append(row)
    for row in out_of_scope:
        log.add_warning(
            f"data_dictionary: table '{row['table']}' (column '{row['column']}') is not in "
            "tablelist.* -- skipped, no table gets created beyond the table list"
        )

    existing_columns = {}
    new_rows = []
    for row in in_scope:
        if row["is_new"]:
            new_rows.append(row)
        else:
            existing_columns.setdefault(row["table"], {})[row["column"]] = row["description"]

    return existing_columns, new_rows


def load_derived_specs(args, folder, new_rows, log):
    # Not just "if new_rows found a file" -- an explicit/discovered derived_columns.json
    # is used whenever present, even if new_rows is empty (e.g. calculated columns came
    # from a separate KPI/measures sheet rather than data_dictionary.*'s own rows).
    specs_path = args.derived_columns or find_input_file(folder, "derived_columns", required=False, extensions={"json"})
    if specs_path is None:
        if not new_rows:
            return []
        wanted = [f"{r['table']}.{r['column']}" for r in new_rows]
        raise ValueError(
            f"data_dictionary defines {len(new_rows)} new column(s) needing derivation logic "
            f"({wanted}), but no derived_columns.json was found. Read each row's plain-English "
            "formula and hand-author derived_columns.json (schema in references/"
            "data-dictionary-format.md), then re-run with --derived-columns derived_columns.json."
        )

    with open(specs_path) as f:
        specs = json.load(f)

    spec_keys = {(s["table"], s["column"]) for s in specs}
    for row in new_rows:
        if (row["table"], row["column"]) not in spec_keys:
            log.add_warning(
                f"data_dictionary defines new column '{row['table']}.{row['column']}' but "
                "derived_columns.json has no matching entry -- it will not be computed"
            )
    return specs


def check_erd_coverage(erd, requested_tables, log):
    if not erd:
        return
    touched = {r["from_table"] for r in erd["relationships"]} | {r["to_table"] for r in erd["relationships"]}
    for table in requested_tables:
        if table not in touched:
            log.add_warning(
                f"table '{table}' is in tablelist.* but has no relationships in the ERD -- "
                "confirm this is expected (a standalone table) or check for a naming mismatch"
            )


def build_manifest(source, table_entries, folder, log):
    manifest = {}
    if source["source_type"] == "files":
        files_dir = source["files_dir"] or folder
        for entry in table_entries:
            table = entry["table"]
            if entry["file"]:
                path = entry["file"] if os.path.isabs(entry["file"]) else os.path.join(files_dir, entry["file"])
            else:
                path = resolve_file_source(files_dir, table)
            if not path or not os.path.isfile(path):
                log.add_table_result(table, "error", message=f"no source file found for '{table}' under {files_dir}")
                continue
            spec = {"file": path}
            if entry["sheet"]:
                spec["sheet"] = entry["sheet"]
            manifest[table] = spec
    else:
        schema = source.get("schema")
        qualified = f"{schema}.{{}}".format if schema else "{}".format
        for entry in table_entries:
            table = entry["table"]
            manifest[table] = {"query": entry["query"] or f"SELECT * FROM {qualified(table)}"}
    return manifest


def build_tds_and_tdsx(output_path, erd, log):
    """A bare .hyper carries no join metadata -- opening one directly in
    Tableau shows disconnected tables with an empty canvas until someone
    manually relates every one of them. So whenever it's possible to, this
    also builds a .tds (joins baked in from the ERD) and packages it with
    the .hyper into a single .tdsx -- the one file actually worth handing
    someone. Best-effort: skips with a clear warning rather than failing the
    whole build if there's no way to join what got built (no ERD, or the
    ERD doesn't connect the tables that actually succeeded)."""
    succeeded = [t["name"] for t in log.tables if t["status"] in ("ok", "warning")]
    if not succeeded:
        return

    single_table = succeeded[0] if len(succeeded) == 1 else None
    if single_table is None and not erd:
        log.add_warning(
            f".tds/.tdsx skipped: {len(succeeded)} tables were extracted but no ERD relationships "
            "are available to join them -- the .hyper alone will show them as disconnected tables "
            "in Tableau. Provide ERD.* (or --erd-json) to get a joined, ready-to-use package."
        )
        return

    tds_path = os.path.splitext(output_path)[0] + ".tds"
    tdsx_path = os.path.splitext(output_path)[0] + ".tdsx"
    try:
        build_tds.build_tds(output_path, erd, single_table, tds_path)
        build_tdsx.package_with_hyper(tds_path, output_path, tdsx_path)
        log.set_tdsx_path(tdsx_path)
    except Exception as e:
        log.add_warning(
            f".tds/.tdsx skipped: could not build a joined package from the {len(succeeded)} extracted "
            f"table(s) ({e}). The .hyper is still valid but will show disconnected tables in Tableau "
            "until related manually."
        )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--folder", required=True, help="Folder containing ERD.*, .env, tablelist.*, data_dictionary.*")
    ap.add_argument("-o", "--output", help="Output .hyper path (default: <folder>/<folder-name>.hyper)")
    ap.add_argument("--erd", help="Explicit ERD file path (overrides auto-discovery)")
    ap.add_argument("--erd-json", help="Pre-parsed erd.json (for PDF/image ERDs Claude already read)")
    ap.add_argument("--table-list", help="Explicit tablelist.* path")
    ap.add_argument("--data-dictionary", help="Explicit data_dictionary.* path")
    ap.add_argument("--derived-columns", help="Explicit derived_columns.json path")
    ap.add_argument("--documented-kpis", help="JSON list of KPIs to log as documented-but-not-materialized "
                                               "(see references/data-dictionary-format.md)")
    ap.add_argument("--env", help="Explicit .env path")
    args = ap.parse_args()

    folder = os.path.abspath(args.folder)
    log = BuildLog()

    try:
        env_path = args.env or os.path.join(folder, ".env")
        if not os.path.isfile(env_path):
            raise ValueError(f"no .env found at {env_path}")
        source = load_source.load_source_config(env_path)
        log.set_source(load_source.describe(source))

        table_list_path = args.table_list or find_input_file(
            folder, "tablelist", required=True, extensions={"csv", "xlsx", "xls", "txt"}
        )
        table_entries = parse_table_list.parse_table_list_file(table_list_path)
        requested_tables = [e["table"] for e in table_entries]

        erd = load_erd(args, folder, requested_tables, log)
        check_erd_coverage(erd, requested_tables, log)

        existing_columns, new_rows = load_data_dictionary(args, folder, set(requested_tables), log)
        derived_specs = load_derived_specs(args, folder, new_rows, log)

        if args.documented_kpis:
            with open(args.documented_kpis) as f:
                for kpi in json.load(f):
                    log.add_documented_kpi(**kpi)

        manifest = build_manifest(source, table_entries, folder, log)

    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)

    default_name = source.get("data_source_name") or os.path.basename(folder.rstrip("\\/")) or "output"
    output_path = args.output or os.path.join(folder, f"{sanitize_filename(default_name)}.hyper")
    if not os.path.isabs(output_path):
        output_path = os.path.join(folder, output_path)
    log_path = os.path.splitext(output_path)[0] + ".log.txt"

    build_hyper.build(
        manifest, output_path, log,
        env_file=env_path if source["source_type"] == "database" else None,
        derived_specs=derived_specs,
        existing_columns=existing_columns,
        erd=erd,
    )

    build_tds_and_tdsx(output_path, erd, log)

    log.write(log_path)
    print(f"Extract written to {output_path}")
    if log.tdsx_path:
        print(f"Joined package written to {log.tdsx_path} -- this is the file to open in Tableau")
    print(f"Log written to {log_path}")
    if log.errors:
        print(f"{len(log.errors)} error(s) -- see the log", file=sys.stderr)


if __name__ == "__main__":
    main()
