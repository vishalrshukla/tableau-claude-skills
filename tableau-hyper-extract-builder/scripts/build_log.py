#!/usr/bin/env python3
"""
Collects everything that happens during a run_build.py run and renders it as
a single human-readable text log: per-table record counts, the full column
inventory (existing + new/derived, each with its description or formula and
grain), ERD relationships (reference only), warnings, and errors. This is
the "testing output" deliverable alongside the .hyper file.
"""
import datetime


class BuildLog:
    def __init__(self):
        self.source_description = None
        self.erd_status = None          # "not_needed" | "missing" | list of relationship dicts
        self.tables = []                # [{name, status, row_count, source_cols, derived_cols, message}]
        self.columns_by_table = {}      # table -> [ {column, new, ...} ] in the order documented/derived
        self.warnings = []
        self.errors = []
        self.output_path = None
        self.tdsx_path = None           # the joined, ready-to-open package, when one could be built
        self.denormalized = None        # (base_table, [included_tables]), when tables got flattened into one
        self.documented_kpis = []       # KPIs documented but not materialized as extract columns

    # ---- collection ----

    def set_source(self, description):
        self.source_description = description

    def set_erd_not_needed(self):
        self.erd_status = "not_needed"

    def set_erd_missing(self):
        self.erd_status = "missing"

    def set_erd_relationships(self, relationships):
        self.erd_status = relationships  # list, possibly empty

    def add_warning(self, msg):
        self.warnings.append(msg)

    def add_error(self, msg):
        self.errors.append(msg)

    def add_table_result(self, name, status, row_count=None, source_cols=None, derived_cols=0, message=None):
        self.tables.append({
            "name": name, "status": status, "row_count": row_count,
            "source_cols": source_cols, "derived_cols": derived_cols, "message": message,
        })
        if status == "error" and message:
            self.add_error(f"table '{name}': {message}")
        elif status == "warning" and message:
            self.add_warning(f"table '{name}': {message}")

    def add_existing_column(self, table, column, description):
        self.columns_by_table.setdefault(table, []).append({
            "column": column, "new": False, "description": description,
        })

    def add_derived_column(self, table, column, grain, definition, status, detail_note=None, message=None):
        self.columns_by_table.setdefault(table, []).append({
            "column": column, "new": True, "grain": grain, "definition": definition,
            "status": status, "detail_note": detail_note, "message": message,
        })
        if status == "error":
            self.add_error(f"derived column '{table}.{column}': {message}")

    def set_output_path(self, path):
        self.output_path = path

    def set_tdsx_path(self, path):
        self.tdsx_path = path

    def set_denormalized(self, base_table, included_tables):
        self.denormalized = (base_table, included_tables)

    def add_documented_kpi(self, kpi_id, name, formula, definition, grain, required_fields, reason):
        self.documented_kpis.append({
            "kpi_id": kpi_id, "name": name, "formula": formula, "definition": definition,
            "grain": grain, "required_fields": required_fields, "reason": reason,
        })

    # ---- rendering ----

    def render_text(self):
        lines = []
        lines.append("Tableau Hyper Build Log")
        lines.append(f"Generated: {datetime.datetime.now().isoformat(timespec='seconds')}")
        lines.append(f"Source: {self.source_description or '(unknown)'}")
        lines.extend(self._render_erd_section())
        if self.denormalized:
            base_table, included = self.denormalized
            lines.append("")
            lines.append(
                f"Denormalized {len(included)} tables into one flat table '{base_table}' "
                f"({', '.join(included)}), joined via the ERD relationships above -- opens directly "
                "in Tableau as one ready-to-use table, no relationship setup needed."
            )
        lines.append("")
        lines.append("=== Tables ===")
        lines.extend(self._render_tables_section())
        lines.append("")
        lines.extend(self._render_columns_sections())
        if self.documented_kpis:
            lines.append("")
            lines.extend(self._render_documented_kpis_section())
        lines.append("")
        lines.append(f"=== Warnings ({len(self.warnings)}) ===")
        lines.extend([f"- {w}" for w in self.warnings] or ["(none)"])
        lines.append("")
        lines.append(f"=== Errors ({len(self.errors)}) ===")
        lines.extend([f"- {e}" for e in self.errors] or ["(none)"])
        lines.append("")
        lines.extend(self._render_summary())
        return "\n".join(lines) + "\n"

    def _render_erd_section(self):
        if self.erd_status == "not_needed":
            return ["ERD: not needed (single table)"]
        if self.erd_status == "missing" or self.erd_status is None:
            return ["ERD: none provided -- relationships between tables are undocumented"]
        rels = self.erd_status
        out = ["ERD relationships detected -- embedded in the .hyper as ASSUMED PRIMARY KEY/",
               "FOREIGN KEY constraints, and baked into the .tds as real joins:"]
        if not rels:
            out.append("  (none)")
        for r in rels:
            desc = f"  [{r['description']}]" if r.get("description") else ""
            out.append(
                f"  {r['from_table']}.{r['from_column']} -> {r['to_table']}.{r['to_column']} "
                f"({r['join_type']}){desc}"
            )
        return out

    def _render_tables_section(self):
        if not self.tables:
            return ["(no tables processed)"]
        name_w = max(len(t["name"]) for t in self.tables) + 2
        status_w = 8
        out = []
        for t in self.tables:
            name = t["name"].ljust(name_w)
            status = t["status"].upper().ljust(status_w)
            if t["status"] == "error":
                out.append(f"{name}{status}{t['message']}")
            else:
                cols_note = ""
                if t["source_cols"] is not None:
                    total_cols = t["source_cols"] + (t["derived_cols"] or 0)
                    cols_note = f"   {total_cols} columns ({t['source_cols']} source + {t['derived_cols']} derived)"
                warn_note = f"   {t['message']}" if t["status"] == "warning" and t["message"] else ""
                out.append(f"{name}{status}{t['row_count']:,} rows{cols_note}{warn_note}")
        return out

    def _render_columns_sections(self):
        out = []
        for table, cols in self.columns_by_table.items():
            out.append(f"=== Columns -- {table} ===")
            name_w = max(len(c["column"]) for c in cols) + 2
            for c in cols:
                name = c["column"].ljust(name_w)
                if not c["new"]:
                    desc = c["description"] or "(no description in data dictionary)"
                    out.append(f"{name}existing   {desc}")
                else:
                    tag = "NEW" if c["status"] == "ok" else "NEW (FAILED)"
                    grain = c["grain"] or "(grain not stated)"
                    out.append(f"{name}{tag:13}{grain}")
                    detail = c["definition"] or ""
                    if c["status"] == "ok" and c.get("detail_note"):
                        detail = f"{detail}  [{c['detail_note']}]"
                    if c["status"] == "error":
                        detail = f"{detail}  ERROR: {c['message']}"
                    out.append(f"{' ' * name_w}{detail}")
            out.append("")
        return out

    def _render_documented_kpis_section(self):
        out = [
            f"=== Documented KPIs, not materialized as extract columns ({len(self.documented_kpis)}) ===",
            "These are recommended as Tableau calculated fields against the joined data",
            "model, not pre-computed extract columns -- see the reason on each.",
            "",
        ]
        for k in self.documented_kpis:
            out.append(f"{k['kpi_id']}: {k['name']}  [grain: {k['grain']}]")
            out.append(f"  formula:   {k['formula']}")
            out.append(f"  definition: {k['definition']}")
            out.append(f"  requires:  {k['required_fields']}")
            out.append(f"  why not materialized: {k['reason']}")
            out.append("")
        return out

    def _render_summary(self):
        ok_tables = [t for t in self.tables if t["status"] in ("ok", "warning")]
        total_tables = len(self.tables)
        total_rows = sum(t["row_count"] or 0 for t in ok_tables)
        derived_ok = sum(
            1 for cols in self.columns_by_table.values() for c in cols
            if c["new"] and c["status"] == "ok"
        )
        out = ["=== Summary ==="]
        out.append(
            f"{len(ok_tables)} of {total_tables} table(s) extracted successfully "
            f"({total_rows:,} total rows, {derived_ok} derived column(s) added)"
        )
        if self.denormalized:
            out.append(f"Open in Tableau: {self.tdsx_path or self.output_path}  "
                       "(one flat table, already denormalized -- opens ready to use, no relating needed)")
        elif self.tdsx_path:
            out.append(f"Open in Tableau: {self.tdsx_path}  (joined -- all tables already related)")
            out.append(f"Raw extract: {self.output_path}  (tables carry ASSUMED PRIMARY KEY/FOREIGN KEY "
                       "constraints, so Tableau 2021.4+ can build the relationships itself from those "
                       "even opened directly -- the .tdsx is still the more portable, one-file option)")
        elif self.output_path:
            out.append(f"Output: {self.output_path}  (no .tds/.tdsx built -- see Warnings for why; "
                        "tables carry ASSUMED PRIMARY KEY/FOREIGN KEY constraints for Tableau 2021.4+ "
                        "to build relationships from directly, but this hasn't been confirmed to work "
                        "the same way opened without a .tds)")
        return out

    def write(self, path):
        with open(path, "w", encoding="utf-8") as f:
            f.write(self.render_text())
