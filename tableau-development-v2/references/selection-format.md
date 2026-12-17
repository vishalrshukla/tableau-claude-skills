# Selection formats

All three routes resolve to the same plan (`scripts/selection.py`).

## 1. `kpi_selection.json` (downloaded from the web page)

```json
{
  "schema": "tableau-development/selection/v1",
  "datasource": "Inventory_KPIs",
  "fingerprint": "2a2f81c1ad46e25e",
  "kpis": [
    {"id": "INV001", "card": false, "comparison": true, "trend": true,
     "comparison_chart": null, "trend_chart": null},
    {"id": "INV006", "card": true, "comparison": true, "trend": true,
     "comparison_chart": "column", "trend_chart": "area"}
  ],
  "dimensions": [{"field": "[category_name]", "top_n": null}, {"field": "[warehouse_id]", "top_n": 10}],
  "trends": [{"field": "[as_of_date]", "grain": "quarter"}]
}
```

- `fingerprint` ties the selection to the data source version; a mismatch is refused, because KPI ids may differ.
- `card` / `comparison` / `trend` switch each analysis on or off per KPI (default true).
- `comparison_chart`: `bar` | `column`. `trend_chart`: `line` | `column` | `area`. `null` = best fit.
- `top_n`: number of members to keep, or `null` for all. Omitted = the catalog's suggestion.
- `grain`: `year` | `quarter` | `month` | `week` | `day`.
- Fields are matched loosely by name (`[category_name]`, `category_name`, `Category Name`).

## 2. The Markdown catalog with boxes ticked

Every selectable line ends with a marker comment (`<!-- kpi:ID -->`, `<!-- dim:[field] -->`,
`<!-- date:[field] -->`, `<!-- analysis:card|comparison|trend -->`). Ticking is changing `[ ]` to `[x]`; the
markers are what the parser reads, so do not delete them. The grain is the backticked word on the
`Trend grain` line. In the Markdown route, analyses (card / comparison / trend) apply to all selected KPIs, and
Top N and chart types are the defaults.

## 3. Command line / chat

```
--kpis INV001,INV006        (or: all)
--dimensions category_name,warehouse_id     (or: recommended | all)
--trend as_of_date:month    (repeatable; or: recommended)
--no-card  --no-comparison  --no-trend
```

## Result

`resolve_plan` returns the KPI entries (with per-KPI switches and chart overrides), the dimensions (with Top N),
and the trends (date + grain), plus warnings such as "comparison requested but no dimension selected". Errors
(unknown id, stale fingerprint, bad grain) list the valid choices.
