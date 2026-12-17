#!/usr/bin/env python3
"""
Add calculated fields (from translate_kpis.py's calcs.json) to a .tds.

The input .tds is never modified: a new file is written with the calculated
<column> elements inserted after the last existing <column>, and everything
else left byte-for-byte as it was. Package the result with build_tdsx.py as
usual.

Usage:
    python inject_calcs.py --tds base.tds --calcs calcs.json -o with_kpis.tds
"""
import argparse
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from xml.sax.saxutils import quoteattr

_COLUMN_END = re.compile(r"<column(?=[\s/>])[^>]*?/>|</column>", re.S)


def calc_column_xml(c, nl):
    attrs = [("caption", c["name"]), ("datatype", c["datatype"])]
    if c.get("default_format"):
        attrs.append(("default-format", c["default_format"]))
    attrs += [("name", f"[{c['internal_name']}]"), ("role", c["role"]), ("type", c["type"])]
    head = " ".join(f"{k}={quoteattr(v)}" for k, v in attrs)
    return (f"  <column {head}>{nl}"
            f"    <calculation class='tableau' formula={quoteattr(c['formula'])} scope-isolation='false' />{nl}"
            f"  </column>")


def inject(tds_text, calcs):
    root = ET.fromstring(tds_text.encode("utf-8"))
    existing = {col.get("name") for col in root.findall("column")}
    existing_captions = {(col.get("caption") or col.get("name", "").strip("[]")).lower() for col in root.findall("column")}
    for c in calcs:
        if f"[{c['internal_name']}]" in existing or c["name"].lower() in existing_captions:
            raise SystemExit(f"'{c['name']}' already exists in the .tds. Start from the base .tds "
                             f"(the one build_tds.py wrote), not one that already has KPIs added.")

    names = [col.get("name") for col in root.findall("column")]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        print(f"note: the .tds declares these column names more than once (one per joined table): "
              f"{', '.join(dupes)}. They are left as-is; KPI formulas that use them resolve to the first table.",
              file=sys.stderr)

    nl = "\r\n" if "\r\n" in tds_text else "\n"
    block = nl.join(calc_column_xml(c, nl) for c in calcs)
    columns = list(_COLUMN_END.finditer(tds_text))
    aliases = re.search(r"<aliases\b[^>]*?/>", tds_text)
    if columns:
        pos, insert = columns[-1].end(), nl + block
    elif aliases:
        pos, insert = aliases.end(), nl + block
    else:
        pos, insert = tds_text.rindex("</datasource>"), block + nl
    return tds_text[:pos] + insert + tds_text[pos:]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tds", required=True)
    ap.add_argument("--calcs", required=True, help="calcs.json from translate_kpis.py")
    ap.add_argument("-o", "--output", required=True)
    args = ap.parse_args()
    if os.path.abspath(args.tds) == os.path.abspath(args.output):
        raise SystemExit("Output must be a different file from the input .tds")

    with open(args.calcs, encoding="utf-8") as f:
        calcs = [c for c in json.load(f)["calcs"] if c["status"] == "ok"]
    if not calcs:
        raise SystemExit("No KPIs with status 'ok' in calcs.json - nothing to add.")
    with open(args.tds, encoding="utf-8", newline="") as f:
        text = f.read()

    out = inject(text, calcs)
    ET.fromstring(out.encode("utf-8"))  # must still be well-formed
    with open(args.output, "w", encoding="utf-8", newline="") as f:
        f.write(out)
    n_kpi = sum(1 for c in calcs if c["kind"] == "kpi")
    print(f"Wrote {args.output} (+{n_kpi} KPI calculated fields, +{len(calcs) - n_kpi} constant field(s))")


if __name__ == "__main__":
    main()
