# .tds/.tdsx generation notes

**Current status: the primary path (`build_live_tds.py`) uses
`mode_live_db`/`mode_live_file` -- live connections, no `.hyper` at all.**
Scope was narrowed after the `.hyper`-extract + `ASSUMED` key-constraint
approach below (still present, still working, used by the secondary
`run_build.py` path) got the join problem solved: no `.hyper`, no KPI/
calculated fields, just tables joined correctly in a `.tds`. A live
connection sidesteps the whole class of problem this file documents below --
there's no `.hyper` for a join to be migrated against, so there's no
migration step to go wrong. `mode_live_db`/`mode_live_file` are adapted from
the older `tableau-datasource-builder` skill's proven implementation, not
invented from scratch; `build_join_tree()`/`dedupe_columns()`/
`column_tags()` are shared unchanged with the extract-mode path below.

**Root cause found (2026-09-23):** a required `<cols>` section, inside
`<connection>` right after the `<relation>` tree, was missing entirely.
Every field in a joined data source needs an explicit
`<map key='[field_name]' value='[SourceTable].[PhysicalColumnName]' />`
entry -- confirmed against a real, working Tableau-generated `.tds`
(`Amsterdam/tableau-desktop-repository`'s `City.tds` on GitHub, fetched and
read directly rather than guessed). Without it, `dedupe_columns()`'s
renamed fields (e.g. `warehouse_id_warehouse`, since real schemas commonly
repeat a column name like `warehouse_id` across multiple tables) had no way
for Tableau to resolve them back to their real physical column -- that's
what surfaced as the data-pane's red "!" resolution error on exactly the
renamed field, and nothing else. `dedupe_columns()`, `column_tags()`, and a
new `cols_section()` in `scripts/build_tds.py` now handle this for every
mode (`build_tds()`, `mode_live_db()`, `mode_live_file()`).

**Residual, accepted limitation:** even with `<cols>` correctly populated
and the data confirmed correct in actual use (dragging fields from the
"missing" tables onto a real worksheet works), Tableau's data source page
still shows an "invalid join"/migration alert for a deeply-nested (6-join,
7-table) classic join tree, and the physical-layer diagram only renders
part of it visually. This appears to be a heuristic/legacy-migration
limitation of the classic join model itself (auto-converting to Tableau's
newer relationships model), not a functional defect -- the user confirmed
this is acceptable rather than pursuing a rewrite to Tableau's native
relationships XML (`<object-graph>`/`<relationship>`), which remains
unverified, higher-risk territory if ever revisited.

The rest of this file, including "What actually happened" further down,
documents the debugging history of the extract-mode path: the column-dedup
fix was necessary but not sufficient, a denormalize-into-one-table
workaround was tried and technically worked but was rejected (every table
from the table list must stay separate and be joined, not merged away), and
the fix that stuck (for that path) turned out to be embedding real key
constraints into the `.hyper`, not anything about the join XML generation
itself. Worth reading before extending either path again, so the same dead
ends aren't re-explored.

`build_tds.py` generates the classic "federated connection + nested
`<relation type='join'>`" style XML (not Tableau's newer relationship
object-graph model) -- simpler to generate correctly for an arbitrary number
of tables. When Tableau opens it, it auto-migrates this into its logical/
physical table model, generally as a single logical table made of all the
joined physical tables (since the classic join model doesn't have a concept
of separate related logical tables -- it's just one flattened join result).

## Duplicate column names across joined tables

A classic multi-table join exposes one flat column namespace at the
datasource level. Real schemas routinely repeat a column name across
several tables -- every foreign key does, by definition (e.g. `warehouse_id`
living on `warehouse` itself, on `bin_master`, and on `inventory_balance`).

Left alone, that produces multiple `<column name='[warehouse_id]'>` tags
with the same `name` attribute. **Tableau does not resolve this itself** --
it opens the file, auto-migrates the join into a logical table, and reports
"this table has an invalid join" as an alert, with no data preview. This
was found the hard way: the synthetic test fixture used during development
only had two tables with no incidentally-shared non-key column names, so it
never exercised this path -- it only surfaced against a real 7-table schema
where nearly every foreign key column repeats across 2-3 tables.

The fix, in `build_tds.py`'s `dedupe_columns()`: walk the columns in table
order, keep the first occurrence of a name as-is, and suffix every later
occurrence with its table name on both the internal `name`
(`warehouse_id_inventory_balance`) and the display `caption`
(`warehouse_id (inventory_balance)`). Every `<column>` tag ends up with a
unique `name`, and `run_build.py`'s `build_tds_and_tdsx()` step is the only
caller -- if you're invoking `build_tds.build_tds()` directly for debugging,
know that a `KeyError`-free run doesn't guarantee a collision-free one;
check the log or the column list's `name`s for `_<table>` suffixes to see
what got renamed.

## Connection classes and known limitations

This skill only ever builds a `.tds` in "extract" mode (pointing at a
`.hyper` this same run just built) -- no live-file or live-db `.tds` modes,
since the whole point of this skill is producing a real extract with derived
columns applied first. `<connection class='hyper' dbname='...' filename='...'>`
is the only connection class used; no connection class ever gets a
`password` attribute.

## Datatypes

`<column datatype='...'>` uses Tableau's internal names, not SQL names:
`string`, `integer`, `real`, `boolean`, `date`, `datetime`. `schema_utils.py`
maps pandas dtypes to these directly when the `.hyper` is built; `.schema.json`
carries that mapping through to `build_tds.py` so the `.tds`'s column
metadata matches the extract exactly.

## What actually happened (the full debugging history)

The column-dedup fix above was real and necessary -- duplicate `<column
name=...>` entries across joined tables is a genuine, confirmed bug, and the
fix is correct. But after shipping it, the exact same "invalid join" alert
Tableau showed before was still there on a fresh rebuild (ruled out being a
stale/cached file -- confirmed by deleting every output and rebuilding from
scratch). Further checks also came back clean: the generated XML parses as
well-formed, every table declared as a join leaf is referenced in a join
expression and vice versa (no orphans), and every join-key column has the
exact same Hyper type (`TEXT`) and nullability on both sides of every join
(ruling out the one documented cause Tableau's own troubleshooting docs
mention, a join-key type mismatch). Attempting to instead generate Tableau's
newer native relationships XML (`<object-graph>`/`<relationship>`/
`first-end-point`/`second-end-point`) was considered, but no verified,
concrete real-world example of that schema could be found to check the
implementation against -- writing it from uncertain memory risked shipping
a third broken file.

Denormalizing multiple tables into one flat table in pandas (see
`scripts/denormalize.py`) was tried next, and it genuinely worked -- a
single table has no join/relationship XML left for Tableau to misinterpret.
But it was explicitly rejected: the actual requirement is every table from
`tablelist.*`, kept separate, joined per the ERD -- not merged away.

The fix that stuck: research turned up that Hyper's SQL supports
`ASSUMED PRIMARY KEY (col)` / `ASSUMED FOREIGN KEY (col) REFERENCES
schema.table(col)` -- real constraint declarations, stored as metadata but
not enforced on insert (confirmed empirically against the installed engine
-- see `scripts/key_constraints.py`) -- and that Tableau Server/Desktop
2021.4+ builds a data source's relationships directly from foreign keys
declared in a `.hyper` file. The original `.hyper` tables had *no* key
metadata at all, so Tableau's join-to-relationship migration most likely had
nothing to validate a join's cardinality against -- almost certainly the
real root cause of "invalid join," even though the join XML itself was
correct by every other check available. Embedding those constraints (raw
SQL `CREATE TABLE`, since the typed catalog API can't express them; tables
created in dependency order since a referenced table must exist first; the
primary-key column marked `NOT NULL` identically in both the raw SQL and the
`Inserter`'s `TableDefinition`, since a mismatch there breaks Hyper's insert
protocol with an opaque "unexpected end-of-file" error) and regenerating the
same classic-join `.tds` on top resolved it.
