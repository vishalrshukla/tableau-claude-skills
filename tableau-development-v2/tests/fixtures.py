"""Build a small offline data source for tests: a joined .tds (classic join tree, as the data-source skills
write it) with KPI calculated fields, packaged in a .tdsx together with a synthetic .hyper extract.

    python fixtures.py <out_dir>           # writes Inventory_KPIs.tdsx (+ calcs.json) into out_dir
"""
import datetime
import json
import os
import random
import sys
import zipfile

sys.dont_write_bytecode = True

NAME = "Inventory_KPIs"
HYPER_ARC = "Data/Datasources/inventory_fixture.hyper"

CATEGORIES = [("C1", "Raw Material", "Input"), ("C2", "Packaging", "Input"), ("C3", "Finished Goods", "Output")]
ITEMS = [(f"I{n}", f"Item {n:02d}", CATEGORIES[(n - 1) % 3][0], round(2.5 + n * 1.75, 2)) for n in range(1, 10)]
WAREHOUSES = ["WH1", "WH2", "WH3"]
SNAPSHOTS = [datetime.date(2026, 1, 31), datetime.date(2026, 2, 28), datetime.date(2026, 3, 31)]


def make_hyper(path):
    from tableauhyperapi import (Connection, CreateMode, HyperProcess, Inserter, SqlType, TableDefinition,
                                 TableName, Telemetry)
    if os.path.exists(path):
        os.remove(path)
    rnd = random.Random(7)
    with HyperProcess(Telemetry.DO_NOT_SEND_USAGE_DATA_TO_TABLEAU, parameters={"log_config": ""}) as hp:
        with Connection(hp.endpoint, path, CreateMode.CREATE_AND_REPLACE) as c:
            c.catalog.create_schema("Extract")
            defs = {
                "item_category": [("category_id", SqlType.text()), ("category_name", SqlType.text()), ("category_type", SqlType.text())],
                "item_master": [("item_id", SqlType.text()), ("item_name", SqlType.text()), ("category_id", SqlType.text()), ("standard_cost", SqlType.double())],
                "inventory_balance": [("inventory_id", SqlType.text()), ("item_id", SqlType.text()), ("warehouse_id", SqlType.text()),
                                      ("available_qty", SqlType.double()), ("reserved_qty", SqlType.double()),
                                      ("blocked_qty", SqlType.double()), ("as_of_date", SqlType.date())],
            }
            rows = {
                "item_category": [list(r) for r in CATEGORIES],
                "item_master": [list(r) for r in ITEMS],
                "inventory_balance": [],
            }
            n = 0
            for snap in SNAPSHOTS:
                for it in ITEMS:
                    for wh in WAREHOUSES:
                        n += 1
                        avail = rnd.randint(20, 400)
                        rows["inventory_balance"].append([f"B{n:04d}", it[0], wh, float(avail), float(rnd.randint(0, avail // 3)),
                                                          float(rnd.randint(0, avail // 8)), snap])
            from tableauhyperapi import Date
            for t, cols in defs.items():
                td = TableDefinition(TableName("Extract", t), [TableDefinition.Column(nm, ty) for nm, ty in cols])
                c.catalog.create_table(td)
                with Inserter(c, td) as ins:
                    for r in rows[t]:
                        ins.add_row([Date(v.year, v.month, v.day) if isinstance(v, datetime.date) else v for v in r])
                    ins.execute()


def _calc(caption, internal, formula, datatype="real", role="measure", fmt=None):
    typ = "quantitative" if role == "measure" else "nominal"
    f = f" default-format='{fmt}'" if fmt else ""
    formula = formula.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("'", "&apos;")
    return (f"<column caption='{caption}' datatype='{datatype}'{f} name='[{internal}]' role='{role}' type='{typ}'>"
            f"<calculation class='tableau' formula='{formula}' scope-isolation='false' /></column>")


KPI_CALCS = [
    # (id, caption, internal, formula, datatype, format)
    ("INV001", "Available Inventory Qty", "Calculation_0000000000000001", "SUM([available_qty])", "real", "n#,##0"),
    ("INV002", "Reserved Inventory Qty", "Calculation_0000000000000002", "SUM([reserved_qty])", "real", "n#,##0"),
    ("INV005", "Inventory SKU Count", "Calculation_0000000000000005", "COUNTD(IF [available_qty] > 0 THEN [item_id_inventory_balance] END)", "integer", "n#,##0"),
    ("INV006", "Reserved Inventory %", "Calculation_0000000000000006", "SUM([reserved_qty]) / SUM([available_qty]) * 100", "real", "n#,##0.00"),
    ("INV007", "Blocked Inventory %", "Calculation_0000000000000007", "SUM([blocked_qty]) / SUM([available_qty]) * 100", "real", "n#,##0.00"),
    ("INV012", "Inventory by Category Value", "Calculation_0000000000000012", "{FIXED [category_id] : SUM([available_qty] * [standard_cost])}", "real", "n#,##0"),
    ("INV020", "Inventory Value", "Calculation_0000000000000020", "[available_qty] * [standard_cost]", "real", "n#,##0.00"),
    ("INV021", "Reserved To Available Ratio", "Calculation_0000000000000021",
     "[Calculation_0000000000000002] / [Calculation_0000000000000001]", "real", "p0.0%"),
]
CONSTANT = ("Near Expiry Threshold (Days)", "Calculation_0000000000000099", "30", "integer")


def make_tds_text(hyper_ref=HYPER_ARC, with_kpis=True):
    conn = "hyper.1a2b3c4d"

    def rel(name):
        return f"<relation connection='{conn}' name='{name}' table='[Extract].[{name}]' type='table' />"

    def join(l, r, lt, lc, rt, rc):
        return (f"<relation join='inner' type='join'><clause type='join'><expression op='='>"
                f"<expression op='[{lt}].[{lc}]' /><expression op='[{rt}].[{rc}]' /></expression></clause>{l}{r}</relation>")

    j1 = join(rel("item_category"), rel("item_master"), "item_category", "category_id", "item_master", "category_id")
    j2 = join(j1, rel("inventory_balance"), "item_master", "item_id", "inventory_balance", "item_id")
    fields = [
        # (name, caption, datatype, role, type, table, physical)
        ("category_id", "category_id", "string", "dimension", "nominal", "item_category", "category_id"),
        ("category_name", "category_name", "string", "dimension", "nominal", "item_category", "category_name"),
        ("category_type", "category_type", "string", "dimension", "nominal", "item_category", "category_type"),
        ("item_id", "item_id", "string", "dimension", "nominal", "item_master", "item_id"),
        ("item_name", "item_name", "string", "dimension", "nominal", "item_master", "item_name"),
        ("category_id_item_master", "category_id (item_master)", "string", "dimension", "nominal", "item_master", "category_id"),
        ("standard_cost", "standard_cost", "real", "measure", "quantitative", "item_master", "standard_cost"),
        ("inventory_id", "inventory_id", "string", "dimension", "nominal", "inventory_balance", "inventory_id"),
        ("item_id_inventory_balance", "item_id (inventory_balance)", "string", "dimension", "nominal", "inventory_balance", "item_id"),
        ("warehouse_id", "warehouse_id", "string", "dimension", "nominal", "inventory_balance", "warehouse_id"),
        ("available_qty", "available_qty", "real", "measure", "quantitative", "inventory_balance", "available_qty"),
        ("reserved_qty", "reserved_qty", "real", "measure", "quantitative", "inventory_balance", "reserved_qty"),
        ("blocked_qty", "blocked_qty", "real", "measure", "quantitative", "inventory_balance", "blocked_qty"),
        ("as_of_date", "as_of_date", "date", "dimension", "ordinal", "inventory_balance", "as_of_date"),
    ]
    cols = "\n".join(f"<map key='[{n}]' value='[{t}].[{p}]' />" for n, _c, _d, _r, _t, t, p in fields)
    col_tags = "\n".join(f"<column caption='{c}' datatype='{d}' name='[{n}]' role='{r}' type='{t}' />"
                         for n, c, d, r, t, _tb, _p in fields)
    calc_tags = ""
    if with_kpis:
        calc_tags = "\n".join(_calc(c, i, f, d, "measure", fm) for _id, c, i, f, d, fm in KPI_CALCS)
        calc_tags += "\n" + _calc(CONSTANT[0], CONSTANT[1], CONSTANT[2], CONSTANT[3])
    return f"""<?xml version='1.0' encoding='utf-8' ?>
<datasource formatted-name='{NAME}' inline='true' version='18.1' xmlns:user='http://www.tableausoftware.com/xml/user'>
  <connection class='federated'>
    <named-connections>
      <named-connection name='{conn}' caption='inventory_fixture.hyper'><connection class='hyper' dbname='{hyper_ref}' filename='{hyper_ref}' /></named-connection>
    </named-connections>
    {j2}
    <cols>
{cols}
    </cols>
  </connection>
  <aliases enabled='yes' />
  {col_tags}
{calc_tags}
</datasource>
"""


def make_calcs_json():
    return {"source": "fixture", "calcs": [
        {"kind": "kpi", "id": i, "name": c, "internal_name": n, "status": "ok", "formula": f, "datatype": d,
         "role": "measure", "notes": []} for i, c, n, f, d, _fm in KPI_CALCS
    ] + [{"kind": "constant", "id": None, "name": CONSTANT[0], "internal_name": CONSTANT[1], "status": "ok",
          "formula": CONSTANT[2], "datatype": CONSTANT[3], "role": "measure", "notes": []}]}


def make_tdsx(out_dir, with_kpis=True, name=NAME, write_calcs=True):
    os.makedirs(out_dir, exist_ok=True)
    hyper = os.path.join(out_dir, "inventory_fixture.hyper")
    make_hyper(hyper)
    tdsx = os.path.join(out_dir, f"{name}.tdsx")
    with zipfile.ZipFile(tdsx, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"{name}.tds", make_tds_text(HYPER_ARC, with_kpis))
        z.write(hyper, HYPER_ARC)
    os.remove(hyper)
    if write_calcs and with_kpis:
        with open(os.path.join(out_dir, "calcs.json"), "w", encoding="utf-8") as fh:
            json.dump(make_calcs_json(), fh, indent=1)
    return tdsx


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "."
    print("wrote", make_tdsx(out))
