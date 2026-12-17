# ERD.* format

`ERD.*` describes how tables join. A `.hyper` extract itself carries no join
metadata (each table lands as its own table in the `Extract` schema; how
they relate is decided when someone opens the file in Tableau) -- so the
ERD's job here is narrower than in a tool that also builds `.tds` files: it
cross-checks `tablelist.*` and gets documented in the build log, not used to
alter how the extract is built. Skip it entirely for a single-table build.
If it's genuinely missing for a multi-table build, the build still runs --
the log just notes that relationships are undocumented.

## Structured formats: .csv / .xlsx / .xls

Parsed by `scripts/parse_erd.py`, one row per join. Header names are matched
loosely (case/space/underscore insensitive) against these aliases:

| Canonical | Recognized header aliases |
|---|---|
| from_table | from_table, table_from, table1, parent_table, left_table, table_a |
| from_column | from_column, column_from, column1, parent_column, parent_key, left_column, column_a, field_a, field1 |
| to_table | to_table, table_to, table2, child_table, right_table, table_b |
| to_column | to_column, column_to, column2, child_column, child_key, right_column, column_b, field_b, field2 |
| join_type | join_type, join, jointype, type (values: inner/left/right/full; defaults to inner) |
| cardinality | cardinality, relationship_type, rel_type, relationship (optional, carried through for documentation only) |
| description | description, desc, notes, comment (optional, carried through into the log) |

Example:
```csv
from_table,from_column,to_table,to_column,join_type,description
orders,customer_id,customers,id,inner,Each order belongs to one customer
orders,product_id,products,id,left,Order lines reference a product
```

Every table mentioned in `tablelist.*` should be reachable via at least one
relationship row for the ERD-vs-table-list check to pass cleanly; if one
isn't, the build still proceeds but the log flags it as a warning (could be
a genuinely standalone table, or a naming mismatch worth double-checking).

**If your ERD file doesn't match any of these headers**, don't reformat it --
either add the real header names to the `ALIASES` dict at the top of
`parse_erd.py`, or ask whoever provided it what each column means if it's
genuinely ambiguous.

## Visual formats: .pdf / .png / .jpg / .jpeg

These aren't parsed by a script at all -- an ERD diagram (boxes, lines,
crow's-foot notation) is inherently visual, and a bespoke OCR/CV parser for
arbitrary diagram styles would be far less reliable than just looking at it.
Instead: open the file with the `Read` tool (it renders PDFs and images
directly), transcribe the relationships you see into the same JSON shape
`parse_erd.py` produces --

```json
{
  "tables": ["orders", "customers", "products"],
  "relationships": [
    {"from_table": "orders", "from_column": "customer_id",
     "to_table": "customers", "to_column": "id",
     "join_type": "inner", "cardinality": null, "description": null}
  ]
}
```

-- save it as `erd.json`, and run `run_build.py --erd-json erd.json`. If a
relationship or column is genuinely illegible or ambiguous in the diagram,
say so rather than guessing; it's fine to leave `join_type` as `"inner"` when
the diagram doesn't specify one.
