---
name: tableau-hyper-extract-builder
description: Builds a Tableau .tds (every table from tablelist.* joined per the ERD, connecting live to the database or CSV files -- no extract) plus a .tdsx packaging it, and a short build log -- from ERD.* (CSV/Excel/PDF/image), .env (files or database source, connection string supported), and tablelist.* (which tables to include). Use this when the user has (or mentions having) files named like ERD.*/tablelist.* alongside a .env, wants a Tableau data source (.tds/.tdsx) with proper joins across multiple tables, or wants a build log reporting which tables/relationships were used and any errors/warnings. For a request that also wants a real .hyper extract with data pulled out of the source, or KPI/calculated-field generation from a data dictionary, ask first -- those are separate, currently-secondary capabilities in this skill (see "Other capabilities" below), not the default path.
---

# Tableau Hyper Extract Builder

**Current primary workflow: a live-connection `.tds` with proper joins,
packaged as a `.tdsx`, plus a short log -- no `.hyper` extract.** Three
inputs (`ERD.*`, `.env`, `tablelist.*`) in; `.tds` + `.tdsx` + log out.

```
python scripts/build_live_tds.py --folder <path> [--erd-json erd.json] [-o output.tds]
```

This connects straight to the database (or to CSV files) and lets Tableau
query live -- there's no extraction step, so no `.hyper` is produced at all.
Every table from `tablelist.*` is introspected (columns only, zero rows
pulled) and joined into one `<relation type='join'>` tree per the ERD's
relationships, exactly like a user manually joining tables in Tableau
Desktop would. `.tdsx` packages the result: for a database source that's
just the `.tds` itself (nothing local to bundle -- Tableau prompts for the
password on open, never embedded anywhere); for a files source it's the
`.tds` plus the referenced CSVs.

## Why live connection, not a .hyper extract

This wasn't always the design -- earlier iterations built a `.hyper` extract
with the ERD's joins baked into a `.tds` on top (first as plain join XML,
then with `ASSUMED PRIMARY KEY`/`FOREIGN KEY` constraints embedded in the
`.hyper` to fix a persistent Tableau "invalid join" alert -- see
`references/tds-xml-format.md` for that full debugging history). The scope
was then deliberately narrowed: no `.hyper`, no KPI/calculated fields, just
tables joined correctly in a `.tds`. A live connection is also a lower-risk
way to get there -- it's a long-standing, well-documented TDS pattern with
no join-to-relationship migration step involved at all (Tableau just
connects live and runs the join tree as a query), unlike the Hyper-extract
path that caused that whole saga. `scripts/build_tds.py`'s live modes are
adapted from the older `tableau-datasource-builder` skill's proven
`mode_live_db`/`mode_live_file`, not invented from scratch.

## The three inputs

Point the build at a folder containing:

1. **`ERD.*`** -- CSV/Excel (parsed by script) or PDF/image (read visually
   by you, hand-authored into `erd.json`). Required for 2+ tables (not
   needed for a single-table build). See `references/erd-format.md`.
2. **`.env`** -- `SOURCE_TYPE=files` (+ `FILES_DIR`) or a database
   (`DB_TYPE` + connection string or individual fields, `DB_SCHEMA` if the
   tables aren't in the default schema). Required. See
   `references/env-format.md` -- **never write a real credential into this
   skill's own `assets/env.template`, and never copy a real project `.env`
   into the skill folder itself.**
3. **`tablelist.*`** -- CSV/Excel/txt, which tables go into the `.tds`.
   Required. See `references/table-list-format.md`.

`data_dictionary.*` isn't part of this workflow -- see "Other capabilities"
below.

## Workflow

### 1. Confirm the input folder and what's in it

If the user hasn't pointed you at a folder, ask. `tablelist.*` and `.env`
are always required; `ERD.*` is required once there's more than one table.
Don't guess a subset of tables -- ask if something load-bearing is missing.

### 2. Handle a PDF/image ERD, if there is one

`build_live_tds.py` will refuse to parse `ERD.pdf`/`.png`/`.jpg`/`.jpeg`
itself and tell you so -- that's expected, not a bug. Open it with `Read`,
transcribe the relationships into `erd.json` per `references/erd-format.md`,
and pass `--erd-json erd.json` on the real run.

### 3. Run the build

```
python scripts/build_live_tds.py --folder <path> [--erd-json erd.json]
```
Auto-discovers `ERD.*`/`.env`/`tablelist.*` by name in `--folder` (pass
explicit `--erd`/`--table-list`/`--env` if discovery is ambiguous -- it'll
say so rather than guess). Writes `<folder-name>.tds`, `<folder-name>.tdsx`,
and `<folder-name>.log.txt` into that folder unless `--output` says
otherwise. A table that can't be introspected (missing, no permission, etc.)
is skipped with a warning in the log rather than failing the whole build --
the join tree is still attempted over whatever tables succeeded.

Before running against a **live database**, a quick connectivity/table check
is worth doing rather than finding out from a failed run:
```
python scripts/db_connect.py <env-file> --list-tables
```

### 4. Read the log before handing anything off

It's short by design (no data was pulled, so there are no row counts to
report) -- it lists the tables requested, the ERD relationships used to
build the join tree, which tables actually made it into the `.tds`, and any
warnings/errors. Surface warnings to the user explicitly: a skipped table
means the `.tds` doesn't have everything that was asked for.

### 5. Hand off the result

Present the `.tdsx` as the main deliverable (open this in Tableau) alongside
the log. The loose `.tds` is also there if the user specifically wants the
connection definition on its own.

## Other capabilities (secondary, not the default path)

This skill also still contains a full `.hyper`-extract pipeline from an
earlier iteration -- `run_build.py` (real data pulled out and written to a
`.hyper`, `ASSUMED PRIMARY KEY`/`FOREIGN KEY` constraints embedded via
`key_constraints.py`, derived/calculated columns via
`apply_derived_columns.py` and `data_dictionary.*`, a full record-count/
warning/error log via `build_log.py`). It's tested and working, but isn't
what gets used by default anymore -- **ask the user before reaching for it**
if a request seems to want real extracted data rather than just a joined
live connection. `denormalize.py` (merge multiple tables into one flat
table) is also still there but unused by either path; see
`references/tds-xml-format.md` for why it was tried and set aside.

## Scripts

- `build_live_tds.py` -- **primary entry point.** Orchestrates
  `.env`/`tablelist.*`/`ERD.*` -> live `.tds` -> `.tdsx`, with its own short log.
- `build_tds.py` -- generates the `.tds`. `mode_live_db`/`mode_live_file` are
  the live-connection modes `build_live_tds.py` uses; `build_tds()` (extract
  mode, pointing at a `.hyper`) is used by the secondary `run_build.py` path.
  `build_join_tree()`/`dedupe_columns()`/`column_tags()` are shared by all
  modes -- deduping column names that repeat across joined tables (common
  for foreign keys) is what fixed a real "invalid join" bug once already.
- `build_tdsx.py` -- packages a `.tds` (`package_tds_only` for live-db,
  `package_with_csv_dir` for live-file, `package_with_hyper` for the
  secondary extract path).
- `parse_erd.py`, `parse_table_list.py` -- parse ERD.*/tablelist.* (flexible
  header aliases, see the matching `references/*.md`).
- `load_source.py` -- resolves `.env` into a files/database config.
- `db_connect.py` -- database connections, driver install, connectivity/
  table-listing checks.
- `run_build.py`, `build_hyper.py`, `key_constraints.py`, `erd_utils.py`,
  `apply_derived_columns.py`, `parse_data_dictionary.py`, `denormalize.py`,
  `build_log.py` -- the secondary `.hyper`-extract pipeline (see "Other
  capabilities" above).

Every script also has a standalone CLI (`--help` on any of them) for
debugging a single step without running the full pipeline.
