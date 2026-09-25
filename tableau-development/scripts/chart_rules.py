"""Best-fit chart rules. Kept in one small file so the reasoning is easy to read and to change.

Two questions are answered per KPI:
  comparison  - how should this KPI be compared across the members of a dimension?
  trend       - how should this KPI be shown over time, at a given date grain?
The rules depend on the KPI's *shape* (see analyze.kpi_shape):
  additive - totals and counts (SUM of quantity, COUNTD of items)
  ratio    - rates, percentages, shares, ratios of two aggregates
  level    - averages / unit values (average cost, average lead time)
"""
import sys

sys.dont_write_bytecode = True

CHART_TYPES = {
    "text":   {"label": "KPI card",              "mark": "Text"},
    "bar":    {"label": "Horizontal bar",        "mark": "Bar"},
    "column": {"label": "Column (vertical bar)", "mark": "Bar"},
    "line":   {"label": "Line",                  "mark": "Line"},
    "area":   {"label": "Area",                  "mark": "Area"},
}

# grain -> (Tableau derivation, instance-name prefix, label)
GRAINS = {
    "year":    ("Year-Trunc",    "tyr", "Year"),
    "quarter": ("Quarter-Trunc", "tqr", "Quarter"),
    "month":   ("Month-Trunc",   "tmn", "Month"),
    "week":    ("Week-Trunc",    "twk", "Week"),
    "day":     ("Day-Trunc",     "tdy", "Day"),
}
DEFAULT_GRAIN = "month"

COMPARISON_OPTIONS = ["bar", "column"]
TREND_OPTIONS = ["line", "column", "area"]


def comparison_choice(kpi_shape):
    return {
        "best": "bar",
        "options": COMPARISON_OPTIONS,
        "why": ("Bars show value as length, the most accurate way to compare categories. Horizontal and sorted "
                "high to low keeps long labels readable and makes the ranking obvious."),
    }


def trend_choice(kpi_shape, grain):
    """Best chart for a KPI over time at `grain`."""
    if kpi_shape in ("ratio", "level"):
        best = "line"
        why = "Rates, percentages and averages are read by their direction and change, which a line shows best."
    elif grain in ("year", "quarter"):
        best = "column"
        why = "A total or count over a few discrete periods reads best as columns, one per period."
    else:
        best = "line"
        why = ("A total or count over many periods reads best as a line, so the trend stands out "
               "rather than each individual bar.")
    return {"best": best, "options": [best] + [o for o in TREND_OPTIONS if o != best], "why": why}


def trend_by_grain(kpi_shape):
    return {g: trend_choice(kpi_shape, g) for g in GRAINS}
