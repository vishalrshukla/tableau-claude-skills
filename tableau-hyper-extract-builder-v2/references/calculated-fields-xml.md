# Calculated fields in the .tds

`inject_calcs.py` adds one `<column>` per calculated field, using the same
shape Tableau writes itself (compare any sample under
`C:\Program Files\Tableau\Tableau <version>\defaults\Datasources\*.tds`):

```xml
<column caption="Inventory Value" datatype="real" default-format="n#,##0.00"
        name="[Calculation_0831013145012043]" role="measure" type="quantitative">
  <calculation class='tableau' formula="SUM([available_qty] * [standard_cost])" scope-isolation='false' />
</column>
```

- `caption` is what users see; `name` is the internal name other formulas
  refer to. Internal names are derived from the KPI id, so re-running gives the
  same names and workbooks built on the data source keep working.
- Aggregate, `FIXED` LOD and row-level formulas are all stored this way.
- Elements are inserted after the last existing `<column>`. Everything else
  in the file is left exactly as it was, and the input file is never edited.
- A "constant" (for example a 30-day threshold) is a calculated field whose
  formula is just the value.

Not generated: KPI folders, field descriptions and parameters. Folders in
current Tableau files are tied to document-format flags this skill does not
write; the placement of a description element could not be confirmed against
Tableau's own sample files; and parameters are workbook-level in Tableau. The
KPI definitions are kept in the report instead.

## Checks before injection (in `translate_kpis.py`)

Every formula is parsed; each field must exist in the data source; function
names must be Tableau functions; and no raw field may sit outside an
aggregate in a formula that aggregates. Formulas that fail are not injected.
This is a structural check, not Tableau's own compiler: after building, open
the data source in Tableau Desktop and look for calculated fields marked with
a red exclamation icon.

`preview_kpis.py` evaluates the formulas against the `.hyper` extract in
Hyper's SQL, so numbers can be compared with a known figure. It handles
aggregates, row-level fields and top-level `FIXED` LODs; anything else is
reported as n/a.
