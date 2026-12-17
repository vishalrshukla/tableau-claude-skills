# Tableau Claude Skills

[Claude Code](https://claude.com/claude-code) skills for building Tableau content. v2 sits beside v1;
nothing in v1 changed.

| Skill | What it does |
|-------|--------------|
| [`tableau-hyper-extract-builder-v2`](tableau-hyper-extract-builder-v2/SKILL.md) | **New.** Builds an Apache Ossie semantic layer from `.env`, a table list, an ERD and a BRD / KPI dictionary. It writes Semantic_Layer.md with a diagram, then asks whether to build semantic-layer **views** (live `.tds`/`.tdsx`) or a **direct `.hyper`** from the same SQL. Data sources are built one per fact table, each with KPI calculated fields. A data-source-only run hands off the `.tdsx` and can make a KPI dashboard page and a semantic-layer explorer page as Claude artifacts. A dashboard run hands off to tableau-development-v2. |
| [`tableau-development-v2`](tableau-development-v2/SKILL.md) | **New.** v1 plus: reads the semantic plan beside a v2 data source (KPI ids, definitions, direction, snapshot dates) and can assemble a dashboard (`--dashboard`) from the KPI cards and charts. Never publishes. |
| [`tableau-hyper-extract-builder`](tableau-hyper-extract-builder/SKILL.md) | v1: a Tableau `.tds` (tables joined per an ERD, live to the database or CSV files), a packaged `.tdsx` and a build log, from `ERD.*`, `.env` and `tablelist.*`. |
| [`tableau-development`](tableau-development/SKILL.md) | v1: reads a `.tds`/`.tdsx` and lists its KPIs in an interactive catalog with suggested charts. Then it builds a `.twbx` with one worksheet per chosen KPI card, comparison chart and trend chart. |

## The v2 flow

```
.env + tablelist + ERD + BRD/KPI dictionary (+ data dictionary)
        │
        ▼
 Ossie semantic model ──► Semantic_Layer.md (+ PNG diagram)
        │
        ├─ ask: semantic views or direct Hyper?
        │      views ─► CREATE VIEW SQL (run only after a yes) ─► live .tds/.tdsx per fact
        │      hyper ─► same SELECTs ─► .hyper + .tds/.tdsx per fact
        │
        ├─ data source only ─► hand off .tdsx (no publishing) ─► KPI dashboard + explorer artifacts
        └─ dashboard ───────► tableau-development-v2 (no publishing)
```

Everything is driven by the project's own files. Project-specific choices live in
`semantic_config.json` and `overrides.json` in the project folder, never in the skills. The test suite
runs the whole flow on a small retail project to keep it that way.

## Install

Copy the skill folder(s) into your project's `.claude/skills/` directory (or `~/.claude/skills/` for all projects):

```bash
git clone <this-repo-url>
cp -r <repo>/tableau-hyper-extract-builder-v2 <repo>/tableau-development-v2 <your-project>/.claude/skills/
```

Each skill lists its Python dependencies in its own `requirements.txt`.

## License

[MIT](LICENSE). Bundled third-party files:
- the Tableau workbook schema in `tableau-development*/assets/schemas/` is Apache-2.0; see its
  [NOTICE](tableau-development/assets/schemas/NOTICE.md);
- the Apache Ossie JSON schema in `tableau-hyper-extract-builder-v2/assets/ossie/` is Apache-2.0; see
  its [NOTICE](tableau-hyper-extract-builder-v2/assets/ossie/NOTICE.md).
