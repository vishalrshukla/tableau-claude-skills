"""Tests for data sources saved by Tableau Desktop: fields that exist only in <metadata-records>, and the
feature-flag alternates (_.fcp.*) that such files carry.

    python -m unittest discover -s tests          (from the skill folder)

The guarantee tested here is additive-only: a data source without a metadata block (everything the data-source skills
write) is read exactly as before.
"""
import glob
import os
import shutil
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
sys.path.insert(0, HERE)

from lxml import etree

import analyze
import fixtures
import selection
import validate_twb
from tds_reader import load_datasource
from twb_builder import build_workbook, flatten_feature_flags

try:
    import tableauhyperapi  # noqa: F401
    HAVE_HYPER = True
except ImportError:
    HAVE_HYPER = False

# Shaped like a data source saved by Tableau Desktop: only customised fields are <column>; the rest are described in
# <metadata-records>; feature-flag alternates come in .true / .false pairs.
SAVED_TDS = """<?xml version='1.0' encoding='utf-8' ?>
<datasource formatted-name='Saved' inline='true' source-platform='win' version='18.1' xmlns:user='http://www.tableausoftware.com/xml/user'>
  <document-format-change-manifest>
    <_.fcp.ObjectModelEncapsulateLegacy.true...ObjectModelEncapsulateLegacy />
  </document-format-change-manifest>
  <connection class='federated'>
    <named-connections>
      <named-connection caption='Saved' name='excel-direct.abc'><connection class='excel-direct' filename='C:/data/Saved.xls' /></named-connection>
    </named-connections>
    <_.fcp.ObjectModelEncapsulateLegacy.false...relation connection='excel-direct.abc' name='Orders' table='[Orders$]' type='table' />
    <_.fcp.ObjectModelEncapsulateLegacy.true...relation connection='excel-direct.abc' name='Orders' table='[Orders$]' type='table' />
    <cols>
      <map key='[Sales]' value='[Orders].[Sales]' />
    </cols>
    <metadata-records>
      <metadata-record class='column'><remote-name>Row ID</remote-name><local-name>[Row ID]</local-name><parent-name>[Orders]</parent-name><local-type>integer</local-type><aggregation>Sum</aggregation></metadata-record>
      <metadata-record class='column'><remote-name>Region</remote-name><local-name>[Region]</local-name><parent-name>[Orders]</parent-name><local-type>string</local-type><aggregation>Count</aggregation><_.fcp.ObjectModelEncapsulateLegacy.true...object-id>[Orders_1]</_.fcp.ObjectModelEncapsulateLegacy.true...object-id></metadata-record>
      <metadata-record class='column'><remote-name>Order Date</remote-name><local-name>[Order Date]</local-name><parent-name>[Orders]</parent-name><local-type>date</local-type><aggregation>Year</aggregation></metadata-record>
      <metadata-record class='column'><remote-name>Sales</remote-name><local-name>[Sales]</local-name><parent-name>[Orders]</parent-name><local-type>real</local-type><aggregation>Sum</aggregation></metadata-record>
      <metadata-record class='column'><remote-name>Profit</remote-name><local-name>[Profit]</local-name><parent-name>[Orders]</parent-name><local-type>real</local-type><aggregation>Sum</aggregation></metadata-record>
      <metadata-record class='column'><remote-name>Quantity</remote-name><local-name>[Quantity]</local-name><parent-name>[Orders]</parent-name><local-type>integer</local-type><aggregation>Sum</aggregation></metadata-record>
      <metadata-record class='column'><remote-name>Shape</remote-name><local-name>[Shape]</local-name><parent-name>[Orders]</parent-name><local-type>spatial</local-type><aggregation>Count</aggregation></metadata-record>
      <metadata-record class='column'><remote-name>Row ID</remote-name><local-name>[Row ID]</local-name><parent-name>[Orders]</parent-name><local-type>integer</local-type><aggregation>Sum</aggregation></metadata-record>
      <metadata-record class='capability'><remote-name>ignored</remote-name></metadata-record>
    </metadata-records>
  </connection>
  <aliases enabled='yes' />
  <column caption='Row ID' datatype='integer' name='[Row ID]' role='dimension' type='ordinal' />
  <column caption='Profit Ratio' datatype='real' default-format='p0.0%' name='[Calculation_1]' role='measure' type='quantitative'><calculation class='tableau' formula='SUM([Profit]) / SUM([Sales])' /></column>
  <layout dim-ordering='alphabetic' measure-ordering='alphabetic' show-structure='true' _.fcp.SchemaViewerObjectModel.false...dim-percentage='0.5' _.fcp.SchemaViewerObjectModel.false...measure-percentage='0.4' />
</datasource>
"""


class MetadataFields(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="tdev_saved_")
        cls.path = os.path.join(cls.tmp, "Saved.tds")
        with open(cls.path, "w", encoding="utf-8") as fh:
            fh.write(SAVED_TDS)
        cls.model = load_datasource(cls.path)
        cls.catalog = analyze.build_catalog(cls.model)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_metadata_fields_are_added_after_the_explicit_columns(self):
        names = [f.name for f in self.model.fields]
        self.assertEqual(names[:2], ["[Row ID]", "[Calculation_1]"])        # explicit <column>s come first, untouched
        self.assertEqual(names[2:], ["[Region]", "[Order Date]", "[Sales]", "[Profit]", "[Quantity]"])
        self.assertEqual(self.model.metadata_field_count, 5)

    def test_explicit_column_wins_over_metadata(self):
        f = self.model.by_name["[Row ID]"]
        self.assertEqual((f.role, f.type, f.caption), ("dimension", "ordinal", "Row ID"))   # metadata says Sum -> measure

    def test_role_and_type_follow_tableau_defaults(self):
        got = {n: (f.datatype, f.role, f.type) for n, f in self.model.by_name.items()
               if n in ("[Region]", "[Order Date]", "[Sales]", "[Quantity]")}
        self.assertEqual(got, {"[Region]": ("string", "dimension", "nominal"),
                               "[Order Date]": ("date", "dimension", "ordinal"),
                               "[Sales]": ("real", "measure", "quantitative"),
                               "[Quantity]": ("integer", "measure", "quantitative")})

    def test_unsupported_types_and_other_record_classes_are_skipped(self):
        self.assertNotIn("[Shape]", self.model.by_name)                      # local-type 'spatial'
        self.assertEqual(len([f for f in self.model.fields if f.name == "[Row ID]"]), 1)

    def test_table_comes_from_cols_map_or_parent(self):
        sales, region = self.model.by_name["[Sales]"], self.model.by_name["[Region]"]
        self.assertEqual((sales.table, sales.physical), ("Orders", "Sales"))
        self.assertEqual((region.table, region.physical), ("Orders", "Region"))

    def test_catalog_uses_the_metadata_fields(self):
        self.assertEqual([k["name"] for k in self.catalog["kpis"]], ["Profit Ratio"])
        self.assertEqual([d["field"] for d in self.catalog["dates"]], ["[Order Date]"])
        self.assertIn("[Region]", [d["field"] for d in self.catalog["dimensions"]])
        with_base = analyze.build_catalog(self.model, include_base_measures=True)
        self.assertEqual([k["name"] for k in with_base["kpis"]],
                         ["Profit Ratio", "Total Sales", "Total Profit", "Total Quantity"])

    @unittest.skipUnless(HAVE_HYPER, "tableauhyperapi not installed")
    def test_data_sources_without_a_metadata_block_are_untouched(self):
        tmp = tempfile.mkdtemp(prefix="tdev_plain_")
        try:
            m = load_datasource(fixtures.make_tdsx(tmp))
            self.assertEqual(m.metadata_field_count, 0)
            self.assertEqual(len(m.fields), 23)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class FeatureFlags(unittest.TestCase):
    def test_alternates_are_flattened_to_the_legacy_layout(self):
        root = etree.fromstring(SAVED_TDS.encode("utf-8"))
        root.remove(root.find("document-format-change-manifest"))   # the workbook builder drops this .tds-level block itself
        flatten_feature_flags(root)
        self.assertNotIn("_.fcp", etree.tostring(root, encoding="unicode"))
        self.assertEqual([c.tag for c in root.find("connection")], ["named-connections", "relation", "cols", "metadata-records"])
        self.assertEqual(root.find("layout").get("dim-percentage"), "0.5")   # .false attribute kept, renamed
        self.assertIsNone(root.find(".//object-id"))                          # .true element dropped

    def test_no_op_without_flags(self):
        root = etree.fromstring(fixtures.make_tds_text().encode("utf-8"))
        before = etree.tostring(root)
        flatten_feature_flags(root)
        self.assertEqual(before, etree.tostring(root))


class WorkbookFromSavedDataSource(unittest.TestCase):
    def test_builds_validates_and_carries_no_flags(self):
        tmp = tempfile.mkdtemp(prefix="tdev_saved_wb_")
        try:
            path = os.path.join(tmp, "Saved.tds")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(SAVED_TDS)
            model = load_datasource(path)
            cat = analyze.build_catalog(model, include_base_measures=True)
            sel = selection.selection_from_cli(cat, "all", "Region", ["Order Date:month"])
            xml, sheets, _ = build_workbook(model, selection.resolve_plan(cat, sel))
            self.assertNotIn("_.fcp", xml)
            self.assertIn("[sum:Sales:qk]", xml)                   # [Sales] exists only in the metadata block
            self.assertIn("[tmn:Order Date:qk]", xml)
            res = validate_twb.validate(xml.encode("utf-8"))
            self.assertEqual(res["errors"], [], res["errors"][:3])
            self.assertEqual(res["warnings"], [])                  # no false "unknown field [Sales]"
            self.assertEqual(len(sheets), 4 * (1 + 1 + 1))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def _tableau_superstore():
    found = sorted(glob.glob(r"C:\Program Files\Tableau\Tableau 20*\defaults\Datasources\Sample - Superstore.tds"))
    return found[-1] if found else None


@unittest.skipUnless(_tableau_superstore(), "Tableau Desktop's Sample - Superstore.tds is not installed")
class RealTableauSavedFile(unittest.TestCase):
    def test_superstore(self):
        m = load_datasource(_tableau_superstore())
        self.assertGreater(m.metadata_field_count, 8)
        for n in ("[Sales]", "[Order Date]", "[Quantity]", "[Segment]"):
            self.assertIn(n, m.by_name)
        cat = analyze.build_catalog(m, include_base_measures=True)
        self.assertIn("Profit Ratio", [k["name"] for k in cat["kpis"]])
        self.assertEqual(cat["dates"][0]["field"], "[Order Date]")
        sel = selection.selection_from_cli(cat, "all", "Region,Category", ["Order Date:month"])
        xml, _sheets, _ = build_workbook(m, selection.resolve_plan(cat, sel))
        res = validate_twb.validate(xml.encode("utf-8"))
        self.assertEqual(res["errors"], [], res["errors"][:3])
        self.assertNotIn("_.fcp", xml)


if __name__ == "__main__":
    unittest.main()
