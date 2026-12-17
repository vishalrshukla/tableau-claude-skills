#!/usr/bin/env python3
"""
Extract the text and tables of a Business Requirements Document so the KPIs
in it can be identified and written up as kpis.json.

Supports .docx (no extra packages), .pdf (installs pypdf on first use),
.md/.txt, and .xlsx/.csv. Writes:
  - a readable Markdown dump (headings, paragraphs, bullets, tables) that Claude reads
  - optionally kpis_candidates.json, holding any table that already looks like a KPI
    list (name + formula/definition columns), in the same format as parse_kpis.py

A BRD is prose, so this script does not guess KPIs from sentences. Reading the
dump and writing kpis.json is a judgment step; see SKILL.md.

Usage:
    python extract_brd.py <brd_file> -o brd_extract.md [--candidates kpis_candidates.json]
"""
import argparse
import json
import os
import re
import subprocess
import sys
import zipfile
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from kpi_common import detect_kpi_table

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


# ---------- .docx (stdlib only) ----------

def _style_names(z):
    try:
        root = ET.fromstring(z.read("word/styles.xml"))
    except KeyError:
        return {}
    return {s.get(W + "styleId"): (s.find(W + "name").get(W + "val") if s.find(W + "name") is not None else "")
            for s in root.findall(W + "style")}


def _para_text(p):
    out = []
    for el in p.iter():
        if el.tag == W + "t" and el.text:
            out.append(el.text)
        elif el.tag == W + "tab":
            out.append("\t")
        elif el.tag in (W + "br", W + "cr"):
            out.append(" ")
    return "".join(out).strip()


def docx_blocks(path):
    """Return blocks in document order: ('p', level, is_list, text) or ('table', rows)."""
    with zipfile.ZipFile(path) as z:
        styles = _style_names(z)
        body = ET.fromstring(z.read("word/document.xml")).find(W + "body")
    blocks = []

    def walk(container):
        for el in container:
            if el.tag == W + "p":
                text = _para_text(el)
                if not text:
                    continue
                ppr = el.find(W + "pPr")
                style_id = ppr.find(W + "pStyle").get(W + "val") if ppr is not None and ppr.find(W + "pStyle") is not None else ""
                style = (styles.get(style_id) or style_id).lower()
                m = re.match(r"heading\s*(\d)", style)
                level = int(m.group(1)) if m else (1 if style == "title" else 0)
                is_list = (ppr is not None and ppr.find(W + "numPr") is not None) or "list" in style
                blocks.append(("p", level, is_list, text))
            elif el.tag == W + "tbl":
                rows = []
                for tr in el.findall(W + "tr"):
                    rows.append([" / ".join(t for t in (_para_text(p) for p in tc.iter(W + "p")) if t)
                                 for tc in tr.findall(W + "tc")])
                blocks.append(("table", rows))
            elif el.tag == W + "sdt":
                content = el.find(W + "sdtContent")
                if content is not None:
                    walk(content)

    walk(body)
    return blocks


# ---------- .pdf ----------

def pdf_blocks(path):
    try:
        import pypdf
    except ImportError:
        print("Installing pypdf (needed to read PDFs)...", file=sys.stderr)
        subprocess.check_call([sys.executable, "-m", "pip", "install", "pypdf", "--quiet"])
        import pypdf
    reader = pypdf.PdfReader(path)
    blocks = []
    for i, page in enumerate(reader.pages, 1):
        blocks.append(("p", 2, False, f"Page {i}"))
        text = page.extract_text() or ""
        for line in text.splitlines():
            if line.strip():
                blocks.append(("p", 0, False, line.strip()))
    if not any(b[0] == "p" and b[1] == 0 for b in blocks):
        print("warning: no text found in the PDF; it may be a scan (needs OCR).", file=sys.stderr)
    return blocks


# ---------- text / spreadsheets ----------

def text_blocks(path):
    blocks = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.rstrip()
            if not line.strip():
                continue
            m = re.match(r"(#+)\s+(.*)", line)
            if m:
                blocks.append(("p", len(m.group(1)), False, m.group(2)))
            elif re.match(r"\s*([-*+]|\d+[.)])\s+", line):
                blocks.append(("p", 0, True, re.sub(r"^\s*([-*+]|\d+[.)])\s+", "", line)))
            else:
                blocks.append(("p", 0, False, line.strip()))
    return blocks


def sheet_blocks(path):
    blocks = []
    if path.lower().endswith(".csv"):
        import csv
        with open(path, newline="", encoding="utf-8-sig") as f:
            blocks.append(("table", [list(r) for r in csv.reader(f)]))
        return blocks
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        for ws in wb.worksheets:
            blocks.append(("p", 2, False, f"Sheet: {ws.title}"))
            blocks.append(("table", [["" if c is None else str(c) for c in r] for r in ws.iter_rows(values_only=True)]))
    finally:
        wb.close()
    return blocks


def read_blocks(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".docx":
        return docx_blocks(path)
    if ext == ".pdf":
        return pdf_blocks(path)
    if ext in (".md", ".txt", ".markdown"):
        return text_blocks(path)
    if ext in (".xlsx", ".xlsm", ".csv"):
        return sheet_blocks(path)
    if ext == ".doc":
        raise SystemExit("Old .doc files are not supported; save the document as .docx and retry.")
    raise SystemExit(f"Unsupported BRD file type '{ext}'. Use .docx, .pdf, .md, .txt, .xlsx or .csv.")


def render_markdown(path, blocks):
    lines = [f"# BRD extract: {os.path.basename(path)}", "",
             "> Text and tables only, in document order. Read all of it; KPIs may be in tables, bullets or prose.", ""]
    n_table = 0
    for b in blocks:
        if b[0] == "p":
            _, level, is_list, text = b
            if level:
                lines += ["", "#" * (min(level, 4) + 1) + " " + text, ""]
            else:
                lines.append(("- " if is_list else "") + text)
        else:
            rows = [r for r in b[1] if any(str(c).strip() for c in r)]
            if not rows:
                continue
            n_table += 1
            width = max(len(r) for r in rows)
            lines += ["", f"**Table {n_table}**", ""]
            for i, r in enumerate(rows):
                cells = [str(c).replace("|", "\\|").replace("\n", " ") for c in r] + [""] * (width - len(r))
                lines.append("| " + " | ".join(cells) + " |")
                if i == 0:
                    lines.append("|" + "---|" * width)
            lines.append("")
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("brd_file")
    ap.add_argument("-o", "--output", required=True, help="Markdown dump to write")
    ap.add_argument("--candidates", help="Write kpis_candidates.json from any KPI-looking tables")
    args = ap.parse_args()

    blocks = read_blocks(args.brd_file)
    with open(args.output, "w", encoding="utf-8") as f:
        f.write(render_markdown(args.brd_file, blocks))
    n_par = sum(1 for b in blocks if b[0] == "p")
    n_tab = sum(1 for b in blocks if b[0] == "table")
    print(f"Extracted {n_par} paragraph(s) and {n_tab} table(s) -> {args.output}")

    if args.candidates:
        kpis = []
        for b in blocks:
            if b[0] == "table":
                kpis += detect_kpi_table(b[1]) or []
        with open(args.candidates, "w", encoding="utf-8") as f:
            json.dump({"source": os.path.basename(args.brd_file), "kpis": kpis}, f, indent=2)
        print(f"{len(kpis)} KPI candidate(s) found in tables -> {args.candidates}"
              + ("" if kpis else " (KPIs, if any, are in prose - read the dump and write kpis.json by hand)"))


if __name__ == "__main__":
    main()
