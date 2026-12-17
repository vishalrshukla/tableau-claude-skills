# .env format

One `.env` file per data source, read by `scripts/load_source.py`. It covers
two source types, selected by `SOURCE_TYPE`.

## Naming the output

```
DATA_SOURCE_NAME=My Data Source
```
Optional, and independent of `SOURCE_TYPE` -- if set, it becomes the base
name of the output `.hyper` file (and its matching `.log.txt`), e.g.
`My Data Source.hyper`. Characters a filename can't hold are replaced with
`_`; everything else, including spaces, is kept as given. Without it, the
output is named after the input folder. An explicit `--output` on the
command line still wins over either.

## Files

```
SOURCE_TYPE=files
FILES_DIR=/absolute/path/to/your/data/files   # optional
```

`FILES_DIR` is where the actual table data lives (CSV/Excel/JSON files named
after the tables in `tablelist.*`, or pointed to directly via that file's
optional `file`/`sheet` columns -- see `references/table-list-format.md`).
If omitted, it defaults to the same folder as `ERD.*`/`.env`/`tablelist.*`.

## Database

```
DB_TYPE=postgres|oracle|sqlserver
DB_HOST=your-host
DB_PORT=5432
DB_NAME=your-database
DB_USER=your-username
DB_PASSWORD=your-password
```
Oracle needs `DB_SERVICE_NAME` (or `DB_SID`) instead of `DB_NAME`. SQL Server
accepts two optional extras: `DB_ODBC_DRIVER` (default `{ODBC Driver 18 for
SQL Server}`) and `DB_TRUST_SERVER_CERT` (default `yes`).

Optional `DB_SCHEMA` qualifies the default per-table query
(`SELECT * FROM <schema>.<table>` instead of bare `<table>`) whenever
`tablelist.*` doesn't give that table its own `query` override. Needed
whenever the tables aren't in the connection's default schema (Postgres
`public`, unless `search_path` says otherwise) -- a real, common setup, not
an edge case.

**Or**, a single connection string instead of the individual fields:
```
DB_CONNECTION_STRING=postgresql://your-username:your-password@your-host:5432/your-database
```
Individual `DB_*` fields, if also present, override whatever the connection
string set -- useful for e.g. swapping just the password without touching
the rest. `DATABASE_URL`, `DB_URL`, `CONNECTION_STRING`, and
`SUPABASE_DB_URL` are all accepted as alternative names for this key (common
names other tools already use, so an existing `.env` usually doesn't need to
be reformatted).

## SOURCE_TYPE and DB_TYPE are both optional, within limits

`SOURCE_TYPE` is inferred when omitted: if any DB-related key (`DB_TYPE`,
`DB_HOST`, `DB_CONNECTION_STRING`, etc.) is present, it's `database`;
otherwise it's `files`. `DB_TYPE` is inferred from a connection string's URI
scheme, but only for Postgres (`postgres://`/`postgresql://`) -- Oracle and
SQL Server have no equally standard scheme, so a connection string for those
still needs an explicit `DB_TYPE` alongside it. When in doubt, just set both
explicitly; inference exists so an `.env` someone already has (e.g. a bare
`DATABASE_URL=postgresql://...` line) works without editing, not to make
setting them explicitly ever wrong.

## How the password is used vs. how it's handled

`DB_PASSWORD` (or the password embedded in a connection string) is read
locally, only when pulling data into the `.hyper` extract. **It is never
written to any output file** -- not the `.hyper`, not the build log. The log
masks it if it ever needs to describe the source at all (see
`load_source.describe()`).

**Never commit a real `.env` to version control, and never let it end up
inside this skill folder itself** (e.g. if you copy this skill to another
machine) -- `assets/env.template` ships with placeholder values only for
exactly this reason. Keep your real `.env` in your project's data folder,
alongside `ERD.*`/`tablelist.*`/`data_dictionary.*`, not inside
`.claude/skills/`.
