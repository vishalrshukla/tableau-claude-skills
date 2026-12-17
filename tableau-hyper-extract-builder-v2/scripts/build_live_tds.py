#!/usr/bin/env python3
"""
Builds a Tableau .tds -- every table from tablelist.* joined per the ERD --
connecting live to the database or to CSV files, and packages it into a
.tdsx. No .hyper extract at all: this is the minimal path, ERD.* + .env +
tablelist.* in, a joined .tds + .tdsx out, plus a short log of what was
built. See references/tds-xml-format.md for why a live connection is a
lower-risk way to get proper joins than the .hyper-extract path.

Usage:
    python build_live_tds.py --folder <path> [--erd-json erd.json] [-o output.tds]
"""
import argparse
import json
import os
import sys

import parse_erd
import parse_table_list
import load_source
import build_tds
import build_tdsx

STRUCTURED_ERD_EXTS = {"csv", "xlsx", "xls"}
VISUAL_ERD_EXTS = {"pdf", "png", "jpg", "jpeg"}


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


def load_erd(args, folder, requested_tables):
    if args.erd_json:
        with open(args.erd_json) as f:
            return json.load(f)

    erd_path = args.erd or find_input_file(
        folder, "ERD", required=False, extensions=STRUCTURED_ERD_EXTS | VISUAL_ERD_EXTS
    )
    if erd_path is None:
        return None

    ext = os.path.splitext(erd_path)[1].lstrip(".").lower()
    if ext in STRUCTURED_ERD_EXTS:
        return parse_erd.parse_erd_file(erd_path)
    if ext in VISUAL_ERD_EXTS:
        raise ValueError(
            f"ERD file '{erd_path}' is a {ext} -- it needs to be read visually, not parsed by "
            "script. Open it with the Read tool, transcribe the relationships into erd.json "
            "per references/erd-format.md, then re-run with --erd-json erd.json."
        )
    raise ValueError(f"unrecognized ERD file extension '.{ext}' for '{erd_path}'")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--folder", required=True, help="Folder containing ERD.*, .env, tablelist.*")
    ap.add_argument("-o", "--output", help="Output .tds path (default: <folder>/<folder-name>.tds)")
    ap.add_argument("--erd", help="Explicit ERD file path (overrides auto-discovery)")
    ap.add_argument("--erd-json", help="Pre-parsed erd.json (for PDF/image ERDs read visually)")
    ap.add_argument("--table-list", help="Explicit tablelist.* path")
    ap.add_argument("--env", help="Explicit .env path")
    args = ap.parse_args()

    folder = os.path.abspath(args.folder)
    log_lines = []

    def log(line):
        log_lines.append(line)
        print(line, file=sys.stderr)

    folder_name = os.path.basename(folder.rstrip("\\/")) or "output"
    output_path = args.output or os.path.join(folder, f"{folder_name}.tds")
    if not os.path.isabs(output_path):
        output_path = os.path.join(folder, output_path)
    log_path = os.path.splitext(output_path)[0] + ".log.txt"

    try:
        env_path = args.env or os.path.join(folder, ".env")
        if not os.path.isfile(env_path):
            raise ValueError(f"no .env found at {env_path}")

        table_list_path = args.table_list or find_input_file(
            folder, "tablelist", required=True, extensions={"csv", "xlsx", "xls", "txt"}
        )
        table_entries = parse_table_list.parse_table_list_file(table_list_path)
        requested_tables = [e["table"] for e in table_entries]
        log(f"Tables requested ({len(requested_tables)}): {requested_tables}")

        erd = load_erd(args, folder, requested_tables)
        single_table = requested_tables[0] if len(requested_tables) == 1 else None
        if erd is None and single_table is None:
            raise ValueError(
                f"{len(requested_tables)} tables requested but no ERD was found -- an ERD is required "
                "to join more than one table. Provide ERD.* (or --erd-json)."
            )
        if erd:
            relevant = [r for r in erd["relationships"]
                        if r["from_table"] in requested_tables and r["to_table"] in requested_tables]
            log(f"ERD relationships covering these tables ({len(relevant)}):")
            for r in relevant:
                log(f"  {r['from_table']}.{r['from_column']} -> {r['to_table']}.{r['to_column']} ({r['join_type']})")

        source = load_source.load_source_config(env_path)
        log(f"Source: {load_source.describe(source)}")

        if source["source_type"] == "database":
            _, tables_used, errors = build_tds.mode_live_db(
                env_path, requested_tables, erd, single_table, output_path
            )
        else:
            files_dir = source["files_dir"] or folder
            _, tables_used, errors = build_tds.mode_live_file(
                files_dir, requested_tables, erd, single_table, output_path
            )

        log(f"Tables included in the .tds ({len(tables_used)}): {tables_used}")
        for table_name, message in errors:
            log(f"WARNING: table '{table_name}' could not be introspected, so it's not in the .tds: {message}")

    except ValueError as e:
        log(f"ERROR: {e}")
        with open(log_path, "w", encoding="utf-8") as f:
            f.write("\n".join(log_lines) + "\n")
        print(f"Log written to {log_path}", file=sys.stderr)
        sys.exit(1)

    tdsx_path = os.path.splitext(output_path)[0] + ".tdsx"
    if source["source_type"] == "database":
        build_tdsx.package_tds_only(output_path, tdsx_path)
    else:
        filenames = [t if t.lower().endswith(".csv") else f"{t}.csv" for t in tables_used]
        build_tdsx.package_with_csv_dir(output_path, files_dir, tdsx_path, filenames=filenames)
    log(f".tdsx written to {tdsx_path}")

    with open(log_path, "w", encoding="utf-8") as f:
        f.write("\n".join(log_lines) + "\n")

    print(f"Extract-free .tds written to {output_path}")
    print(f".tdsx written to {tdsx_path}")
    print(f"Log written to {log_path}")


if __name__ == "__main__":
    main()
