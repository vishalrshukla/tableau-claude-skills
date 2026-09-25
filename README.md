# Tableau Claude Skills

Two [Claude Code](https://claude.com/claude-code) skills for building Tableau content.

| Skill | What it does |
|-------|--------------|
| [`tableau-hyper-extract-builder`](tableau-hyper-extract-builder/SKILL.md) | Builds a Tableau `.tds` (tables joined per an ERD, live to the database or CSV files) plus a packaged `.tdsx` and a build log, from `ERD.*`, `.env` and `tablelist.*`. |
| [`tableau-development`](tableau-development/SKILL.md) | Reads a `.tds`/`.tdsx`, lists its KPIs in an interactive catalog with suggested charts, then builds a `.twbx` workbook with one worksheet per chosen KPI card, comparison chart and trend chart. |

## Install

Copy the skill folder(s) into your project's `.claude/skills/` directory (or `~/.claude/skills/` for all projects):

```bash
git clone <this-repo-url>
cp -r <repo>/tableau-development <repo>/tableau-hyper-extract-builder <your-project>/.claude/skills/
```

Each skill lists its Python dependencies in its own `requirements.txt`.

## License

[MIT](LICENSE). The bundled Tableau workbook schema in `tableau-development/assets/schemas/` is Apache-2.0; see its [NOTICE](tableau-development/assets/schemas/NOTICE.md).
