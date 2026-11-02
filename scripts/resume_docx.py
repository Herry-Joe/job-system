#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""resume_docx.py — 结构化简历 JSON → Word (.docx)

依赖 python-docx。本机当前 Python 环境没有装，所以由 jobhunter 用托管 venv 的解释器
以子进程方式调用（与 export_docx.py 一致），避免把 300MB 的依赖塞进桌面应用包里。

用法: python resume_docx.py <resume.json> <输出.docx>
"""
import json
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

try:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Mm, Pt, RGBColor
except ImportError:
    sys.exit("[错误] 缺少 python-docx")

FONT = "微软雅黑"

# 模板 → Word 的排版参数（字号/是否居中标题/标题是否加底色），与前端 CSS 保持同一套语义
PRESET = {
    "classic": {"name_size": 20, "center_head": True, "bar_fill": None, "body": 10.5},
    "modern":  {"name_size": 19, "center_head": False, "bar_fill": "accent", "body": 10.5},
    "minimal": {"name_size": 18, "center_head": False, "bar_fill": None, "body": 10.5},
    "compact": {"name_size": 17, "center_head": False, "bar_fill": None, "body": 9.5},
}
DENSITY = {"tight": 1.18, "normal": 1.32, "loose": 1.5}


def _run(p, text, size=10.5, bold=False, color=None):
    r = p.add_run(text)
    r.font.name = FONT
    r.font.size = Pt(size)
    r.bold = bold
    if color:
        r.font.color.rgb = RGBColor.from_string(color.lstrip("#"))
    rPr = r._element.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.append(rFonts)
    rFonts.set(qn("w:eastAsia"), FONT)
    rFonts.set(qn("w:ascii"), FONT)
    rFonts.set(qn("w:hAnsi"), FONT)
    return r


def _spacing(p, before=0, after=2, line=1.32):
    pf = p.paragraph_format
    pf.space_before = Pt(before)
    pf.space_after = Pt(after)
    pf.line_spacing = line


def _bottom_border(p, color):
    pPr = p._p.get_or_add_pPr()
    pBdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "10")
    bottom.set(qn("w:space"), "2")
    bottom.set(qn("w:color"), color.lstrip("#"))
    pBdr.append(bottom)
    pPr.append(pBdr)


def _shade(p, color):
    pPr = p._p.get_or_add_pPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:fill"), color.lstrip("#"))
    pPr.append(shd)


def build(data, out_path):
    theme = data.get("theme") or {}
    style = PRESET.get(theme.get("template"), PRESET["classic"])
    body_pt = style["body"] + (0.5 if theme.get("fontSize") == "large" else -0.5 if theme.get("fontSize") == "small" else 0)
    line = DENSITY.get(theme.get("density"), 1.32)
    accent = (theme.get("accent") or "2F6FB5").lstrip("#")

    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Mm(210), Mm(297)
    sec.top_margin = sec.bottom_margin = Mm(15)
    sec.left_margin = sec.right_margin = Mm(16)

    normal = doc.styles["Normal"]
    normal.font.name = FONT
    normal.font.size = Pt(body_pt)

    b = data.get("basics") or {}
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _spacing(p, after=2, line=1.1)
    _run(p, b.get("name") or "", size=style["name_size"], bold=True)

    if b.get("title"):
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _spacing(p, after=1, line=line)
        _run(p, b["title"], size=body_pt - 0.5, color="444444")

    contacts = b.get("contacts") or []
    if contacts:
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _spacing(p, after=6, line=line)
        _run(p, "　|　".join(contacts), size=body_pt - 1, color="555555")

    for section in data.get("sections") or []:
        if not section.get("visible", True) or not section.get("items"):
            continue

        head = doc.add_paragraph()
        if style["center_head"]:
            head.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _spacing(head, before=8, after=3, line=line)
        _run(head, section.get("title", ""), size=body_pt + 1, bold=True,
             color="#FFFFFF" if style["bar_fill"] else accent)
        if style["bar_fill"]:
            _shade(head, accent)
        elif theme.get("template") != "minimal":
            _bottom_border(head, accent)

        if section.get("kind") == "entries":
            for item in section["items"]:
                if item.get("heading"):
                    hp = doc.add_paragraph()
                    _spacing(hp, before=3, after=1, line=line)
                    _run(hp, item["heading"], size=body_pt, bold=True)
                for bullet in item.get("bullets") or []:
                    bp = doc.add_paragraph()
                    _spacing(bp, after=1, line=line)
                    bp.paragraph_format.left_indent = Mm(4)
                    bp.paragraph_format.first_line_indent = Mm(-4)
                    _run(bp, "· " + bullet, size=body_pt)
        else:
            for item in section["items"]:
                bp = doc.add_paragraph()
                _spacing(bp, after=1, line=line)
                bp.paragraph_format.left_indent = Mm(4)
                bp.paragraph_format.first_line_indent = Mm(-4)
                _run(bp, "· " + item.get("text", ""), size=body_pt)

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out))
    return out


def main():
    if len(sys.argv) < 3:
        sys.exit("用法: python resume_docx.py <resume.json> <输出.docx>")
    src = Path(sys.argv[1])
    if not src.exists():
        sys.exit(f"[错误] 数据文件不存在: {src}")
    data = json.loads(src.read_text(encoding="utf-8"))
    out = build(data, sys.argv[2])
    print(f"[OK] 已生成: {out}")


if __name__ == "__main__":
    main()
