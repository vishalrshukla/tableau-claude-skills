# Best-fit chart rules

Implemented in `scripts/chart_rules.py`. Two analyses per KPI, plus the KPI card.

| Analysis | Best fit | Alternatives | Why |
|---|---|---|---|
| KPI card | big number (Text mark) | none | the value at a glance |
| Comparison across a dimension | **horizontal bar**, sorted high to low | column | bar length is the most accurate visual comparison of categories; horizontal keeps long names readable and the sorted order shows the ranking |
| Trend, additive KPI (total / count), grain **year or quarter** | **column** | line, area | a few discrete periods read best as one bar each; value labels are shown |
| Trend, additive KPI, grain **month, week or day** | **line** | column, area | many periods: the shape of the trend matters more than each bar |
| Trend, ratio or level KPI (rate, %, average) | **line** | column, area | direction and change matter; bars of a rate mislead the eye |

KPI shape comes from `analyze.kpi_shape` (see `kpi-detection.md`).

Deliberately not offered: pie and donut (angle is hard to compare), treemap, dual axes, maps, dashboards.
Each needs XML that has not been verified against a real Tableau workbook, and bars/lines answer the two
questions asked (compare, trend) more accurately anyway.

## How a comparison sheet is put together

- horizontal bar: dimension on Rows, KPI on Columns; column chart: swapped
- sorted descending by the KPI (`computed-sort`)
- value labels on
- optional **Top N** (`groupfilter` with `end="top"`): ranked by `SUM([field])` / `AVG([field])` for base and
  per-row measures, and by the KPI's own formula for an aggregate KPI. Both forms were opened in Tableau and
  rank correctly. The sheet title says "(Top N)".

## How a trend sheet is put together

The date is a **continuous truncated date** (`Year-Trunc`, `Quarter-Trunc`, `Month-Trunc`, `Week-Trunc`,
`Day-Trunc`), so periods are ordered in time and empty periods keep their place. A line, area or column mark is
chosen by the rules above. Several date fields, or several grains, each get their own sheet per KPI.

## Overriding

Per KPI, in the web page's drop-downs or in the selection file: `comparison_chart` (`bar` | `column`) and
`trend_chart` (`line` | `column` | `area`). Leave them null for the best fit.
