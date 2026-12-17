# Schema files

- `twb_2026.1.0.xsd` is Tableau's official Tableau Workbook (TWB) schema for
  version 2026.1, copied **unmodified** from
  https://github.com/tableau/tableau-document-schemas (`schemas/2026_1/`).
  Copyright (c) 2024 Salesforce, Inc. Licensed under the Apache License 2.0
  (https://www.apache.org/licenses/LICENSE-2.0).
- `user_attributes.xsd` and `xml_namespace.xsd` are tiny companion schemas
  written for this skill. The official XSD imports the `user:` and `xml:`
  namespaces without saying where their definitions live, so a stock XML
  validator cannot load it. `scripts/validate_twb.py` points those two imports
  at these files in memory; the official file on disk is never edited.

The schema checks structure only (element names, order, attribute types). It
does not check calculated-field formulas, connection attributes, or
cross-references between sheets, and it cannot promise Tableau will open the
file. `validate_twb.py` adds its own cross-reference checks on top.
