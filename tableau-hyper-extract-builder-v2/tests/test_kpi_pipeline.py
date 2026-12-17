"""
Offline tests for the v2 KPI scripts (no database, no Tableau needed).

    python -m unittest discover -s tests            (from the skill folder)
"""
import json
import os
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from xml.sax.saxutils import escape

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)

import extract_brd  # noqa: E402
import inject_calcs  # noqa: E402
import kpi_lang as L  # noqa: E402
import parse_kpis  # noqa: E402
import translate_kpis as T  # noqa: E402
from kpi_common import Schema, detect_kpi_table  # noqa: E402


def make_schema():
    cols = {
        "inventory_balance": [("inventory_id", "string"), ("item_id", "string"), ("batch_id", "string"),
                              ("warehouse_id", "string"), ("bin_id", "string"), ("available_qty", "real"),
                              ("reserved_qty", "real"), ("blocked_qty", "real"), ("as_of_date", "date")],
        "item_master": [("item_id", "string"), ("category_id", "string"), ("standard_cost", "real"),
                        ("reorder_level", "real"), ("safety_stock", "real"), ("lead_time_days", "real")],
        "item_batch": [("batch_id", "string"), ("item_id", "string"), ("manufacture_date", "date"),
                       ("expiry_date", "date"), ("quality_status", "string")],
        "item_category": [("category_id", "string"), ("category_name", "string")],
    }
    with tempfile.NamedTemporaryFile("w", suffix=".schema.json", delete=False, encoding="utf-8") as f:
        json.dump({t: {"hyper_table_name": t, "columns": [
            {"name": n, "original_name": n, "tableau_datatype": d} for n, d in cs]} for t, cs in cols.items()}, f)
    try:
        return Schema.from_hyper_schema(f.name, ["inventory_balance", "item_master", "item_batch", "item_category"])
    finally:
        os.unlink(f.name)


def translate(kpis, schema=None, overrides=None, catalog=None):
    calcs, _ = T.run({"kpis": kpis}, schema or make_schema(), overrides, catalog)
    return {c["name"]: c for c in calcs if c["kind"] == "kpi"}


def kpi(name, raw=None, **kw):
    return {"id": kw.pop("id", None), "name": name, "formula_raw": raw, "tableau_formula": kw.pop("tf", None),
            "definition": kw.pop("definition", None), "required_fields": kw.pop("req", []), "grain": None, **kw}


class TranslateFormulas(unittest.TestCase):
    def check(self, raw, expected, **kw):
        out = translate([kpi("K", raw)])["K"]
        self.assertEqual(out["status"], "ok", out["errors"])
        self.assertEqual(out["formula"], expected)
        return out

    def test_simple_aggregates(self):
        self.check("SUM(available_qty)", "SUM([available_qty])")
        self.check("SUM(available_qty * standard_cost)", "SUM([available_qty] * [standard_cost])")
        self.check("SUM(reserved_qty)/SUM(available_qty)*100", "SUM([reserved_qty]) / SUM([available_qty]) * 100")

    def test_where_is_pushed_into_the_aggregate(self):
        self.check("COUNT(DISTINCT item_id) WHERE available_qty > 0", "COUNTD(IF [available_qty] > 0 THEN [item_id] END)")
        self.check("SUM(available_qty*standard_cost) where expiry_date < as_of_date",
                   "SUM(IF [expiry_date] < [as_of_date] THEN [available_qty] * [standard_cost] END)")

    def test_where_on_every_aggregate_of_a_ratio(self):
        self.check("SUM(blocked_qty)/SUM(available_qty) WHERE warehouse_id = 'WH01'",
                   "SUM(IF [warehouse_id] = 'WH01' THEN [blocked_qty] END) / "
                   "SUM(IF [warehouse_id] = 'WH01' THEN [available_qty] END)")

    def test_group_by_becomes_fixed_lod(self):
        out = self.check("SUM(available_qty*standard_cost) GROUP BY warehouse_id",
                         "{FIXED [warehouse_id] : SUM([available_qty] * [standard_cost])}")
        self.assertEqual(out["agg"], "lod")

    def test_date_arithmetic(self):
        self.check("as_of_date - manufacture_date", "DATEDIFF('day', [manufacture_date], [as_of_date])")
        self.check("expiry_date - 30", "DATEADD('day', -30, [expiry_date])")
        self.assertEqual(translate([kpi("K", "as_of_date - manufacture_date")])["K"]["datatype"], "integer")

    def test_sql_spellings(self):
        self.check("COUNT(*)", "SUM(1)")
        self.check("AVG(standard_cost)", "AVG([standard_cost])")
        self.check("COALESCE(SUM(available_qty), 0)", "IFNULL(SUM([available_qty]), 0)")
        self.check("SUM(CASE WHEN quality_status = 'HOLD' THEN available_qty ELSE 0 END)",
                   "SUM(IF [quality_status] = 'HOLD' THEN [available_qty] ELSE 0 END)")
        self.check("SUM(available_qty) WHERE quality_status IN ('HOLD', 'QUARANTINE')",
                   "SUM(IF [quality_status] IN ('HOLD', 'QUARANTINE') THEN [available_qty] END)")

    def test_tableau_syntax_is_accepted_as_is(self):
        f = "SUM(IF [available_qty] > [reorder_level] THEN [available_qty] END) / SUM([available_qty])"
        self.check(f, f)
        self.check("{FIXED [item_id] : SUM([available_qty])}", "{FIXED [item_id] : SUM([available_qty])}")

    def test_bracketed_names_match_case_and_spacing_loosely(self):
        self.check("SUM([Available Qty])", "SUM([available_qty])")

    def test_ambiguous_field_gets_a_note(self):
        out = self.check("COUNT(DISTINCT item_id)", "COUNTD([item_id])")
        self.assertTrue(any("inventory_balance" in n for n in out["notes"]))


class TranslateFailures(unittest.TestCase):
    def test_missing_field_is_blocked_with_a_catalog_hint(self):
        out = translate([kpi("K", "SUM(available_qty)/SUM(capacity_units)*100", req=["available_qty", "capacity_units"])],
                        catalog={"capacityunits": ["bin_master"]})["K"]
        self.assertEqual(out["status"], "blocked")
        self.assertEqual(out["missing_fields"], ["capacity_units"])
        self.assertIn("bin_master", out["errors"][0])

    def test_free_text_needs_review_and_suggests_kpis(self):
        kpis = [kpi("Reorder Breach SKU Count", "COUNT(DISTINCT item_id) WHERE available_qty < reorder_level", id="A1"),
                kpi("Inventory SKU Count", "COUNT(DISTINCT item_id) WHERE available_qty > 0", id="A2"),
                kpi("Reorder Breach %", "Reorder breach SKUs / stocked SKUs * 100", id="A3")]
        out = translate(kpis)["Reorder Breach %"]
        self.assertEqual(out["status"], "needs_review")
        self.assertIn("Reorder breach SKUs", out["suggestions"])
        self.assertTrue(out["suggestions"]["Reorder breach SKUs"][0].startswith("A1"))

    def test_mixing_aggregate_and_row_level_is_rejected(self):
        out = translate([kpi("K", "SUM(available_qty) / reorder_level")])["K"]
        self.assertEqual(out["status"], "needs_review")
        self.assertIn("outside an aggregate", out["errors"][0])

    def test_unknown_function_is_rejected(self):
        out = translate([kpi("K", "MAGIC(available_qty)")])["K"]
        self.assertEqual(out["status"], "needs_review")
        self.assertIn("MAGIC", out["errors"][0])

    def test_where_with_an_aggregate_needs_review(self):
        out = translate([kpi("K", "SUM(available_qty) WHERE SUM(reserved_qty) > 5")])["K"]
        self.assertEqual(out["status"], "needs_review")

    def test_missing_formula_needs_review(self):
        self.assertEqual(translate([kpi("K", None)])["K"]["status"], "needs_review")

    def test_group_by_without_aggregate_needs_review(self):
        self.assertEqual(translate([kpi("K", "available_qty GROUP BY warehouse_id")])["K"]["status"], "needs_review")


class KpiReferences(unittest.TestCase):
    def test_kpi_can_reference_another_by_id_or_name_and_gets_internal_name(self):
        out = translate([kpi("Base", "SUM(available_qty)", id="B1"),
                         kpi("Derived", "B1 / SUM(reserved_qty)", id="B2"),
                         kpi("Derived 2", "[Base] * 2", id="B3")])
        base = out["Base"]["internal_name"]
        self.assertEqual(out["Derived"]["formula"], f"[{base}] / SUM([reserved_qty])")
        self.assertEqual(out["Derived 2"]["formula"], f"[{base}] * 2")

    def test_reference_to_a_blocked_kpi_blocks_the_dependent(self):
        out = translate([kpi("Base", "SUM(no_such_field)", id="B1", req=["no_such_field"]),
                         kpi("Derived", "B1 * 2", id="B2")])
        self.assertEqual(out["Derived"]["status"], "blocked")

    def test_circular_reference_is_blocked_not_a_crash(self):
        out = translate([kpi("A", "B * 2", id="A"), kpi("B", "A * 2", id="B")])
        self.assertEqual({out["A"]["status"], out["B"]["status"]}, {"blocked"})

    def test_overrides_add_formula_and_constants_and_internal_names_are_stable(self):
        kpis = [kpi("Near Expiry", "SUM(available_qty) where expiry_date <= snapshot+N days", id="N1")]
        ov = {"N1": {"tableau_formula": "SUM(IF [expiry_date] <= DATEADD('day', [Threshold Days], [as_of_date]) THEN [available_qty] END)",
                     "constants": [{"name": "Threshold Days", "value": 30}], "note": "assumed 30"}}
        calcs, unmatched = T.run({"kpis": kpis}, make_schema(), ov)
        self.assertEqual(unmatched, [])
        k = next(c for c in calcs if c["kind"] == "kpi")
        const = next(c for c in calcs if c["kind"] == "constant")
        self.assertEqual(k["status"], "ok", k["errors"])
        self.assertIn(f"[{const['internal_name']}]", k["formula"])
        self.assertEqual((const["formula"], const["datatype"], const["role"]), ("30", "integer", "measure"))
        calcs2, _ = T.run({"kpis": [kpi("Near Expiry", "x", id="N1")]}, make_schema(), ov)
        self.assertEqual(next(c for c in calcs2 if c["kind"] == "kpi")["internal_name"], k["internal_name"])

    def test_unused_constants_are_not_emitted(self):
        kpis = [kpi("K", "SUM(available_qty)", id="K1", constants=[{"name": "Unused", "value": 1}])]
        calcs, _ = T.run({"kpis": kpis}, make_schema())
        self.assertEqual([c for c in calcs if c["kind"] == "constant"], [])

    def test_unmatched_override_is_reported(self):
        _, unmatched = T.run({"kpis": [kpi("K", "SUM(available_qty)", id="K1")]}, make_schema(), {"ZZZ": {"note": "x"}})
        self.assertEqual(unmatched, ["ZZZ"])


class InputReading(unittest.TestCase):
    def test_header_aliases(self):
        rows = [["Metric Name", "Calculation", "Description", "Fields", "Granularity"],
                ["Stock", "SUM(available_qty)", "Total stock", "available_qty; reserved_qty", "Snapshot"],
                [None, None, None, None, None],
                ["Value", "SUM(a*b)", "Value", "a, b", None]]
        out = detect_kpi_table(rows)
        self.assertEqual([k["name"] for k in out], ["Stock", "Value"])
        self.assertEqual(out[0]["required_fields"], ["available_qty", "reserved_qty"])
        self.assertEqual(out[0]["formula_raw"], "SUM(available_qty)")

    def test_header_row_can_be_below_a_title_row(self):
        rows = [["KPI Catalogue v2"], [], ["KPI ID", "KPI", "Formula / Logic"], ["X1", "Stock", "SUM(q)"]]
        self.assertEqual(detect_kpi_table(rows)[0]["id"], "X1")

    def test_non_kpi_table_is_ignored(self):
        self.assertIsNone(detect_kpi_table([["Table", "Column", "Type"], ["a", "b", "c"]]))

    def test_csv_and_xlsx(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "k.csv")
            with open(p, "w", encoding="utf-8") as f:
                f.write("KPI,Formula\nStock,SUM(q)\n")
            self.assertEqual(parse_kpis.load_kpis(p)[1][0]["formula_raw"], "SUM(q)")
            import openpyxl
            wb = openpyxl.Workbook()
            wb.active.title = "Notes"
            wb.active.append(["nothing here"])
            ws = wb.create_sheet("KPI Dictionary")
            ws.append(["KPI ID", "KPI", "Formula / Logic"])
            ws.append(["Z1", "Stock", "SUM(q)"])
            x = os.path.join(d, "k.xlsx")
            wb.save(x)
            sheet, kpis = parse_kpis.load_kpis(x)
            self.assertEqual((sheet, kpis[0]["id"]), ("KPI Dictionary", "Z1"))


def write_docx(path, body_xml):
    ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="xml" ContentType="application/xml"/></Types>')
        z.writestr("word/styles.xml", f'<w:styles {ns}><w:style w:styleId="H1"><w:name w:val="heading 1"/></w:style></w:styles>')
        z.writestr("word/document.xml", f'<w:document {ns}><w:body>{body_xml}</w:body></w:document>')


def p(text, style=None, bullet=False):
    ppr = ""
    if style or bullet:
        ppr = "<w:pPr>" + (f'<w:pStyle w:val="{style}"/>' if style else "") + ("<w:numPr/>" if bullet else "") + "</w:pPr>"
    return f"<w:p>{ppr}<w:r><w:t>{escape(text)}</w:t></w:r></w:p>"


def tbl(rows):
    return "<w:tbl>" + "".join("<w:tr>" + "".join(f"<w:tc>{p(c)}</w:tc>" for c in r) + "</w:tr>" for r in rows) + "</w:tbl>"


class BrdExtraction(unittest.TestCase):
    def test_docx_headings_bullets_tables_and_candidates(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "brd.docx")
            write_docx(path, p("Inventory KPIs", "H1") + p("The business wants to track stock.")
                       + p("Blocked stock share", bullet=True)
                       + tbl([["Metric", "Description", "Calculation"], ["Stock Qty", "Total stock", "SUM(available_qty)"]]))
            blocks = extract_brd.read_blocks(path)
            md = extract_brd.render_markdown(path, blocks)
            self.assertIn("## Inventory KPIs", md)
            self.assertIn("- Blocked stock share", md)
            self.assertIn("| Stock Qty | Total stock | SUM(available_qty) |", md)
            kpis = [k for b in blocks if b[0] == "table" for k in (detect_kpi_table(b[1]) or [])]
            self.assertEqual((kpis[0]["name"], kpis[0]["formula_raw"]), ("Stock Qty", "SUM(available_qty)"))

    def test_text_file_headings_and_lists(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "brd.md")
            with open(path, "w", encoding="utf-8") as f:
                f.write("# KPIs\n- Stock qty = sum of available\n1. Fill rate\nplain line\n")
            md = extract_brd.render_markdown(path, extract_brd.read_blocks(path))
            self.assertIn("- Stock qty = sum of available", md)
            self.assertIn("- Fill rate", md)

    def test_old_doc_format_gives_a_clear_error(self):
        with self.assertRaises(SystemExit):
            extract_brd.read_blocks("x.doc")


BASE_TDS = """<?xml version='1.0' encoding='utf-8' ?>
<datasource formatted-name="t" inline='true' version='18.1'>
  <connection class='federated'></connection>
  <aliases enabled='yes' />
  <column caption="a" datatype="real" name="[a]" role="measure" type="quantitative" />
  <column caption="b" datatype="real" name="[b]" role="measure" type="quantitative" />
</datasource>
"""


class Injection(unittest.TestCase):
    calc = {"name": "Total & <More>", "internal_name": "Calculation_1", "formula": "SUM([a]) > 'x' AND SUM([b]) < 2",
            "datatype": "boolean", "role": "dimension", "type": "nominal", "default_format": None, "kind": "kpi"}

    def test_calc_is_inserted_after_last_column_and_rest_is_untouched(self):
        out = inject_calcs.inject(BASE_TDS, [self.calc])
        cut = BASE_TDS.rindex("</datasource>")
        self.assertTrue(out.startswith(BASE_TDS[:cut].rstrip("\n")))
        self.assertTrue(out.endswith(BASE_TDS[cut:]))
        root = ET.fromstring(out.encode())
        col = [c for c in root.findall("column") if c.find("calculation") is not None][0]
        self.assertEqual(col.get("caption"), "Total & <More>")
        self.assertEqual(col.find("calculation").get("formula"), self.calc["formula"])

    def test_duplicate_injection_is_refused(self):
        once = inject_calcs.inject(BASE_TDS, [self.calc])
        with self.assertRaises(SystemExit):
            inject_calcs.inject(once, [self.calc])

    def test_crlf_files_keep_crlf(self):
        out = inject_calcs.inject(BASE_TDS.replace("\n", "\r\n"), [self.calc])
        self.assertNotIn("\r\r", out)
        self.assertNotRegex(out, r"(?<!\r)\n")


class V1IsUntouched(unittest.TestCase):
    """v2 reuses v1's building blocks as copies. Only the input parsers were changed on purpose (they now find
    the right sheet and header row themselves); every other copied script must still equal this repo's v1."""

    CHANGED_ON_PURPOSE = {"parse_data_dictionary.py", "parse_erd.py", "parse_table_list.py", "schema_utils.py"}

    def test_copied_scripts_match_v1(self):
        v1 = os.path.join(os.path.dirname(os.path.dirname(HERE)), "tableau-hyper-extract-builder", "scripts")
        if not os.path.isdir(v1):
            self.skipTest("v1 skill folder not next to v2")

        def text(path):
            with open(path, "rb") as f:
                return f.read().replace(b"\r\n", b"\n")

        for name in sorted(os.listdir(v1)):
            if name.endswith(".py") and name not in self.CHANGED_ON_PURPOSE:
                self.assertEqual(text(os.path.join(SCRIPTS, name)), text(os.path.join(v1, name)), name)


if __name__ == "__main__":
    unittest.main()
