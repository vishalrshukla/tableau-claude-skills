#!/usr/bin/env python3
"""
Package a .tds (plus whatever local files it references, if any) into a
single portable .tdsx -- just a zip, with any local data placed under
Data/Datasources/ and the .tds's own attributes repointed there. This is
the one file worth handing someone: double-click it and Tableau opens the
data source ready to use, no loose files to keep track of.

Three cases, matching the tableau-datasource-builder skill's build_tdsx.py:
  package_with_hyper    -- a .tds pointing at a .hyper extract
  package_with_csv_dir  -- a live-file .tds (class='textscan'), bundles the CSVs
  package_tds_only      -- a live-db .tds -- nothing local to bundle

Usage:
    python build_tdsx.py --tds output.tds --hyper output.hyper -o output.tdsx
    python build_tdsx.py --tds output.tds --csv-dir /path/to/csvs -o output.tdsx
    python build_tdsx.py --tds output.tds -o output.tdsx   # live-db, nothing local to bundle
"""
import argparse
import os
import zipfile


def package_with_hyper(tds_path, hyper_path, out_path):
    tds_content = open(tds_path, encoding="utf-8").read()
    hyper_name = os.path.basename(hyper_path)
    rel_path = f"Data/Datasources/{hyper_name}"
    tds_content = tds_content.replace(f"filename='{hyper_name}'", f"filename='{rel_path}'")
    tds_content = tds_content.replace(f'filename="{hyper_name}"', f'filename="{rel_path}"')
    tds_content = tds_content.replace(f"dbname='{hyper_name}'", f"dbname='{rel_path}'")
    tds_content = tds_content.replace(f'dbname="{hyper_name}"', f'dbname="{rel_path}"')

    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(os.path.basename(tds_path), tds_content)
        z.write(hyper_path, rel_path)


def package_with_csv_dir(tds_path, csv_dir, out_path, filenames=None):
    """filenames: the specific CSVs to bundle (e.g. just the tables actually
    used in the .tds), not every .csv sitting in csv_dir -- that directory
    commonly also holds ERD.*/tablelist.*/data_dictionary.* in this skill's
    layout, which aren't data tables and shouldn't end up inside the .tdsx.
    Defaults to every .csv in the directory for standalone/CLI use where the
    caller hasn't narrowed it down."""
    tds_content = open(tds_path, encoding="utf-8").read()
    dir_name = os.path.basename(os.path.normpath(csv_dir))
    rel_dir = f"Data/Datasources/{dir_name}"
    tds_content = tds_content.replace(f"directory='{csv_dir}'", f"directory='{rel_dir}'")
    tds_content = tds_content.replace(f'directory="{csv_dir}"', f'directory="{rel_dir}"')

    if filenames is None:
        filenames = [f for f in os.listdir(csv_dir) if f.lower().endswith(".csv")]

    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(os.path.basename(tds_path), tds_content)
        for fname in filenames:
            z.write(os.path.join(csv_dir, fname), f"{rel_dir}/{fname}")


def package_tds_only(tds_path, out_path):
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(tds_path, os.path.basename(tds_path))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tds", required=True)
    ap.add_argument("--hyper", help="Path to a .hyper extract this .tds references")
    ap.add_argument("--csv-dir", help="Directory of CSVs this .tds references (live-file mode)")
    ap.add_argument("-o", "--output", required=True)
    args = ap.parse_args()

    if args.hyper:
        package_with_hyper(args.tds, args.hyper, args.output)
        print(f"Wrote {args.output} (extract bundled inside -- this is the one file to hand someone)")
    elif args.csv_dir:
        package_with_csv_dir(args.tds, args.csv_dir, args.output)
        print(f"Wrote {args.output} (CSVs bundled inside -- this is the one file to hand someone)")
    else:
        package_tds_only(args.tds, args.output)
        print(f"Wrote {args.output} (live-db connection, nothing local to bundle -- "
              "Tableau will prompt for the DB password on open)")


if __name__ == "__main__":
    main()
