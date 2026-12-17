"""Offline tests for the tableau-development skill.

    python -m unittest discover -s tests          (from the skill folder)

The end-to-end tests build a synthetic .tdsx (needs the tableauhyperapi package, which the data-source skills
already depend on); without it they are skipped and the pure-logic tests still run.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
sys.path.insert(0, HERE)

from lxml import etree

import analyze
import common
import fixtures
import selection
import validate_twb
from render_catalog import render_html, render_md
from tds_reader import DataSourceError, load_datasource
from twb_builder import build_workbook

try:
    import tableauhyperapi  # noqa: F401
    HAVE_HYPER = True
except ImportError:
    HAVE_HYPER = False


class FormulaClassification(unittest.TestCase):
    def test_kinds(self):
        c = common.classify_formula
        self.assertEqual(c("SUM([a])"), "aggregate")
        self.assertEqual(c("SUM([a]) / SUM([b]) * 100"), "aggregate")
        self.assertEqual(c("COUNTD(IF [x] > 0 THEN [id] END)"), "aggregate")
        self.assertEqual(c("[a] * [b]"), "row")
        self.assertEqual(c("{FIXED [k] : SUM([a])}"), "lod")
        self.assertEqual(c("30"), "literal")
        self.assertEqual(c("RUNNING_SUM(SUM([a]))"), "table_calc")
        self.assertEqual(c("WINDOW_AVG(SUM([a]))"), "table_calc")

    def test_scalar_min_max_is_row_level(self):
        self.assertEqual(common.classify_formula("MIN([a], [b])"), "row")
        self.assertEqual(common.classify_formula("MAX([a])"), "aggregate")

    def test_strings_and_comments_do_not_count(self):
        self.assertEqual(common.classify_formula("[a] // SUM(x)\n"), "row")
        self.assertEqual(common.classify_formula("IF [s] = 'SUM(x)' THEN [a] END"), "row")

    def test_reference_to_aggregate_calc_is_aggregate(self):
        formulas = {"K1": "SUM([a])", "K2": "SUM([b])"}
        self.assertEqual(common.classify_formula("[K1] / [K2]", formulas.get), "aggregate")
        self.assertEqual(common.classify_formula("[K1] / [K2]"), "row")  # unknown references stay row-level

    def test_reference_cycle_terminates(self):
        formulas = {"A": "[B] + 1", "B": "[A] + 1"}
        self.assertEqual(common.classify_formula("[A]", formulas.get), "row")

    def test_helpers(self):
        self.assertEqual(common.humanize("available_qty"), "Available Qty")
        self.assertEqual(common.humanize("[itemName]"), "Item Name")
        self.assertEqual(common.tokens("[warehouse_id (inventory_balance)]"), ["warehouse", "id"])
        self.assertEqual(common.formula_refs("SUM([a]) + [Parameters].[P1] + [b]"), ["a", "b"])
        self.assertTrue(common.federated_name("x").startswith("federated."))
        self.assertEqual(common.federated_name("x"), common.federated_name("x"))
        self.assertEqual(common.det_uuid("a", "b"), common.det_uuid("a", "b"))


class Selection(unittest.TestCase):
    CATALOG = {
        "datasource": {"fingerprint": "abc"},
        "default_grain": "month",
        "kpis": [{"id": "K1", "name": "One"}, {"id": "K2", "name": "Two"}],
        "dimensions": [{"field": "[cat]", "name": "Cat", "tier": "recommended", "recommended": True, "top_n": None},
                       {"field": "[wh_id]", "name": "Wh Id", "tier": "available", "recommended": False, "top_n": 10}],
        "dates": [{"field": "[d]", "name": "D", "recommended": True}],
    }

    def test_cli_selection(self):
        sel = selection.selection_from_cli(self.CATALOG, "K1,k2", "recommended", ["recommended"])
        plan = selection.resolve_plan(self.CATALOG, sel)
        self.assertEqual([e["kpi"]["id"] for e in plan["kpis"]], ["K1", "K2"])
        self.assertEqual([e["dim"]["field"] for e in plan["dimensions"]], ["[cat]"])
        self.assertEqual(plan["trends"][0]["grain"], "month")

    def test_unknown_ids_are_reported_with_valid_options(self):
        sel = selection.selection_from_cli(self.CATALOG, "K9")
        with self.assertRaises(selection.SelectionError) as cm:
            selection.resolve_plan(self.CATALOG, sel)
        self.assertIn("K1, K2", str(cm.exception))

    def test_stale_selection_is_refused(self):
        with self.assertRaises(selection.SelectionError):
            selection.resolve_plan(self.CATALOG, {"fingerprint": "different", "kpis": [{"id": "K1"}]})

    def test_top_n_default_and_override(self):
        plan = selection.resolve_plan(self.CATALOG, {"kpis": ["K1"], "dimensions": [{"field": "wh_id"}, {"field": "cat", "top_n": 5}]})
        self.assertEqual([(e["dim"]["field"], e["top_n"]) for e in plan["dimensions"]], [("[wh_id]", 10), ("[cat]", 5)])

    def test_markdown_ticks(self):
        md = ("- [x] **K1** One <!-- kpi:K1 -->\n- [ ] **K2** Two <!-- kpi:K2 -->\n"
              "- [x] Cat <!-- dim:[cat] -->\n- [ ] Wh <!-- dim:[wh_id] -->\n- [x] D <!-- date:[d] -->\n"
              "- [ ] Comparison <!-- analysis:comparison -->\n- Trend grain: `quarter` <!-- grain:trend -->\n")
        sel = selection.parse_md_selection(md)
        self.assertEqual(sel["kpis"], [{"id": "K1"}])
        self.assertEqual(sel["dimensions"], [{"field": "[cat]"}])
        self.assertEqual(sel["trends"], [{"field": "[d]", "grain": "quarter"}])
        self.assertFalse(sel["analyses"]["comparison"])
        plan = selection.resolve_plan(self.CATALOG, sel)
        self.assertFalse(plan["kpis"][0]["comparison"])

    def test_bad_grain(self):
        with self.assertRaises(selection.SelectionError):
            selection.resolve_plan(self.CATALOG, {"kpis": ["K1"], "trends": [{"field": "d", "grain": "decade"}]})


@unittest.skipUnless(HAVE_HYPER, "tableauhyperapi not installed")
class EndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="tdev_")
        cls.tdsx = fixtures.make_tdsx(cls.tmp)
        cls.model = load_datasource(cls.tdsx)
        cls.catalog = analyze.build_catalog(cls.model)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def kpi(self, kid):
        return next(k for k in self.catalog["kpis"] if k["id"] == kid)

    # ---- catalog ----
    def test_reads_fields_and_package(self):
        self.assertTrue(self.model.is_extract)
        self.assertEqual([e.arcname for e in self.model.extras], [fixtures.HYPER_ARC])
        self.assertEqual(self.model.tables, ["item_category", "item_master", "inventory_balance"])
        self.assertEqual(self.model.by_name["[warehouse_id]"].table, "inventory_balance")

    def test_kpi_detection_and_ids_from_sidecar(self):
        ids = [k["id"] for k in self.catalog["kpis"]]
        self.assertEqual(ids, ["INV001", "INV002", "INV005", "INV006", "INV007", "INV012", "INV020", "INV021"])
        names = [k["name"] for k in self.catalog["kpis"]]
        self.assertNotIn("Near Expiry Threshold (Days)", names)  # constants are not KPIs
        self.assertEqual([s["name"] for s in self.catalog["skipped_fields"]], ["Near Expiry Threshold (Days)"])

    def test_aggregation_and_shape(self):
        self.assertEqual(self.kpi("INV001")["agg"]["prefix"], "usr")
        self.assertEqual(self.kpi("INV001")["shape"], "additive")
        self.assertEqual(self.kpi("INV006")["shape"], "ratio")
        self.assertEqual(self.kpi("INV021")["formula_kind"], "aggregate")   # ratio of two KPI fields
        self.assertEqual(self.kpi("INV012")["formula_kind"], "lod")
        self.assertEqual(self.kpi("INV012")["agg"]["prefix"], "avg")
        self.assertTrue(self.kpi("INV012")["caution"])
        self.assertEqual(self.kpi("INV020")["agg"]["prefix"], "sum")        # per-row calculation
        self.assertIn("[Reserved Inventory Qty]", self.kpi("INV021")["formula"])  # shown by name, not Calculation_…

    def test_chart_rules(self):
        self.assertEqual(self.kpi("INV001")["comparison"]["best"], "bar")
        self.assertEqual(self.kpi("INV001")["trend_by_grain"]["year"]["best"], "column")
        self.assertEqual(self.kpi("INV001")["trend_by_grain"]["month"]["best"], "line")
        self.assertEqual(self.kpi("INV006")["trend_by_grain"]["year"]["best"], "line")

    def test_dimensions_and_dates(self):
        dims = {d["field"]: d for d in self.catalog["dimensions"]}
        self.assertEqual(dims["[category_name]"]["tier"], "recommended")
        self.assertEqual(dims["[warehouse_id]"]["tier"], "available")   # foreign key with no descriptive sibling
        self.assertEqual(dims["[warehouse_id]"]["top_n"], 10)
        self.assertEqual(dims["[inventory_id]"]["tier"], "id")          # the fact table's own row key
        self.assertNotIn("[item_id_inventory_balance]", dims)           # duplicate key column hidden
        self.assertEqual([d["field"] for d in self.catalog["dates"]], ["[as_of_date]"])
        self.assertTrue(self.catalog["dates"][0]["note"])               # snapshot-date warning

    def test_base_measure_fallback(self):
        tmp = tempfile.mkdtemp(prefix="tdev_nokpi_")
        try:
            path = fixtures.make_tdsx(tmp, with_kpis=False, name="NoKpis")
            cat = analyze.build_catalog(load_datasource(path))
            self.assertTrue(cat["kpis"])
            self.assertTrue(all(k["origin"] == "base_measure" for k in cat["kpis"]))
            self.assertTrue(any("no KPI calculated fields" in w for w in cat["warnings"]))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_renderers(self):
        html = render_html(self.catalog)
        self.assertNotIn("__CATALOG_JSON__", html)
        self.assertEqual(html.count("</script>"), 2)   # data must not be able to close the script block early
        md = render_md(self.catalog, "x.html")
        self.assertIn("<!-- kpi:INV001 -->", md)
        # the Markdown checklist round-trips through the selection parser
        ticked = md.replace("- [ ] **INV001**", "- [x] **INV001**").replace("- [ ] **INV006**", "- [x] **INV006**")
        sel = selection.parse_md_selection(ticked)
        plan = selection.resolve_plan(self.catalog, sel)
        self.assertEqual([e["kpi"]["id"] for e in plan["kpis"]], ["INV001", "INV006"])
        self.assertTrue(plan["dimensions"] and plan["trends"])

    # ---- workbook ----
    def build(self, kpis="all", dims="category_name,warehouse_id", trends=("as_of_date:month",), **kw):
        sel = selection.selection_from_cli(self.catalog, kpis, dims, list(trends) if trends else None, **kw)
        plan = selection.resolve_plan(self.catalog, sel)
        return build_workbook(self.model, plan)

    def test_worksheet_count_and_names(self):
        xml, sheets, _ = self.build(kpis="INV001,INV006")
        self.assertEqual(len(sheets), 2 * (1 + 2 + 1))
        names = [s["name"] for s in sheets]
        self.assertEqual(len(set(n.lower() for n in names)), len(names))
        self.assertIn("INV001 Available Inventory Qty by Category Name", names)

    def test_workbook_validates_against_official_schema(self):
        xml, _sheets, _ = self.build()
        res = validate_twb.validate(xml.encode("utf-8"))
        self.assertTrue(res["schema_checked"])
        self.assertEqual(res["errors"], [], res["errors"][:5])

    def test_workbook_shape(self):
        xml, _s, _ = self.build(kpis="INV006", dims="item_name", trends=("as_of_date:quarter",))
        root = etree.fromstring(xml.encode("utf-8"))
        self.assertEqual(root.get("version"), "18.1")
        self.assertEqual([c.tag for c in root.find("document-format-change-manifest")],
                         ["SheetIdentifierTracking", "SortTagCleanup", "WindowsPersistSimpleIdentifiers"])
        ds = root.find("datasources/datasource")
        self.assertTrue(ds.get("name").startswith("federated."))
        self.assertIsNone(ds.get("formatted-name"))
        # the KPI calculated fields travel inside the embedded data source
        self.assertTrue(any("Reserved Inventory %" == c.get("caption") for c in ds.findall("column")))
        marks = {ws.get("name"): ws.find("table/panes/pane/mark").get("class") for ws in root.findall("worksheets/worksheet")}
        self.assertEqual(sorted(marks.values()), ["Bar", "Line", "Text"])
        # Top N on an aggregate KPI ranks by the KPI's own formula
        exprs = [g.get("expression") for g in root.iter("groupfilter") if g.get("function") == "order"]
        self.assertEqual(exprs, ["SUM([reserved_qty]) / SUM([available_qty]) * 100"])

    def test_kpi_instances(self):
        xml, _s, _ = self.build(kpis="INV001,INV012,INV020", dims="category_name", trends=None, no_card=True, no_trend=True)
        self.assertIn("[usr:Calculation_0000000000000001:qk]", xml)   # aggregate KPI
        self.assertIn("[avg:Calculation_0000000000000012:qk]", xml)   # FIXED LOD KPI
        self.assertIn("[sum:Calculation_0000000000000020:qk]", xml)   # per-row KPI
        self.assertIn('derivation="User"', xml)

    def test_chart_overrides_and_grains(self):
        sel = selection.selection_from_cli(self.catalog, "INV001", "category_name", ["as_of_date:year"], no_card=True)
        sel["kpis"][0].update({"comparison_chart": "column", "trend_chart": "area"})
        xml, sheets, _ = build_workbook(self.model, selection.resolve_plan(self.catalog, sel))
        charts = {s["analysis"]: s["chart"] for s in sheets}
        self.assertEqual(charts["Trend by As Of Date (Year)"], "Area")
        self.assertIn('derivation="Year-Trunc"', xml)
        self.assertIn("[tyr:as_of_date:qk]", xml)
        default = self.build(kpis="INV001", dims="category_name", trends=("as_of_date:year",), no_card=True)[1]
        self.assertEqual({s["analysis"]: s["chart"] for s in default}["Trend by As Of Date (Year)"], "Column (vertical bar)")

    def test_build_is_deterministic(self):
        a = self.build()[0]
        b = self.build()[0]
        self.assertEqual(a, b)

    def test_cross_reference_checks_catch_a_broken_workbook(self):
        xml, _s, _ = self.build(kpis="INV001", dims="category_name", trends=None, no_card=True, no_trend=True)
        broken = xml.replace("[none:category_name:nk]", "[none:category_nam:nk]", 1)
        res = validate_twb.validate(broken.encode("utf-8"), use_schema=False)
        self.assertFalse(res["ok"])
        self.assertTrue(any("no column-instance" in e or "points at" in e for e in res["errors"]))

    def test_cli_writes_a_package_with_the_extract(self):
        import subprocess
        out = os.path.join(self.tmp, "wb.twbx")
        script = os.path.join(os.path.dirname(HERE), "scripts", "build_workbook.py")
        r = subprocess.run([sys.executable, script, "--datasource", self.tdsx, "--kpis", "INV001", "--dimensions", "category_name",
                            "--trend", "as_of_date:month", "-o", out], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with zipfile.ZipFile(out) as z:
            names = z.namelist()
        self.assertIn("wb.twb", names)
        self.assertIn(fixtures.HYPER_ARC, names)
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "wb_build_report.md")))
        self.assertEqual(validate_twb.validate(validate_twb.read_twb(out))["errors"], [])

    def test_stale_catalog_is_refused(self):
        import subprocess
        cat = os.path.join(self.tmp, "stale_kpi_catalog.json")
        stale = json.loads(json.dumps(self.catalog))
        stale["datasource"]["fingerprint"] = "0000"
        json.dump(stale, open(cat, "w", encoding="utf-8"))
        script = os.path.join(os.path.dirname(HERE), "scripts", "build_workbook.py")
        r = subprocess.run([sys.executable, script, "--datasource", self.tdsx, "--catalog", cat, "--kpis", "INV001"],
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 2)
        self.assertIn("different version", r.stderr)


class NumberFormats(unittest.TestCase):
    """K / Mn / Bn units come from the size the data-source build measured (kpi_values.json)."""

    def fmt(self, **k):
        from twb_builder import number_format
        return number_format(k)

    def test_units(self):
        self.assertEqual(self.fmt(value=428488422.8), "n#,##0,,.0Mn;-#,##0,,.0Mn")
        self.assertEqual(self.fmt(value=5892985.4), "n#,##0,,.00Mn;-#,##0,,.00Mn")
        self.assertEqual(self.fmt(value=1.04e9), "n#,##0,,,.00Bn;-#,##0,,,.00Bn")
        self.assertEqual(self.fmt(value=42191), "n#,##0,.0K;-#,##0,.0K")
        self.assertEqual(self.fmt(value=-3.6e6), "n#,##0,,.00Mn;-#,##0,,.00Mn")
        self.assertEqual(self.fmt(value=12.5), "n#,##0.00")

    def test_chart_size_wins_and_kinds(self):
        # a flow KPI: the card total is 1.04 Bn but monthly marks are ~120 Mn, so Mn reads well everywhere
        self.assertIn("Mn", self.fmt(value=1.04e9, chart_max=1.2e8))
        self.assertEqual(self.fmt(value=0.101, value_format="percent"), "p0.0%")
        self.assertEqual(self.fmt(value=66.8, value_format="percent", formula="SUM([a]) / SUM([b])"), "p0.0%")
        self.assertEqual(self.fmt(value=10.1, value_format="percent", formula="SUM([a]) / SUM([b]) * 100"), "n#,##0.0")
        self.assertEqual(self.fmt(value=150.6, value_format="days"), "n#,##0")
        self.assertEqual(self.fmt(value=2.4, value_format="ratio"), "n#,##0.00")
        self.assertEqual(self.fmt(value=5e6, format="p0.00%"), "p0.00%")   # a percent format on the field wins
        self.assertIsNone(self.fmt())                                     # size unknown: leave Tableau's default


@unittest.skipUnless(HAVE_HYPER, "needs tableauhyperapi to build the fixture extract")
class SemanticPlanDashboard(unittest.TestCase):
    """A v2 data source arrives with semantic_plan.json (KPI meta, BRD filters, snapshot date) and kpi_values.json."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="tdev_sem_")
        cls.tdsx = fixtures.make_tdsx(cls.tmp)
        plan = {"datasets": [{"name": "inventory_balance", "time_field": "as_of_date", "snapshot": True}],
                "metrics": [{"id": "INV020", "kpi_name": "Inventory Value", "status": "ok", "direction": "neutral",
                             "group": "Stock", "definition": "Stock value at standard cost."}],
                "filters": [
                    {"label": "Reference date", "kind": "date", "time": True,
                     "stars": {"inventory_balance": {"table": "inventory_balance", "column": "as_of_date", "snapshot": True}}},
                    {"label": "Category", "kind": "categorical", "time": False,
                     "stars": {"inventory_balance": {"table": "item_category", "column": "category_name"}}},
                    {"label": "Not here", "kind": "categorical", "time": False,
                     "stars": {"other_fact": {"table": "x", "column": "y"}}}]}
        with open(os.path.join(cls.tmp, "semantic_plan.json"), "w", encoding="utf-8") as f:
            json.dump(plan, f)
        with open(os.path.join(cls.tmp, "kpi_values.json"), "w", encoding="utf-8") as f:
            json.dump({"kpi_values": [{"id": "INV020", "name": "Inventory Value", "value": 428488422.8,
                                       "chart_max": 428488422.8, "format": "amount"}]}, f)
        cls.model = load_datasource(cls.tdsx)
        cls.catalog = analyze.build_catalog(cls.model)
        sel = selection.selection_from_cli(cls.catalog, "INV001,INV020", "warehouse_id", ["as_of_date:month"])
        cls.plan = selection.resolve_plan(cls.catalog, sel)
        cls.plan["dashboard"] = {"name": "Stock", "title": "Stock", "subtitle": ""}
        cls.xml, cls.sheets, _ = build_workbook(cls.model, cls.plan)
        cls.root = etree.fromstring(cls.xml.encode("utf-8"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_catalog_reads_filters_values_and_snapshot(self):
        self.assertEqual([(f["name"], f["field"], f["snapshot"]) for f in self.catalog["filters"]],
                         [("Reference date", "[as_of_date]", True), ("Category", "[category_name]", False)])
        k = next(k for k in self.catalog["kpis"] if k["id"] == "INV020")
        self.assertEqual((k["value"], k["direction"]), (428488422.8, "neutral"))
        self.assertTrue(next(d for d in self.catalog["dates"] if d["field"] == "[as_of_date]")["snapshot"])

    def test_validates(self):
        res = validate_twb.validate(self.xml.encode("utf-8"))
        self.assertEqual(res["errors"], [], res["errors"][:5])

    def test_number_format_on_the_kpi_column(self):
        col = next(c for c in self.root.find("datasources/datasource").findall("column") if c.get("name") == "[Calculation_0000000000000020]"
                   or c.get("caption") == "Inventory Value")
        self.assertEqual(col.get("default-format"), "n#,##0,,.0Mn;-#,##0,,.0Mn")

    def test_date_filter_is_one_shared_context_filter(self):
        shared = self.root.findall("shared-views/shared-view/filter")
        self.assertEqual(len(shared), 1)
        self.assertEqual(shared[0].get("context"), "true")
        self.assertTrue(shared[0].get("column").endswith("[none:as_of_date:nk]"))
        # no worksheet carries its own as_of_date filter, but every one lists the field
        for ws in self.root.findall("worksheets/worksheet"):
            cols = [f.get("column") for f in ws.iter("filter")]
            self.assertFalse(any(c.endswith("[none:as_of_date:nk]") for c in cols), ws.get("name"))
            self.assertTrue(any(c.text.endswith("[none:as_of_date:nk]") for c in ws.iter("column") if c.text), ws.get("name"))

    def test_category_filter_is_on_every_sheet_with_one_group(self):
        groups = set()
        for ws in self.root.findall("worksheets/worksheet"):
            f = [f for f in ws.iter("filter") if f.get("column").endswith("[none:category_name:nk]")]
            self.assertEqual(len(f), 1, ws.get("name"))
            groups.add(f[0].get("filter-group"))
        self.assertEqual(len(groups), 1)

    def test_latest_snapshot_calc_and_filter_zones(self):
        calc = [c for c in self.root.find("datasources/datasource").findall("column") if c.get("name") == "[Calculation_latest_snapshot]"]
        self.assertEqual(calc[0].find("calculation").get("formula"), "[as_of_date] = {FIXED : MAX([as_of_date])}")
        zones = [z for z in self.root.iter("zone") if z.get("type-v2") == "filter"]
        self.assertEqual(len(zones), 2)
        self.assertEqual({z.get("mode") for z in zones}, {"checkdropdown"})
        cap = {c.get("name"): c.get("caption") for c in self.root.find("datasources/datasource").findall("column")}
        self.assertEqual((cap["[as_of_date]"], cap["[category_name]"]), ("Reference date", "Category"))


@unittest.skipUnless(HAVE_HYPER, "needs tableauhyperapi to build the fixture extract")
class BrdDashboards(unittest.TestCase):
    """--brd-dashboards: one Tableau dashboard per BRD dashboard, with only the visuals the BRD lists."""

    @classmethod
    def setUpClass(cls):
        from brd_dashboards import build_brd_workbook
        cls.tmp = tempfile.mkdtemp(prefix="tdev_brd_")
        cls.model = load_datasource(fixtures.make_tdsx(cls.tmp))
        cls.catalog = analyze.build_catalog(cls.model)
        ok = lambda i: {"ref": i, "id": i, "name": i, "status": "ok"}  # noqa: E731
        cls.dashboards = [
            {"id": "D1", "name": "Overview", "purpose": "Stock value at a glance.",
             "kpis": [ok("INV020"), ok("INV006"), {"ref": "INV099", "name": "Stock-Out Items", "status": "needs_review",
                                                  "why": "free text"}],
             "visuals": [{"type": "tiles", "metrics": []},
                         {"type": "bars", "metrics": [ok("INV020")], "by": ["category_name", "warehouse_id"]},
                         {"type": "share", "metrics": [ok("INV020")], "by": ["category_type"], "title": "Value share"},
                         {"type": "top", "metrics": [ok("INV020")], "by": ["item_name"], "n": 3},
                         {"type": "trend", "metrics": [ok("INV020")]}],
             "not_built": [{"visual": "Heat map", "why": "not supported"}]},
            {"id": "D2", "name": "Movement", "kpis": [ok("INV001")],
             "visuals": [{"type": "time_bars", "metrics": [ok("INV001")], "color": ["warehouse_id"]}]}]
        filters = [{"field": "[category_name]", "name": "Category", "kind": "categorical", "snapshot": False}]
        cls.xml, cls.sheets, cls.notes = build_brd_workbook(cls.model, cls.catalog, cls.dashboards, filters, "as_of_date")
        cls.root = etree.fromstring(cls.xml.encode("utf-8"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_validates(self):
        res = validate_twb.validate(self.xml.encode("utf-8"))
        self.assertTrue(res["schema_checked"])
        self.assertEqual(res["errors"], [], res["errors"][:5])

    def test_one_dashboard_per_brd_dashboard(self):
        self.assertEqual([d.get("name") for d in self.root.findall("dashboards/dashboard")], ["D1 Overview", "D2 Movement"])
        active = [w.get("name") for w in self.root.findall("windows/window") if w.get("maximized") == "true"]
        self.assertEqual(active, ["D1 Overview"])

    def test_only_the_listed_visuals(self):
        kinds = sorted(s["kind"] for s in self.sheets if s["kind"] != "dashboard")
        self.assertEqual(kinds, ["bars", "bars", "bars", "card", "card", "card", "share", "time_bars", "trend"])

    def test_missing_items_are_reported_not_replaced(self):
        joined = " | ".join(self.notes)
        self.assertIn("Stock-Out Items", joined)
        self.assertIn("Heat map", joined)
        subtitle = "".join(r.text or "" for r in self.root.iter("run"))
        self.assertIn("Not shown yet", subtitle)

    def test_share_and_colour(self):
        calc = [c for c in self.root.find("datasources/datasource").findall("column")
                if (c.get("caption") or "").endswith("% of total")]
        self.assertEqual(len(calc), 1)
        self.assertIn("TOTAL(", calc[0].find("calculation").get("formula"))
        self.assertTrue(any(e.tag == "color" for e in self.root.iter("color")))
        legend = [z for z in self.root.iter("zone") if z.get("type-v2") == "color"]
        self.assertEqual(len(legend), 1)                                      # colour legend beside the chart
        self.assertTrue(legend[0].get("param").endswith("[none:warehouse_id:nk]"))
        nn = [f for f in self.root.iter("filter") if f.get("included-values") == "non-null"]
        self.assertTrue(nn)                                                   # no empty 'Null' bars
        tops = [g for g in self.root.iter("groupfilter") if g.get("function") == "end"]
        self.assertEqual([g.get("count") for g in tops], ["3"])

    def test_filter_on_every_sheet(self):
        for ws in self.root.findall("worksheets/worksheet"):
            groups = [f.get("filter-group") for f in ws.iter("filter") if f.get("column", "").endswith("[none:category_name:nk]")]
            self.assertEqual(groups, ["1"], ws.get("name"))


class DataSourceProblems(unittest.TestCase):
    def test_bare_connection_gets_a_helpful_error(self):
        tmp = tempfile.mkdtemp(prefix="tdev_bare_")
        try:
            p = os.path.join(tmp, "bare.tds")
            open(p, "w", encoding="utf-8").write(
                "<?xml version='1.0' encoding='utf-8' ?><datasource inline='true' version='18.1'>"
                "<connection class='federated'><relation name='t' table='[public].[t]' type='table'/></connection>"
                "<aliases enabled='yes'/></datasource>")
            with self.assertRaises(DataSourceError) as cm:
                load_datasource(p)
            self.assertIn("lists no fields", str(cm.exception))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_wrong_file_types(self):
        with self.assertRaises(DataSourceError):
            load_datasource(os.path.join(HERE, "does_not_exist.tds"))
        tmp = tempfile.mkdtemp(prefix="tdev_bad_")
        try:
            p = os.path.join(tmp, "x.csv")
            open(p, "w").write("a,b\n1,2\n")
            with self.assertRaises(DataSourceError):
                load_datasource(p)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
