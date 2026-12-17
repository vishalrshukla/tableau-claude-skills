# KPI input and intermediate file formats

## KPI dictionary (CSV or Excel) — read by `parse_kpis.py`

One row per KPI. Headers are matched by common names, ignoring case, spaces
and punctuation. A header row is found automatically in the first 15 rows
(so title rows above it are fine), and in Excel the first sheet that looks
like a KPI list is used (sheets with "kpi" in the name are tried first; force
one with `--sheet`).

| Field | Recognized headers | Notes |
|---|---|---|
| id | KPI ID, ID, KPI Code, Code, Metric ID, Req ID | optional; used as the stable key |
| name | KPI, KPI Name, Name, Metric, Metric Name, Measure, Calculated Field | **required**; becomes the field's caption in Tableau |
| formula_raw | Formula / Logic, Formula, Logic, Calculation, Expression, Business Rule | SQL-style or Tableau-style |
| tableau_formula | Tableau Formula, Tableau Calculation | used as-is (still validated); wins over formula_raw |
| definition | Definition, Description, Business Definition, Purpose | documentation only |
| required_fields | Required Fields, Fields, Source Fields, Inputs, Dependencies | comma/semicolon separated; helps tell a missing column from free text |
| grain | Grain, Granularity, Level | documentation only |
| source_ref | Section, BRD Section, Source | shown in the report |

A table needs a name column plus at least one of formula / Tableau formula /
definition to count as a KPI list.

If a real file uses other headers, add them to `KPI_HEADER_ALIASES` in
`scripts/kpi_common.py` rather than asking the user to reformat.

## kpis.json — the common intermediate format

Written by `parse_kpis.py`, or by you after reading a BRD:

```json
{"source": "BRD v3.docx", "kpis": [
  {"id": "K1", "name": "Stock Availability %",
   "formula_raw": null,
   "tableau_formula": "SUM([available_qty]) / (SUM([available_qty]) + SUM([blocked_qty])) * 100",
   "definition": "Share of on-hand stock that is available",
   "required_fields": ["available_qty", "blocked_qty"],
   "grain": "Snapshot", "source_ref": "BRD s2.1",
   "notes": ["free-text notes shown next to the field in the report"],
   "constants": [{"name": "Near Expiry Threshold (Days)", "value": 30, "datatype": "integer", "note": "assumed"}],
   "datatype": null}
]}
```

Only `name` and one of `formula_raw` / `tableau_formula` are needed to get a
calculated field. `datatype` overrides the inferred result type
(`integer`, `real`, `boolean`, `string`, `date`, `datetime`).

## overrides.json — fixes that survive re-parsing the source file

Keyed by KPI id (or name when there is no id). Every key is merged into that
KPI: `tableau_formula`, `formula_raw`, `datatype`, `constants` (appended),
`note` (appended to notes), and so on.

```json
{"INV013": {"tableau_formula": "SUM(IF [expiry_date] <= DATEADD('day', [Near Expiry Threshold (Days)], [as_of_date]) THEN [available_qty] * [standard_cost] END)",
            "constants": [{"name": "Near Expiry Threshold (Days)", "value": 30, "datatype": "integer"}],
            "note": "N not given in the dictionary; 30 assumed"}}
```

Use this for KPIs that come out `needs_review`; keep the original dictionary
file untouched. In a formula, `[KPI Name]` or a bare KPI id refers to another
KPI; the script swaps in Tableau's internal name.

## calcs.json — output of `translate_kpis.py`

`{"source": ..., "calcs": [...]}` where each entry has `kind` (`kpi` or
`constant`), `id`, `name`, `internal_name` (stable `Calculation_<16 digits>`
derived from the id), `status` (`ok` / `needs_review` / `blocked`),
`formula`, `datatype`, `role`, `type`, `agg` (`agg`, `lod` or `row`),
`notes`, `errors`, `missing_fields`, and `suggestions` (possible KPI
references for free-text logic). `inject_calcs.py` adds the `ok` entries.

Constants appear only when an `ok` KPI references them.

## BRD files — read by `extract_brd.py`

| Type | How it is read |
|---|---|
| .docx | headings, paragraphs, bullets and tables, in order (standard library only) |
| .pdf | text per page via `pypdf` (installed on first use); scanned PDFs need OCR first |
| .md / .txt | headings, bullets, paragraphs |
| .xlsx / .csv | every sheet as a table |
| .doc | not supported; save as .docx |

Output is a Markdown dump. Any table with a name column plus formula/definition
column is also written to `kpis_candidates.json`. KPIs in bullets or prose are
not guessed by the script; they are found by reading the dump.
