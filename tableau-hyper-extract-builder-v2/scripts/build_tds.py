#!/usr/bin/env python3
"""
Generate a Tableau .tds pointing at a .hyper extract this skill just built,
with the ERD's joins baked in as the connection's join tree. This is what
makes the extract actually usable on its own: a .hyper file carries no join
metadata by itself (tables just sit side by side in the Extract schema), so
opening one directly in Tableau shows disconnected tables with an empty
canvas until someone manually relates every one of them by hand. A .tds on
top fixes that -- open it and everything is already joined and ready.

Three modes:
  extract    (build_tds()) -- points at a .hyper this skill built; reads
             <hyper_file>.schema.json for per-table column metadata.
  live-db    (mode_live_db()) -- connects straight to the database, no
             extract at all; columns come from a live zero-row introspection
             query. Adapted from the tableau-datasource-builder skill's
             mode_live_db/introspect_db_columns.
  live-file  (mode_live_file()) -- connects straight to CSV files
             (class='textscan'), no extract. Adapted from that skill's
             mode_live_file. Live Excel/JSON connections aren't attempted --
             see references/tds-xml-format.md for why.

In every mode, joins come from erd.json (produced by parse_erd.py), via the
same build_join_tree()/dedupe_columns() regardless of mode.

Usage:
    python build_tds.py --hyper output.hyper --erd erd.json -o output.tds
    python build_tds.py --hyper output.hyper --single-table orders -o output.tds

See build_live_tds.py for the live-db/live-file entry point.
"""
import argparse
import json
import os
import uuid
from xml.sax.saxutils import quoteattr


def esc(s):
    """Returns a properly quoted+escaped XML attribute value, e.g. esc("a&b") -> '"a&amp;b"'."""
    return quoteattr(str(s))


def build_join_tree(tables, relationships, table_ref_xml_fn):
    """
    Incrementally builds a nested <relation type='join'> tree covering all
    tables, using relationships to decide how each new table attaches to the
    ones already joined. Tableau joins are binary, so N tables need N-1
    nested joins; this walks the relationship list and grows one connected
    tree (extra relationships beyond a spanning tree are ignored, since a
    table pair can only be joined once in this simple model).
    """
    remaining_tables = set(tables)
    remaining_rels = list(relationships)

    if not remaining_rels:
        raise ValueError("No relationships to build a join from, but more than one table was given.")

    first = remaining_rels.pop(0)
    tree = {
        "tables_covered": {first["from_table"], first["to_table"]},
        "rel": first,
        "left": table_ref_xml_fn(first["from_table"]),
        "right": table_ref_xml_fn(first["to_table"]),
    }
    covered = tree["tables_covered"]

    def render(node):
        if isinstance(node, str):
            return node
        return (
            f"<relation join='{node['rel']['join_type']}' type='join'>"
            f"<clause type='join'><expression op='='>"
            f"<expression op='[{node['rel']['from_table']}].[{node['rel']['from_column']}]' />"
            f"<expression op='[{node['rel']['to_table']}].[{node['rel']['to_column']}]' />"
            f"</expression></clause>"
            f"{node['left'] if isinstance(node['left'], str) else render(node['left'])}"
            f"{node['right'] if isinstance(node['right'], str) else render(node['right'])}"
            f"</relation>"
        )

    joined_so_far = tree
    while remaining_tables - covered:
        progressed = False
        for i, rel in enumerate(remaining_rels):
            if rel["from_table"] in covered and rel["to_table"] not in covered:
                joined_so_far = {"rel": rel, "left": joined_so_far, "right": table_ref_xml_fn(rel["to_table"])}
                covered = covered | {rel["to_table"]}
                remaining_rels.pop(i)
                progressed = True
                break
            if rel["to_table"] in covered and rel["from_table"] not in covered:
                joined_so_far = {"rel": rel, "left": joined_so_far, "right": table_ref_xml_fn(rel["from_table"])}
                covered = covered | {rel["from_table"]}
                remaining_rels.pop(i)
                progressed = True
                break
        if not progressed:
            missing = remaining_tables - covered
            raise ValueError(
                f"ERD doesn't connect these table(s) to the rest: {missing}. "
                "Add a relationship row for them, or drop them from the build."
            )

    return render(joined_so_far)


def dedupe_columns(columns_with_table):
    """columns_with_table: [(table_name, col_meta), ...] in table order.
    A classic multi-table join flattens into ONE column namespace, but real
    schemas routinely repeat a column name across tables (every foreign key
    does, by definition -- e.g. warehouse_id living on warehouse, bin_master,
    AND inventory_balance). Left as-is, that produces multiple <column> tags
    with the same name attribute, which Tableau reports as an invalid join
    rather than resolving on its own. First occurrence of a name keeps it;
    later occurrences get suffixed with their table name, on both the
    internal name and the display caption.

    Every returned dict also carries 'source_table' (which physical table
    it came from) and 'caption' (display name), and 'original_name' is left
    untouched as the *true physical column name* -- needed by cols_section()
    to map each (possibly renamed) field back to what it actually binds to.
    Confirmed against a real Tableau-generated .tds: a renamed field with no
    such mapping either fails to resolve or breaks the join it's part of,
    even though nothing else about it is wrong -- disambiguating the name
    alone isn't sufficient."""
    seen = {}
    result = []
    for table_name, col in columns_with_table:
        name = col["name"]
        augmented = dict(col)
        augmented["source_table"] = table_name
        if name not in seen:
            seen[name] = table_name
            augmented["caption"] = col.get("original_name", name)
        else:
            augmented["name"] = f"{name}_{table_name}"
            augmented["caption"] = f"{col.get('original_name', name)} ({table_name})"
        result.append(augmented)
    return result


def column_tags(columns_meta):
    tags = []
    for col in columns_meta:
        caption = col.get("caption", col.get("original_name", col["name"]))
        tags.append(
            f"<column caption={esc(caption)} "
            f"datatype={esc(col['tableau_datatype'])} "
            f"name={esc('[' + col['name'] + ']')} "
            f"role={esc(col['role'])} type={esc(col['type'])} />"
        )
    return "\n".join(tags)


def cols_section(columns_meta):
    """<cols>, inside <connection> after the <relation> tree: maps each
    datasource-level field name back to its real physical column,
    '[SourceTable].[PhysicalColumnName]'. Required for every field in a
    multi-table (joined) data source, not just the renamed/deduped ones --
    confirmed against a real Tableau-generated .tds (Amsterdam city-data
    City.tds) which maps every single field this way, including ones with
    no name collision at all. Single-table columns (no 'source_table', e.g.
    a --single-table build) don't need it."""
    maps = []
    for col in columns_meta:
        source_table = col.get("source_table")
        if not source_table:
            continue
        physical = col.get("original_name", col["name"])
        maps.append(
            f"<map key={esc('[' + col['name'] + ']')} "
            f"value={esc('[' + source_table + '].[' + physical + ']')} />"
        )
    if not maps:
        return ""
    return "<cols>\n" + "\n".join(maps) + "\n</cols>"


def _assemble_tds(formatted_name, named_connection_block, relation_xml, all_columns, out_path):
    cols_xml = cols_section(all_columns)
    tds = f"""<?xml version='1.0' encoding='utf-8' ?>
<datasource formatted-name={esc(formatted_name)} inline='true' version='18.1' xmlns:user='http://www.tableausoftware.com/xml/user'>
  <connection class='federated'>
    <named-connections>
      {named_connection_block}
    </named-connections>
    {relation_xml}
    {cols_xml}
  </connection>
  <aliases enabled='yes' />
  {column_tags(all_columns)}
</datasource>
"""
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(tds)
    return tds


def _sample_query(db_type, qualified, n=200):
    if db_type == "postgres":
        return f"SELECT * FROM {qualified} LIMIT {n}"
    if db_type == "oracle":
        return f"SELECT * FROM {qualified} FETCH FIRST {n} ROWS ONLY"
    if db_type == "sqlserver":
        return f"SELECT TOP {n} * FROM {qualified}"
    raise ValueError(f"unsupported db_type '{db_type}'")


def introspect_db_columns(db_type, cfg, schema, table_name):
    """Column names AND types, from a small sample of real rows (not a
    zero-row query -- Tableau does NOT re-infer a field's role/datatype from
    the live source on its own; it takes what's declared here as
    authoritative. A zero-row query has no values to type-infer from, so
    everything came out generically string/dimension, which meant every
    numeric column showed up as a dimension instead of a measure -- a real,
    user-reported bug, not a cosmetic one. Reuses the exact same
    pandas_dtype_to_hyper() type inference the live-file path already uses,
    for consistent behavior between both source types."""
    import db_connect
    import pandas as pd
    from schema_utils import pandas_dtype_to_hyper, sanitize_identifier, try_parse_dates

    conn = db_connect.connect(db_type, cfg)
    try:
        qualified = f'"{schema}"."{table_name}"' if schema else f'"{table_name}"'
        df_sample = pd.read_sql(_sample_query(db_type, qualified), conn)
    finally:
        conn.close()

    df_sample = try_parse_dates(df_sample)
    cols_meta = []
    for col in df_sample.columns:
        _, tableau_datatype, role, semantic_type = pandas_dtype_to_hyper(df_sample[col])
        cols_meta.append({
            "name": sanitize_identifier(col), "original_name": col,
            "tableau_datatype": tableau_datatype, "role": role, "type": semantic_type,
        })
    return cols_meta


def mode_live_db(env_path, requested_tables, erd, single_table, out_path):
    """A live connection straight to the database -- no extract, no .hyper.
    Returns (tds_content, tables_used, errors); errors is a list of
    (table_name, message) for any table that couldn't be introspected. The
    join tree is built over whatever tables were successfully introspected;
    if that leaves the ERD unable to connect them all, build_join_tree
    raises, same as extract mode."""
    import load_source
    import db_connect

    source = load_source.load_source_config(env_path)
    if source["source_type"] != "database":
        raise ValueError(f"{env_path} resolves to SOURCE_TYPE=files -- use mode_live_file instead")
    db_type, cfg, schema = source["db_type"], source["cfg"], source.get("schema")

    columns_by_table = {}
    errors = []
    for table_name in requested_tables:
        try:
            columns_by_table[table_name] = introspect_db_columns(db_type, cfg, schema, table_name)
        except Exception as e:
            errors.append((table_name, str(e)))

    if single_table:
        if single_table not in columns_by_table:
            raise ValueError(f"could not introspect '{single_table}': {dict(errors).get(single_table)}")
    elif not columns_by_table:
        raise ValueError(f"could not introspect any requested table: {errors}")

    named_conn_id = f"{db_type}." + uuid.uuid4().hex[:8]
    attrs = db_connect.public_connection_attrs(db_type, cfg)

    def table_ref(table_name):
        qualified_ref = f"[{schema}].[{table_name}]" if schema else f"[{table_name}]"
        return (
            f"<relation connection='{named_conn_id}' name={esc(table_name)} "
            f"table={esc(qualified_ref)} type='table' />"
        )

    if single_table:
        relation_xml = table_ref(single_table)
        all_columns = columns_by_table[single_table]
        tables_used = [single_table]
    else:
        tables = [t for t in erd["tables"] if t in columns_by_table]
        relationships = [r for r in erd["relationships"]
                          if r["from_table"] in columns_by_table and r["to_table"] in columns_by_table]
        relation_xml = build_join_tree(tables, relationships, table_ref)
        all_columns = dedupe_columns([(t, c) for t in tables for c in columns_by_table[t]])
        tables_used = tables

    attr_xml = " ".join(f"{k}={esc(v)}" for k, v in attrs.items())
    named_connection_block = (
        f"<named-connection name='{named_conn_id}' caption={esc(attrs.get('dbname') or attrs.get('service') or db_type)}>"
        f"<connection authentication='sql' class={esc(db_type)} {attr_xml} />"
        f"</named-connection>"
    )

    formatted_name = os.path.splitext(os.path.basename(out_path))[0]
    tds = _assemble_tds(formatted_name, named_connection_block, relation_xml, all_columns, out_path)
    return tds, tables_used, errors


def sample_csv_columns(files_dir, table_name):
    """Adapted from the tableau-datasource-builder skill's mode_live_file:
    sample a CSV's first 200 rows to infer column types for the field list
    -- this is just a hint for Tableau's field list, not authoritative."""
    import pandas as pd
    from schema_utils import pandas_dtype_to_hyper, sanitize_identifier, try_parse_dates

    filename = table_name if table_name.lower().endswith(".csv") else table_name + ".csv"
    df_sample = pd.read_csv(os.path.join(files_dir, filename), nrows=200)
    df_sample = try_parse_dates(df_sample)
    cols_meta = []
    for col in df_sample.columns:
        _, tableau_datatype, role, semantic_type = pandas_dtype_to_hyper(df_sample[col])
        cols_meta.append({
            "name": sanitize_identifier(col), "original_name": col,
            "tableau_datatype": tableau_datatype, "role": role, "type": semantic_type,
        })
    return cols_meta


def mode_live_file(files_dir, requested_tables, erd, single_table, out_path):
    """A live connection straight to CSV files (class='textscan') -- no
    extract, no .hyper. Live Excel/JSON connections aren't attempted here;
    see references/tds-xml-format.md for why (finicky, undocumented
    attribute requirements that fail silently in Tableau -- extract first
    for those instead). Returns (tds_content, tables_used, errors)."""
    columns_by_table = {}
    errors = []
    for table_name in requested_tables:
        try:
            columns_by_table[table_name] = sample_csv_columns(files_dir, table_name)
        except Exception as e:
            errors.append((table_name, str(e)))

    if single_table:
        if single_table not in columns_by_table:
            raise ValueError(f"could not read '{single_table}': {dict(errors).get(single_table)}")
    elif not columns_by_table:
        raise ValueError(f"could not read any requested table: {errors}")

    named_conn_id = "textscan." + uuid.uuid4().hex[:8]

    def table_ref(table_name):
        filename = table_name if table_name.lower().endswith(".csv") else table_name + ".csv"
        table_key = os.path.splitext(filename)[0]
        return (
            f"<relation connection='{named_conn_id}' name={esc(filename)} "
            f"table={esc('[' + table_key + '#csv]')} type='table' />"
        )

    if single_table:
        relation_xml = table_ref(single_table)
        all_columns = columns_by_table[single_table]
        tables_used = [single_table]
    else:
        tables = [t for t in erd["tables"] if t in columns_by_table]
        relationships = [r for r in erd["relationships"]
                          if r["from_table"] in columns_by_table and r["to_table"] in columns_by_table]
        relation_xml = build_join_tree(tables, relationships, table_ref)
        all_columns = dedupe_columns([(t, c) for t in tables for c in columns_by_table[t]])
        tables_used = tables

    named_connection_block = (
        f"<named-connection name='{named_conn_id}' caption={esc(os.path.basename(files_dir))}>"
        f"<connection class='textscan' directory={esc(files_dir)} filename='' password='' server='' />"
        f"</named-connection>"
    )

    formatted_name = os.path.splitext(os.path.basename(out_path))[0]
    tds = _assemble_tds(formatted_name, named_connection_block, relation_xml, all_columns, out_path)
    return tds, tables_used, errors


def build_tds(hyper_path, erd, single_table, out_path):
    """erd is the parsed erd.json dict, or None for a single-table build.
    Returns the .tds content (also written to out_path)."""
    schema_path = hyper_path + ".schema.json"
    with open(schema_path) as f:
        schema = json.load(f)

    rel_filename = os.path.basename(hyper_path)
    named_conn_id = "hyper." + uuid.uuid4().hex[:8]

    def table_ref(table_name):
        meta = schema[table_name]
        return (
            f"<relation connection='{named_conn_id}' name={esc(table_name)} "
            f"table={esc('[Extract].[' + meta['hyper_table_name'] + ']')} type='table' />"
        )

    if single_table:
        relation_xml = table_ref(single_table)
        all_columns = schema[single_table]["columns"]
    else:
        tables = [t for t in erd["tables"] if t in schema]
        relationships = [r for r in erd["relationships"] if r["from_table"] in schema and r["to_table"] in schema]
        relation_xml = build_join_tree(tables, relationships, table_ref)
        all_columns = dedupe_columns([(t, c) for t in tables for c in schema[t]["columns"]])

    named_connection_block = (
        f"<named-connection name='{named_conn_id}' caption={esc(rel_filename)}>"
        f"<connection class='hyper' dbname={esc(rel_filename)} filename={esc(rel_filename)} />"
        f"</named-connection>"
    )

    formatted_name = os.path.splitext(os.path.basename(out_path))[0]
    return _assemble_tds(formatted_name, named_connection_block, relation_xml, all_columns, out_path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hyper", required=True, help="Path to the .hyper file this .tds will point at")
    ap.add_argument("--erd", help="erd.json from parse_erd.py (omit if --single-table)")
    ap.add_argument("--single-table", help="Skip joins; build a single-table data source for this table name")
    ap.add_argument("-o", "--output", required=True)
    args = ap.parse_args()

    erd = None
    if args.erd:
        with open(args.erd) as f:
            erd = json.load(f)
    elif not args.single_table:
        raise SystemExit("Provide either --erd or --single-table")

    build_tds(args.hyper, erd, args.single_table, args.output)
    print(f"Wrote {args.output} (references '{os.path.basename(args.hyper)}' -- keep it alongside "
          f"the .tds, or use build_tdsx.py to package both together)")


if __name__ == "__main__":
    main()
