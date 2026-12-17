"""
End-to-end test of the v2 semantic-layer flow on a project that has nothing to do with the
demo it was developed on: a small retail model (orders, returns, customers, products) kept as
CSV files. Every step runs through its command line, exactly as SKILL.md describes, so this
also proves that no project names are built into the scripts.

    python -m unittest discover -s tests            (from the skill folder)

Needs pandas, pyyaml, jsonschema, matplotlib; the Hyper step also needs tableauhyperapi
(skipped if it is not installed). No database and no Tableau needed.
"""
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")

CUSTOMERS = [("C1", "Ana", "North", "Consumer"), ("C2", "Ben", "South", "Business"), ("C3", "Cy", "North", "Business")]
PRODUCTS = [("P1", "Laptop", "Electronics", 600.0), ("P2", "Desk", "Furniture", 120.0), ("P3", "Phone", "Electronics", 300.0)]
ORDERS = [  # order_id, order_date, customer_id, product_id, quantity, unit_price, status
    ("O1", "2026-01-05", "C1", "P1", 2, 900.0, "Shipped"),
    ("O2", "2026-01-20", "C2", "P2", 5, 200.0, "Shipped"),
    ("O3", "2026-02-02", "C3", "P3", 3, 450.0, "Shipped"),
    ("O4", "2026-02-15", "C1", "P2", 1, 210.0, "Cancelled"),
    ("O5", "2026-03-01", "C2", "P1", 1, 950.0, "Shipped"),
    ("O6", "2026-03-09", "C3", "P3", 4, 440.0, "Shipped"),
]
RETURNS = [("R1", "2026-02-01", "O1", "P1", 1), ("R2", "2026-03-10", "O3", "P3", 2), ("R3", "2026-03-20", "O6", "P3", 1)]


def write_csv(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def run(script, *args, check=True):
    r = subprocess.run([sys.executable, os.path.join(SCRIPTS, script), *map(str, args)],
                       capture_output=True, text=True, encoding="utf-8")
    if check and r.returncode != 0:
        raise AssertionError(f"{script} failed ({r.returncode}):\n{r.stdout}\n{r.stderr}")
    return r


class RetailProject(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="semantic_retail_")
        d = cls.dir
        write_csv(os.path.join(d, "customers.csv"), ["customer_id", "customer_name", "region", "segment"], CUSTOMERS)
        write_csv(os.path.join(d, "products.csv"), ["product_id", "product_name", "category", "unit_cost"], PRODUCTS)
        write_csv(os.path.join(d, "orders.csv"),
                  ["order_id", "order_date", "customer_id", "product_id", "quantity", "unit_price", "status"], ORDERS)
        write_csv(os.path.join(d, "returns.csv"), ["return_id", "return_date", "order_id", "product_id", "return_qty"], RETURNS)
        # the table list keeps its header on row 3 under a title, as people's sheets often do
        with open(os.path.join(d, "tablelist.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["Retail model - tables in scope"])
            w.writerow([])
            w.writerow(["Table Name", "Table Type", "Business Name", "Grain", "Primary Key", "In Scope"])
            w.writerow(["orders", "Fact", "Sales orders", "One row per order line", "order_id", "Yes"])
            w.writerow(["returns", "Fact", "Returns", "One row per return", "return_id", "Yes"])
            w.writerow(["customers", "Dimension", "Customers", "One row per customer", "customer_id", "Yes"])
            w.writerow(["products", "Dimension", "Products", "One row per product", "product_id", "Yes"])
            w.writerow(["audit_log", "Other", "Audit log", "", "", "No"])
        write_csv(os.path.join(d, "ERD_relationships.csv"),
                  ["From Table", "From Column", "To Table", "To Column", "Cardinality"],
                  [("orders", "customer_id", "customers", "customer_id", "many_to_one"),
                   ("orders", "product_id", "products", "product_id", "many_to_one"),
                   ("returns", "order_id", "orders", "order_id", "many_to_one"),
                   ("returns", "product_id", "products", "product_id", "many_to_one")])
        write_csv(os.path.join(d, "KPI_dictionary.csv"),
                  ["KPI ID", "KPI Name", "Formula", "Definition", "Theme", "Direction"],
                  [("R-01", "Revenue", "SUM([quantity] * [unit_price])", "Sales value of all order lines.", "Sales", "Higher is better"),
                   ("R-02", "Orders", "COUNTD([order_id])", "Number of distinct orders.", "Sales", "Higher is better"),
                   ("R-03", "Average Order Value", "SUM([quantity] * [unit_price]) / COUNTD([order_id])", "Revenue per order.", "Sales", ""),
                   ("R-04", "Units Returned", "SUM([return_qty])", "Units customers sent back.", "Returns", "Lower is better"),
                   ("R-05", "Return Rate", "Units returned divided by units sold", "Share of sold units returned.", "Returns", "Lower is better"),
                   ("R-06", "Electronics Revenue", "Revenue of products in the Electronics category", "Revenue from electronics.", "Sales", "")])
        with open(os.path.join(d, ".env"), "w", encoding="utf-8") as f:
            f.write("SOURCE_TYPE=files\n")
        cls.work = os.path.join(d, "work")
        os.makedirs(cls.work)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    # ---- helpers ----
    def parse_inputs(self):
        w, d = self.work, self.dir
        run("parse_table_list.py", os.path.join(d, "tablelist.csv"), "-o", os.path.join(w, "tablelist.json"))
        run("parse_erd.py", os.path.join(d, "ERD_relationships.csv"), "-o", os.path.join(w, "erd.json"))
        run("parse_kpis.py", os.path.join(d, "KPI_dictionary.csv"), "-o", os.path.join(w, "kpis.json"))
        run("introspect_schema.py", "--env", os.path.join(d, ".env"), "--table-list", os.path.join(w, "tablelist.json"),
            "-o", os.path.join(w, "schema.json"))

    def build(self, overrides=None, config=None, out="semantic"):
        w = self.work
        args = ["--schema", os.path.join(w, "schema.json"), "--table-list", os.path.join(w, "tablelist.json"),
                "--erd", os.path.join(w, "erd.json"), "--kpis", os.path.join(w, "kpis.json"),
                "--name", "retail_sales", "--dialect", "sqlite", "--out-dir", os.path.join(w, out)]
        if overrides:
            p = os.path.join(w, "overrides.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump(overrides, f)
            args += ["--overrides", p]
        if config:
            p = os.path.join(w, "semantic_config.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump(config, f)
            args += ["--config", p]
        run("build_semantic_layer.py", *args)
        with open(os.path.join(w, out, "semantic_plan.json"), encoding="utf-8") as f:
            return json.load(f)

    OVERRIDES = {
        "_UNITS_SOLD": {"name": "Units Sold", "sql_expression": "SUM(quantity)", "dataset": "orders"},
        "R-05": {"sql_expression": "AGG(returns.units_returned) / NULLIF(AGG(orders.units_sold), 0)"},
        "R-06": {"sql_expression": "SUM(CASE WHEN products.category = 'Electronics' THEN quantity * unit_price ELSE 0 END)",
                 "dataset": "orders"},
    }
    CONFIG = {"model": {"description": "Retail sales and returns."},
              "datasets": {"orders": {"time_field": "order_date"}, "returns": {"time_field": "return_date"}},
              # dashboard filters, as written from a BRD's "Filters" line
              "filters": [{"label": "Order period", "time": True},
                          {"label": "Region", "table": "customers", "column": "region"},
                          {"label": "Category", "table": "products", "column": "category"},
                          {"label": "Channel", "table": "customers", "column": "channel"}],
              # one dashboard, as a BRD section would describe it
              "dashboards": [{"id": "S1", "name": "Sales overview", "purpose": "Sales and returns at a glance.",
                              "kpis": ["R-01", "R-02", "R-03", "R-05", "R-09"],
                              "visuals": [{"type": "tiles"},
                                          {"type": "bars", "metrics": ["R-01"], "by": ["customers.region", "products.category"]},
                                          {"type": "share", "title": "Category share", "metrics": ["R-01"], "by": ["products.category"]},
                                          {"type": "top", "metrics": ["R-01"], "by": ["products.product_name"], "n": 2},
                                          {"type": "trend", "metrics": ["R-01", "R-05"]},
                                          {"type": "time_bars", "metrics": ["R-04"], "color": "products.category"},
                                          {"type": "heatmap", "title": "Region heat map"}],
                              "not_built": [{"visual": "Customer map", "why": "maps are not supported"}]}]}

    # ---- tests, in flow order ----
    def test_1_discover(self):
        r = run("discover_inputs.py", "--folder", self.dir, "-o", os.path.join(self.work, "inputs.json"))
        with open(os.path.join(self.work, "inputs.json"), encoding="utf-8") as f:
            found = json.load(f)
        text = json.dumps(found).lower()
        self.assertIn("tablelist.csv", text)
        self.assertIn("kpi_dictionary.csv", text)
        self.assertIn("erd_relationships.csv", text, r.stdout)

    def test_2_first_pass_flags_free_text(self):
        self.parse_inputs()
        with open(os.path.join(self.work, "tablelist.json"), encoding="utf-8") as f:
            tl = json.load(f)
        names = [t["table"] for t in (tl["tables"] if isinstance(tl, dict) else tl)]
        self.assertEqual(sorted(names), ["customers", "orders", "products", "returns"])  # out-of-scope row dropped
        plan = self.build(out="semantic_first")
        status = {m["id"]: m["status"] for m in plan["metrics"] if m.get("id")}
        self.assertEqual(status["R-01"], "ok")
        self.assertEqual(status["R-03"], "ok")
        self.assertNotEqual(status["R-05"], "ok")  # free text: a person must write the SQL
        self.assertEqual(sorted(plan["facts"]), ["orders", "returns"])
        # returns reaches products directly and through orders: one path must be left out
        self.assertTrue(plan["relationships_left_out"])

    def test_3_overrides_and_validation(self):
        self.parse_inputs()
        plan = self.build(self.OVERRIDES, self.CONFIG)
        by_id = {m["id"]: m for m in plan["metrics"] if m.get("id")}
        for k in ("R-01", "R-02", "R-03", "R-04", "R-05", "R-06"):
            self.assertEqual(by_id[k]["status"], "ok", (k, by_id[k].get("errors")))
        self.assertEqual(by_id["R-05"]["scope"], "model")
        self.assertEqual(by_id["R-04"]["direction"], "lower_is_better")
        orders = next(d for d in plan["datasets"] if d["name"] == "orders")
        self.assertIn("products_category", [c["name"] for c in orders["columns"]])  # lookup pulled in by R-06
        self.assertEqual(orders["primary_key"], ["order_id"])
        model = os.path.join(self.work, "semantic", "retail_sales.ossie.yaml")
        run("validate_semantic_model.py", model)
        flt = {f["label"]: f for f in plan["filters"]}
        self.assertEqual(sorted(flt), ["Category", "Order period", "Region"])   # Channel is not a column
        self.assertTrue(any("Channel" in n for n in plan["notes"]))
        self.assertEqual(flt["Order period"]["stars"]["orders"]["column"], "order_date")
        self.assertEqual(flt["Order period"]["stars"]["returns"]["column"], "return_date")
        self.assertEqual(sorted(flt["Category"]["stars"]), ["orders", "returns"])
        views = open(os.path.join(self.work, "semantic", "retail_sales_semantic_views.sql"), encoding="utf-8").read()
        self.assertEqual(len(re.findall(r"CREATE VIEW", views, re.I)), 5)   # 4 datasets + the KPI summary table
        self.assertIn("v_kpi_mart", views)

    def test_4_diagram(self):
        self.parse_inputs()
        self.build(self.OVERRIDES, self.CONFIG)
        sem = os.path.join(self.work, "semantic")
        run("semantic_diagram.py", "--plan", os.path.join(sem, "semantic_plan.json"),
            "--model", os.path.join(sem, "retail_sales.ossie.yaml"), "--out-dir", sem)
        self.assertGreater(os.path.getsize(os.path.join(sem, "Semantic_Layer.png")), 10_000)
        md = open(os.path.join(sem, "Semantic_Layer.md"), encoding="utf-8").read()
        self.assertIn("Semantic_Layer.png", md)
        self.assertIn("Return Rate", md)

    def test_5_snapshot_numbers_and_pages(self):
        self.parse_inputs()
        self.build(self.OVERRIDES, self.CONFIG)
        sem, art = os.path.join(self.work, "semantic"), os.path.join(self.work, "artifacts")
        run("build_kpi_snapshot.py", "--plan", os.path.join(sem, "semantic_plan.json"),
            "--env", os.path.join(self.dir, ".env"), "--out-dir", art)
        with open(os.path.join(art, "kpi_snapshot.json"), encoding="utf-8") as f:
            snap = json.load(f)
        val = {k["id"]: k["value"] for k in snap["kpis"]}
        revenue = sum(q * p for _, _, _, _, q, p, _ in ORDERS)
        self.assertAlmostEqual(val["R-01"], revenue)
        self.assertEqual(val["R-02"], len(ORDERS))
        self.assertAlmostEqual(val["R-03"], revenue / len(ORDERS))
        self.assertAlmostEqual(val["R-05"], sum(r[4] for r in RETURNS) / sum(o[4] for o in ORDERS))
        self.assertAlmostEqual(val["R-06"], sum(q * p for _, _, _, pid, q, p, _ in ORDERS if pid in ("P1", "P3")))
        r01 = next(k for k in snap["kpis"] if k["id"] == "R-01")
        self.assertEqual([t["period"][:7] for t in r01["trend"]], ["2026-01", "2026-02", "2026-03"])
        self.assertTrue(any("region" in b["dimension"] for b in r01["breakdowns"]))
        run("render_artifact_pages.py", "--snapshot", os.path.join(art, "kpi_snapshot.json"),
            "--plan", os.path.join(sem, "semantic_plan.json"), "--model", os.path.join(sem, "retail_sales.ossie.yaml"),
            "--out-dir", art)
        for page in ("KPI_Dashboard.html", "Semantic_Layer_Explorer.html"):
            html = open(os.path.join(art, page), encoding="utf-8").read()
            self.assertTrue(html.startswith("<!DOCTYPE html>"))
            self.assertIn('name="claude:search"'.replace('"', "'"), html.replace('"', "'"))
            self.assertNotIn("inventory", html.lower())

    def test_6_hyper_data_sources(self):
        try:
            import tableauhyperapi  # noqa: F401
        except ImportError:
            self.skipTest("tableauhyperapi not installed")
        self.parse_inputs()
        self.build(self.OVERRIDES, self.CONFIG)
        out = os.path.join(self.work, "datasources")
        run("build_semantic_datasource.py", "--plan", os.path.join(self.work, "semantic", "semantic_plan.json"),
            "--env", os.path.join(self.dir, ".env"), "--mode", "hyper", "--out-dir", out)
        with open(os.path.join(out, "datasources.json"), encoding="utf-8") as f:
            summary = json.load(f)
        self.assertEqual(sorted(b["fact"] for b in summary["built"]), ["kpi_mart", "orders", "returns"],
                         summary.get("failed"))
        orders = next(b for b in summary["built"] if b["fact"] == "orders")
        self.assertTrue(os.path.exists(orders["tdsx"]))
        self.assertGreaterEqual(orders["kpis_ok"], 4)  # R-01, R-02, R-03, R-06 (+ helpers)
        why = dict((n, w) for n, w in orders["skipped"])
        self.assertIn("cross-fact", why.get("Return Rate", ""))
        tds = open(orders["tds"], encoding="utf-8").read()
        self.assertIn("Revenue", tds)
        # today's KPI values travel beside the data source, for K / Mn / Bn number formats in the workbook
        with open(os.path.join(os.path.dirname(orders["tdsx"]), "kpi_values.json"), encoding="utf-8") as f:
            vals = {v["id"]: v for v in json.load(f)["kpi_values"]}
        self.assertAlmostEqual(vals["R-01"]["value"], sum(q * p for _, _, _, _, q, p, _ in ORDERS))
        self.assertEqual(vals["R-01"]["format"], "amount")

    def test_7_kpi_summary_table(self):
        """The BRD dashboards' data source: every KPI over additive parts, distinct counts via a carried key."""
        try:
            from tableauhyperapi import Connection, HyperProcess, Telemetry
        except ImportError:
            self.skipTest("tableauhyperapi not installed")
        self.parse_inputs()
        plan = self.build(self.OVERRIDES, self.CONFIG)
        mart = plan["kpi_mart"]
        self.assertEqual(mart["left_out"], [])
        self.assertEqual(mart["key_columns"], ["orders__order_id"])            # for COUNTD(order_id)
        f = {k["id"]: k["formula"] for k in mart["kpis"]}
        self.assertEqual(f["R-02"], "COUNTD([orders__order_id])")
        self.assertIn("/", f["R-05"])                                         # cross-fact ratio rebuilt from parts
        d = plan["dashboards"][0]
        self.assertEqual([k["status"] for k in d["kpis"]], ["ok", "ok", "ok", "ok", "unknown"])
        self.assertTrue(any("heatmap" in n["why"] for n in d["not_built"]))   # unsupported visual is reported
        out = os.path.join(self.work, "ds_mart")
        run("build_semantic_datasource.py", "--plan", os.path.join(self.work, "semantic", "semantic_plan.json"),
            "--env", os.path.join(self.dir, ".env"), "--mode", "hyper", "--out-dir", out, "--facts", "kpi_mart")
        folder = os.path.join(out, "kpi_mart")
        with HyperProcess(Telemetry.DO_NOT_SEND_USAGE_DATA_TO_TABLEAU) as hp, \
                Connection(hp.endpoint, os.path.join(folder, "retail_sales_kpi_mart.hyper")) as c:
            q = lambda sql: c.execute_scalar_query(sql)  # noqa: E731
            parts = {x["metric"]: x["formula"] for x in mart["kpis"]}
            revenue_col = parts["revenue"].split("[")[1].split("]")[0]
            self.assertAlmostEqual(q(f'SELECT SUM("{revenue_col}") FROM "Extract"."kpi_mart"'),
                                   sum(qq * p for _, _, _, _, qq, p, _ in ORDERS))
            self.assertEqual(q('SELECT COUNT(DISTINCT "orders__order_id") FROM "Extract"."kpi_mart"'), len(ORDERS))
            months = q("SELECT COUNT(DISTINCT \"period\") FROM \"Extract\".\"kpi_mart\" WHERE \"fact\" = 'orders'")
            self.assertEqual(months, 3)
        with open(os.path.join(folder, "semantic_plan.json"), encoding="utf-8") as fh:
            mp = json.load(fh)
        # the dashboards see the summary table's own columns
        self.assertEqual({f["label"]: f["stars"]["kpi_mart"]["column"] for f in mp["filters"]},
                         {"Order period": "period", "Region": "region", "Category": "category"})
        self.assertEqual(mp["dashboards"][0]["visuals"][1]["by"], ["region", "category"])


if __name__ == "__main__":
    unittest.main()
