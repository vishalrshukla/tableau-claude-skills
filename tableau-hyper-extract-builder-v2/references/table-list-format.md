# tablelist.* format

`tablelist.*` says which tables go into the extract. Parsed by
`scripts/parse_table_list.py`.

## .txt

One table name per line. Blank lines and lines starting with `#` are
ignored.
```
orders
customers
products
# staging tables intentionally excluded
```

## .csv / .xlsx

An alias-matched name column (`table`, `table_name`, `tables`, `tablename`),
plus optional override columns:

| Column | Aliases | Used when source is | Meaning |
|---|---|---|---|
| file | file, filename, source_file, source | files | Which file this table's data comes from, if it doesn't match the default `<FILES_DIR>/<table_name>.<ext>` convention. Relative paths resolve against `FILES_DIR`. |
| sheet | sheet, sheet_name, tab | files (Excel) | Which sheet, for a multi-sheet workbook. |
| query | query, sql, custom_query | database | A custom query for this table, instead of the default `SELECT * FROM <table_name>`. |

Example:
```csv
table,file,sheet
orders,,
customers,legacy_customers.xlsx,Active Customers
products,,
```
Here `orders` and `products` use the default `<FILES_DIR>/orders.csv` /
`<FILES_DIR>/products.csv` convention (whichever extension actually exists,
tried in order csv/xlsx/xls/json); `customers` overrides both the file and
the sheet.

A table listed here that has no matching file (default or overridden) and no
matching database table becomes a per-table **error** in the build log --
the rest of the tables still build.
