"""
Shared helpers for type inference and name sanitizing, used by build_hyper.py
and build_tds.py so the two stay consistent about column types.
"""
import re
import pandas as pd
from tableauhyperapi import SqlType, TableDefinition


def sanitize_identifier(name):
    """Make a string safe to use as a Hyper/Tableau table or column identifier."""
    name = str(name).strip()
    name = re.sub(r"[^A-Za-z0-9_ ]", "_", name)
    return name


def try_parse_dates(df, min_success_ratio=0.9):
    """
    Attempt to convert object/string columns that look date-like into real
    datetime columns, so they come through as Tableau date/datetime fields
    instead of plain strings. Only converts a column if most non-null values
    parse successfully, to avoid mangling a genuinely text column that just
    happens to contain a few date-like strings.
    """
    for col in df.columns:
        if not pd.api.types.is_object_dtype(df[col]) and not pd.api.types.is_string_dtype(df[col]):
            continue
        non_null = df[col].dropna()
        if non_null.empty:
            continue
        parsed = pd.to_datetime(non_null, errors="coerce", format="mixed")
        success_ratio = parsed.notna().mean()
        if success_ratio >= min_success_ratio:
            df[col] = pd.to_datetime(df[col], errors="coerce", format="mixed")
    return df


def pandas_dtype_to_hyper(series):
    """Map a pandas Series' dtype to a Hyper SqlType. Falls back to text for
    anything ambiguous — better to import as text and let the user fix a
    column type in Tableau than to silently corrupt data by guessing wrong."""
    dtype = series.dtype
    if pd.api.types.is_bool_dtype(dtype):
        return SqlType.bool(), "boolean", "dimension", "nominal"
    if pd.api.types.is_integer_dtype(dtype):
        return SqlType.big_int(), "integer", "measure", "quantitative"
    if pd.api.types.is_float_dtype(dtype):
        return SqlType.double(), "real", "measure", "quantitative"
    if pd.api.types.is_datetime64_any_dtype(dtype):
        # If every non-null timestamp is exactly midnight, treat as a plain date.
        non_null = series.dropna()
        if len(non_null) and (non_null.dt.time == pd.Timestamp("00:00:00").time()).all():
            return SqlType.date(), "date", "dimension", "ordinal"
        return SqlType.timestamp(), "datetime", "dimension", "ordinal"
    return SqlType.text(), "string", "dimension", "nominal"


def coerce_value(value, hyper_type):
    """Convert a pandas cell to something the Hyper Inserter accepts, handling NaN/NaT -> None."""
    if pd.isna(value):
        return None
    if hyper_type == SqlType.big_int():
        return int(value)
    if hyper_type == SqlType.double():
        return float(value)
    if hyper_type == SqlType.bool():
        return bool(value)
    return value


def infer_table_definition(df, table_name, schema_name="Extract"):
    """
    Build a Hyper TableDefinition plus per-column Tableau metadata for a dataframe.

    Returns (TableDefinition, columns_meta) where columns_meta is a list of
    dicts: {name, hyper_type, tableau_datatype, role, type}
    """
    from tableauhyperapi import TableName

    columns = []
    columns_meta = []
    for col in df.columns:
        clean_name = sanitize_identifier(col)
        hyper_type, tableau_datatype, role, semantic_type = pandas_dtype_to_hyper(df[col])
        columns.append(TableDefinition.Column(clean_name, hyper_type))
        columns_meta.append({
            "name": clean_name,
            "original_name": col,
            "hyper_type": hyper_type,
            "tableau_datatype": tableau_datatype,
            "role": role,
            "type": semantic_type,
        })

    table_def = TableDefinition(
        table_name=TableName(schema_name, sanitize_identifier(table_name)),
        columns=columns,
    )
    return table_def, columns_meta


def load_source_file(path, sheet=None):
    """Load a CSV, Excel, or JSON file into a DataFrame. For Excel with no
    sheet specified and multiple sheets present, returns a dict of {sheet_name: df}
    instead of a single DataFrame — caller should handle both cases."""
    lower = path.lower()
    if lower.endswith(".csv"):
        return pd.read_csv(path)
    if lower.endswith((".xlsx", ".xls")):
        if sheet:
            return pd.read_excel(path, sheet_name=sheet)
        xl = pd.ExcelFile(path)
        if len(xl.sheet_names) == 1:
            return pd.read_excel(path, sheet_name=xl.sheet_names[0])
        return {name: pd.read_excel(path, sheet_name=name) for name in xl.sheet_names}
    if lower.endswith(".json"):
        return pd.read_json(path)
    if lower.endswith(".pkl"):
        # only for frames this toolkit staged itself (paged database reads); never a user file
        return pd.read_pickle(path)
    raise ValueError(f"Unsupported file type: {path}")


def load_and_prepare(path, sheet=None):
    """load_source_file + date detection, for the common single-table case."""
    df = load_source_file(path, sheet)
    if isinstance(df, dict):
        return {name: try_parse_dates(d) for name, d in df.items()}
    return try_parse_dates(df)
