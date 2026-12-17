#!/usr/bin/env python3
"""
Draw the semantic layer: a PNG diagram and a Markdown page that shows it.

    Semantic_Layer.md   the picture, a Mermaid version of the same diagram (renders on
                        GitHub, VS Code, Obsidian ...), datasets, relationships, the KPI
                        metrics with their SQL, the data sources (one star per fact), and
                        what still needs review
    Semantic_Layer.png  facts across the top, the dimensions they look up below (by
                        depth), an arrow per relationship; each box lists the dataset's
                        view, field count and its KPI metrics

Reads semantic_plan.json and the .ossie.yaml written by build_semantic_layer.py.

Usage:
    python semantic_diagram.py --plan semantic/semantic_plan.json --model semantic/<name>.ossie.yaml \
        [--out-dir semantic/] [--title "My semantic layer"]
"""
import argparse
import collections
import os
import textwrap

import yaml

FACT_COLOR, DIM_COLOR, EDGE_COLOR = "#2E5C8A", "#5B8C5A", "#7A7A7A"


def layout(plan):
    facts = plan.get("facts") or []
    names = [d["name"] for d in plan["datasets"]]
    up = collections.defaultdict(list)
    for r in plan["relationships"]:
        up[r["from"]].append(r["to"])
    depth = {f: 0 for f in facts}
    changed = True
    while changed:
        changed = False
        for a, tos in up.items():
            if a not in depth:
                continue
            for b in tos:
                if depth.get(b, -1) < depth[a] + 1:
                    depth[b] = depth[a] + 1
                    changed = True
    for n in names:
        depth.setdefault(n, 1 if n not in facts else 0)
    levels = collections.defaultdict(list)
    for n in names:
        levels[depth[n]].append(n)
    return levels, facts


def draw_png(plan, model, path, title):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import FancyBboxPatch

    levels, facts = layout(plan)
    metrics_by_ds = {d["name"]: [m.get("display_name") or m["name"] for m in d.get("metrics", [])
                                 if not m["name"].endswith("_record_count")] for d in model["datasets"]}
    nfields = {d["name"]: len(d.get("fields", [])) for d in model["datasets"]}
    views = {d["name"]: d["view"] for d in plan["datasets"]}
    width_units = max(len(v) for v in levels.values())
    box_w, box_h_base, gap_x, gap_y = 3.4, 1.1, 0.6, 1.2
    heights = {}
    for n in views:
        shown = metrics_by_ds.get(n, [])[:6]
        heights[n] = box_h_base + 0.24 * len(shown) + (0.24 if len(metrics_by_ds.get(n, [])) > 6 else 0)
    level_h = {lv: max(heights[n] for n in ns) for lv, ns in levels.items()}
    total_w = width_units * (box_w + gap_x) + gap_x
    ys, y = {}, 0
    for lv in sorted(levels):
        ys[lv] = y
        y -= level_h[lv] + gap_y
    total_h = -y + 1.2
    fig, ax = plt.subplots(figsize=(max(10, total_w * 0.9), max(5, total_h * 0.9)), dpi=130)
    ax.set_xlim(0, total_w)
    ax.set_ylim(y + 0.2, 1.6)
    ax.axis("off")
    ax.text(gap_x, 1.15, title, fontsize=15, fontweight="bold", va="center", color="#222222")
    ax.text(gap_x, 0.7, f"{len(model['datasets'])} datasets · {sum(nfields.values())} fields · "
            f"{sum(len(v) for v in metrics_by_ds.values()) + len(model.get('metrics', []) or [])} KPI metrics · "
            f"{len(model.get('relationships', []))} relationships · Apache Ossie {model.get('version')}",
            fontsize=9.5, va="center", color="#555555")
    pos = {}
    for lv, ns in levels.items():
        row_w = len(ns) * (box_w + gap_x) - gap_x
        x0 = (total_w - row_w) / 2
        for i, n in enumerate(ns):
            x = x0 + i * (box_w + gap_x)
            top = ys[lv] - 0.2
            h = heights[n]
            pos[n] = (x, top - h, box_w, h)
            color = FACT_COLOR if n in facts else DIM_COLOR
            ax.add_patch(FancyBboxPatch((x, top - h), box_w, h, boxstyle="round,pad=0.02,rounding_size=0.12",
                                        linewidth=1.4, edgecolor=color, facecolor="white", zorder=2))
            ax.add_patch(FancyBboxPatch((x, top - 0.46), box_w, 0.46, boxstyle="round,pad=0.02,rounding_size=0.12",
                                        linewidth=0, facecolor=color, zorder=3))
            ax.text(x + 0.12, top - 0.23, n, color="white", fontsize=9.5, fontweight="bold", va="center", zorder=4)
            ax.text(x + box_w - 0.12, top - 0.23, "FACT" if n in facts else "DIM", color="white", fontsize=7,
                    ha="right", va="center", zorder=4)
            ax.text(x + 0.12, top - 0.66, f"{views[n]} · {nfields.get(n, 0)} fields", fontsize=7.5,
                    color="#444444", va="center", zorder=4)
            mets = metrics_by_ds.get(n, [])
            for j, m in enumerate(mets[:6]):
                ax.text(x + 0.18, top - 0.92 - 0.24 * j, "• " + textwrap.shorten(m, 44, placeholder="…"),
                        fontsize=7.3, color="#222222", va="center", zorder=4)
            if len(mets) > 6:
                ax.text(x + 0.18, top - 0.92 - 0.24 * 6, f"+ {len(mets) - 6} more", fontsize=7, color="#777777",
                        va="center", zorder=4)
    for r in plan["relationships"]:
        if r["from"] not in pos or r["to"] not in pos:
            continue
        x1, y1, w1, h1 = pos[r["from"]]
        x2, y2, w2, h2 = pos[r["to"]]
        start = (x1 + w1 / 2, y1)
        end = (x2 + w2 / 2, y2 + h2)
        if y2 + h2 > y1:  # same row: side to side
            start = (x1 + w1, y1 + h1 / 2) if x2 > x1 else (x1, y1 + h1 / 2)
            end = (x2, y2 + h2 / 2) if x2 > x1 else (x2 + w2, y2 + h2 / 2)
        ax.annotate("", xy=end, xytext=start, zorder=1,
                    arrowprops=dict(arrowstyle="-|>", color=EDGE_COLOR, lw=1.0, shrinkA=2, shrinkB=2,
                                    connectionstyle="arc3,rad=0.05"))
        mx, my = (start[0] + end[0]) / 2, (start[1] + end[1]) / 2
        ax.text(mx, my, ", ".join(r["from_columns"]), fontsize=6.3, color="#555555", ha="center", va="center",
                zorder=5, bbox=dict(boxstyle="round,pad=0.15", fc="white", ec="none", alpha=0.9))
    model_metrics = [m.get("display_name") or m["name"] for m in model.get("metrics", []) or []]
    if model_metrics:
        txt = "Cross-dataset KPIs: " + "; ".join(model_metrics)
        ax.text(gap_x, y + 0.55, textwrap.fill(txt, int(total_w * 9)), fontsize=8, color="#333333", va="top")
    fig.savefig(path, bbox_inches="tight", facecolor="white")
    plt.close(fig)


def mermaid(plan, model):
    facts = set(plan.get("facts") or [])
    lines = ["```mermaid", "flowchart TB"]
    for d in model["datasets"]:
        mets = [m.get("display_name") or m["name"] for m in d.get("metrics", []) if not m["name"].endswith("_record_count")]
        label = f"<b>{d['name']}</b><br/>{len(d.get('fields', []))} fields"
        if mets:
            label += "<br/>" + "<br/>".join(f"• {m}" for m in mets[:5]) + (f"<br/>+{len(mets) - 5} more" if len(mets) > 5 else "")
        safe = label.replace('"', "'")
        lines.append(f'    {d["name"]}["{safe}"]')
    for r in model.get("relationships", []):
        lines.append(f'    {r["from"]} -->|{", ".join(r["from_columns"])}| {r["to"]}')
    lines.append("    classDef fact fill:#2E5C8A,color:#fff,stroke:#1d3d5c")
    lines.append("    classDef dim fill:#5B8C5A,color:#fff,stroke:#3d5e3c")
    if facts:
        lines.append(f"    class {','.join(sorted(facts))} fact")
    dims = [d["name"] for d in model["datasets"] if d["name"] not in facts]
    if dims:
        lines.append(f"    class {','.join(dims)} dim")
    lines.append("```")
    return "\n".join(lines)


def write_md(plan, model, md_path, png_name, title):
    ok = [m for m in plan["metrics"] if m["status"] == "ok"]
    bad = [m for m in plan["metrics"] if m["status"] != "ok"]
    out = [f"# {title}", "",
           f"Apache Ossie semantic model **{model['name']}** (spec {model.get('version')}), generated "
           f"{plan.get('generated')}. Source dialect: {plan['dialect']}; views in schema "
           f"`{plan['views_schema']}`.", "",
           model.get("description", ""), "",
           f"![Semantic layer diagram]({png_name})", "",
           "Blue boxes are fact datasets, green boxes the dimensions they look up. Arrows run from the many "
           "side to the one side and are labelled with the join columns.", "",
           "<details><summary>Same diagram as Mermaid (renders on GitHub and in VS Code)</summary>", "",
           mermaid(plan, model), "", "</details>", "",
           "## Datasets", "", "| Dataset | View | Type | Grain | Time field | Fields | KPI metrics |",
           "|---|---|---|---|---|---|---|"]
    mcount = {d["name"]: len([m for m in d.get("metrics", []) if not m["name"].endswith("_record_count")])
              for d in model["datasets"]}
    fcount = {d["name"]: len(d.get("fields", [])) for d in model["datasets"]}
    for d in plan["datasets"]:
        kind = "fact" if d["name"] in (plan.get("facts") or []) else "dimension"
        tf = (d.get("time_field") or "") + (" (snapshot)" if d.get("snapshot") else "")
        out.append(f"| {d['name']} | `{plan['views_schema']}.{d['view']}` | {kind} | {d.get('grain') or ''} | "
                   f"{tf} | {fcount.get(d['name'], 0)} | {mcount.get(d['name'], 0)} |")
    out += ["", "## Relationships", "", "| From (many) | To (one) | Columns |", "|---|---|---|"]
    for r in model.get("relationships", []):
        cols = ", ".join(f"{a} = {b}" for a, b in zip(r["from_columns"], r["to_columns"]))
        out.append(f"| {r['from']} | {r['to']} | {cols} |")
    if plan.get("relationships_left_out"):
        out += ["", "Left out so each table is reached by one path only: " + "; ".join(
            f"{r['from']} -> {r['to']}" for r in plan["relationships_left_out"]) + "."]
    out += ["", "## KPI metrics", "", "| KPI | Metric | Where | SQL |", "|---|---|---|---|"]
    for m in ok:
        where = m["dataset"] if m["scope"] == "dataset" else "model (cross-dataset)"
        out.append(f"| {m.get('id') or ''} {m['kpi_name']} | `{m['name']}` | {where} | `{m['sql'].replace('|', '/')}` |")
    if bad:
        out += ["", "## Not yet in the model", "", "| KPI | Why |", "|---|---|"]
        for m in bad:
            out.append(f"| {m.get('id') or ''} {m['kpi_name']} | {'; '.join(m['errors'] + m.get('notes', []))} |")
    out += ["", "## Data sources", "",
            "Each fact dataset becomes its own Tableau data source with the dimensions it looks up "
            "(a star), so totals are never repeated across facts:", ""]
    for f, members in (plan.get("stars") or {}).items():
        out.append(f"- **{f}**: {', '.join(members[1:]) or '(no lookups)'}")
    out.append("")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(out))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--out-dir")
    ap.add_argument("--title")
    args = ap.parse_args()
    import json
    with open(args.plan, encoding="utf-8") as f:
        plan = json.load(f)
    with open(args.model, encoding="utf-8") as f:
        model = yaml.safe_load(f)
    out_dir = args.out_dir or os.path.dirname(os.path.abspath(args.plan))
    title = args.title or f"Semantic layer: {model['name'].replace('_', ' ').title()}"
    png = os.path.join(out_dir, "Semantic_Layer.png")
    draw_png(plan, model, png, title)
    write_md(plan, model, os.path.join(out_dir, "Semantic_Layer.md"), "Semantic_Layer.png", title)
    print(f"Written {png} and {os.path.join(out_dir, 'Semantic_Layer.md')}")


if __name__ == "__main__":
    main()
