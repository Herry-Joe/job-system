#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""export_docx.py — Markdown 简历 → Word (.docx)

依赖: python-docx  （安装: pip install python-docx ）
用法: python export_docx.py <输入.md> [输出.docx]
"""
import re
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

try:
    from docx import Document
    from docx.shared import Pt, RGBColor
    from docx.enum.text import WD_ALIGN_PARAGRAPH
except ImportError:
    sys.exit("[错误] 缺少 python-docx。请先安装: pip install python-docx")


def add_runs(paragraph, text):
    """解析 **bold** 行内标记"""
    for i, seg in enumerate(re.split(r"(\*\*.+?\*\*)", text)):
        if not seg:
            continue
        if seg.startswith("**") and seg.endswith("**"):
            run = paragraph.add_run(seg[2:-2])
            run.bold = True
        else:
            paragraph.add_run(seg)


def md_to_docx(md_path, docx_path):
    lines = Path(md_path).read_text(encoding="utf-8").splitlines()
    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "Microsoft YaHei"
    style.font.size = Pt(10.5)

    for raw in lines:
        line = raw.rstrip()
        if not line.strip():
            continue
        if line.startswith("> "):
            p = doc.add_paragraph()
            r = p.add_run(line[2:])
            r.italic = True
            r.font.color.rgb = RGBColor(0x88, 0x88, 0x80)
            continue
        if line.startswith("### "):
            h = doc.add_heading(line[4:], level=3)
            continue
        if line.startswith("## "):
            doc.add_heading(line[3:], level=2)
            continue
        if line.startswith("# "):
            h = doc.add_heading(line[2:], level=1)
            h.alignment = WD_ALIGN_PARAGRAPH.CENTER
            continue
        if re.match(r"^\s*[-*] ", line):
            p = doc.add_paragraph(style="List Bullet")
            add_runs(p, re.sub(r"^\s*[-*] ", "", line))
            continue
        m = re.match(r"^\s*(\d+)\.\s+", line)
        if m:
            p = doc.add_paragraph(style="List Number")
            add_runs(p, re.sub(r"^\s*\d+\.\s+", "", line))
            continue
        if re.match(r"^\s*\|", line):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if all(set(c) <= set("-: ") for c in cells):
                continue
            p = doc.add_paragraph()
            add_runs(p, "　|　".join(cells))
            continue
        p = doc.add_paragraph()
        add_runs(p, line)

    Path(docx_path).parent.mkdir(parents=True, exist_ok=True)
    doc.save(docx_path)
    print(f"[OK] 已生成: {docx_path}")


def main():
    if len(sys.argv) < 2:
        sys.exit("用法: python export_docx.py <输入.md> [输出.docx]")
    src = Path(sys.argv[1])
    if not src.exists():
        sys.exit(f"[错误] 文件不存在: {src}")
    dst = Path(sys.argv[2]) if len(sys.argv) > 2 else src.with_suffix(".docx")
    md_to_docx(src, dst)


if __name__ == "__main__":
    main()
