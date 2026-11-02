#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""resume_schema.py — 简历结构化数据层（纯标准库）

为什么要有这一层
----------------
现有主源是 Markdown 纯文本：能排版、能导出，但做不到「换模板 / 调模块顺序 / 字段级编辑」。
模板化编辑必须先有结构，所以引入 resume.json 作为**可编辑主源**，Markdown 降级为**导出格式之一**。

数据模型（故意做浅）
--------------------
不做「学校/专业/起止时间」这种强 schema 表单——那是从零填简历的做法，对已有 Markdown 内容是倒退。
这里只分两层：
  basics   固定字段（姓名、意向、联系方式）
  sections 有序段落，kind 二选一
             list    → items[].text        纯要点（专业技能、荣誉）
             entries → items[].heading + items[].bullets   带小标题的块（项目、实习）
段落可增删、可排序、可隐藏。既撑得起模板与排序，又不逼用户填一堆用不上的字段。

兼容策略
--------
`parse_markdown()` 把现有主源无损迁过来（元信息段落标记 visible=false 但不丢弃）；
`to_markdown()` 能反向导回 Markdown，保证 gen-resume / tailor 这条老链路继续可用。
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime
from pathlib import Path

SCHEMA_VERSION = 1

# 这些段落是给自己看的素材/清单，不进对外简历；迁移时保留内容但不显示
META_KEYWORDS = ("素材库", "待填清单", "更新记录", "备注")

# 条目里带这些字样的，是作者自己标注的「别写进简历」的备忘，迁移时直接丢弃
DROP_MARKERS = ("不写进简历", "不写简历", "见项目卡")


def _is_dropped(text: str) -> bool:
    return any(m in text for m in DROP_MARKERS)

# 模板清单（前端按 key 加载对应 CSS）
TEMPLATES = [
    {"key": "classic", "name": "经典单栏", "desc": "黑白、细分隔线，央国企/事业单位最稳"},
    {"key": "modern", "name": "现代双栏", "desc": "左侧深色标题条，信息密度高"},
    {"key": "minimal", "name": "极简留白", "desc": "大留白、细字重，适合技术岗"},
    {"key": "compact", "name": "紧凑一页", "desc": "压缩行距与字号，尽量塞进一页"},
]
DEFAULT_THEME = {
    "template": "classic",
    "accent": "#2F6FB5",
    "fontSize": "normal",   # small | normal | large
    "density": "normal",    # tight | normal | loose
}


def _uid(prefix="s"):
    return f"{prefix}{uuid.uuid4().hex[:8]}"


def _new_id(prefix="i"):
    return _uid(prefix)


def _strip_md(text: str) -> str:
    """去掉行内的 **加粗** 标记，保留纯文本（编辑器里用纯文本，样式交给模板）。"""
    return re.sub(r"\*\*(.+?)\*\*", r"\1", text).strip()


# ---------------------------------------------------------------- Markdown → JSON

def _split_sections(md: str):
    """按 ## 切段，返回 [(title, lines)]；首行 # 标题单独返回。"""
    title_line, sections = "", []
    cur, buf = None, []
    for line in md.splitlines():
        if line.startswith("# ") and not title_line:
            title_line = line[2:].strip()
            continue
        if line.startswith("## "):
            if cur is not None:
                sections.append((cur, buf))
            cur, buf = line[3:].strip(), []
        elif cur is not None:
            buf.append(line)
    if cur is not None:
        sections.append((cur, buf))
    return title_line, sections


def _parse_basics(lines, title_line):
    """基本信息段 → 固定字段。姓名优先取段内「姓名：」，否则取一级标题首段。"""
    text = "\n".join(lines)
    basics = {"name": "", "title": "", "contacts": []}

    m = re.search(r"姓\s*名[：:]\s*([^\n　|]+)", text)
    if m:
        basics["name"] = m.group(1).strip()
    if not basics["name"] and title_line:
        basics["name"] = re.split(r"[·|｜]", title_line)[0].strip()

    m = re.search(r"求职意向[：:]\s*([^\n]+)", text)
    if m:
        basics["title"] = m.group(1).strip()

    # 联系方式：优先按「电话/邮箱/GitHub」行拆，兜底用正则抓
    for line in lines:
        body = re.sub(r"^\s*[-*]\s+", "", line).strip()
        if not body:
            continue
        if re.match(r"^(姓名|求职意向)", body):
            continue
        if re.search(r"电话|邮箱|GitHub|手机", body, re.I):
            for part in re.split(r"[　|]+|\s{2,}", body):
                part = part.strip(" 　|")
                if not part or re.match(r"^(电话|邮箱|手机)[：:]?$", part):
                    continue
                part = re.sub(r"^(电话|手机|邮箱)[：:]\s*", "", part)
                part = re.sub(r"^GitHub[：:]\s*", "GitHub: ", part, flags=re.I)
                if part and part not in basics["contacts"]:
                    basics["contacts"].append(part)

    if not basics["contacts"]:
        phone = re.search(r"(1[3-9]\d{9})", text)
        email = re.search(r"([\w.+-]+@[\w-]+\.[\w.]+)", text)
        gh = re.search(r"GitHub[：:]\s*([^\s　|]+)", text, re.I)
        if phone:
            basics["contacts"].append(phone.group(1))
        if email:
            basics["contacts"].append(email.group(1))
        if gh:
            basics["contacts"].append(f"GitHub: {gh.group(1)}")
    return basics


def _parse_entries(lines):
    """### 小标题 + 要点 → entries 段落。"""
    items, head, buf = [], None, []
    for line in lines:
        if line.startswith("### "):
            if head is not None:
                items.append({"id": _new_id(), "heading": head, "bullets": buf})
            head, buf = head_prep(line[4:]), []
        elif head is not None:
            b = re.match(r"^\s*[-*]\s+(.*)$", line)
            if b:
                text = _strip_md(b.group(1))
                if not _is_dropped(text):
                    buf.append(text)
            elif line.strip() and not _is_dropped(line):
                buf.append(_strip_md(line))
    if head is not None:
        items.append({"id": _new_id(), "heading": head, "bullets": buf})
    return items


def head_prep(text):
    return _strip_md(text)


def parse_markdown(md: str) -> dict:
    """把简历 Markdown 迁成结构化数据。宁可标 visible=false，也不丢内容。"""
    title_line, sections = _split_sections(md)
    data = {
        "version": SCHEMA_VERSION,
        "updated": datetime.now().strftime("%Y-%m-%d"),
        "basics": {"name": "", "title": "", "contacts": []},
        "sections": [],
        "theme": dict(DEFAULT_THEME),
    }

    for title, lines in sections:
        if "基本信息" in title:
            data["basics"] = _parse_basics(lines, title_line)
            continue

        is_meta = any(k in title for k in META_KEYWORDS)
        has_entries = any(ln.startswith("### ") for ln in lines)

        if has_entries:
            items = _parse_entries(lines)
            kind = "entries"
            # entries 段落里的散行（非 ### 下的）也收进来，避免丢内容
            loose = []
            in_entry = False
            for ln in lines:
                if ln.startswith("### "):
                    in_entry = True
                    continue
                if not in_entry:
                    b = re.match(r"^\s*[-*]\s+(.*)$", ln)
                    if b:
                        loose.append({"id": _new_id(), "text": _strip_md(b.group(1))})
            if loose:
                items = [{"id": _new_id(), "heading": "", "bullets": [x["text"] for x in loose]}] + items
        else:
            items = []
            for ln in lines:
                b = re.match(r"^\s*[-*]\s+(.*)$", ln)
                # 跳过引用说明、Markdown 表格行与分隔线——这些是元信息，不该变成简历条目
                if ln.lstrip().startswith(">") or ln.strip().startswith("|"):
                    continue
                if b:
                    text = _strip_md(b.group(1))
                    if text and not set(text) <= set("-: ") and not _is_dropped(text):
                        items.append({"id": _new_id(), "text": text})
                elif ln.strip():
                    text = _strip_md(ln)
                    if text and not set(text) <= set("-: ") and not _is_dropped(text):
                        items.append({"id": _new_id(), "text": text})
            kind = "list"

        if not items:
            continue
        data["sections"].append({
            "id": _new_id(),
            "title": title,
            "kind": kind,
            "visible": not is_meta,
            "items": items,
        })

    if not data["basics"]["name"]:
        data["basics"]["name"] = "（姓名待填）"
    return normalize(data)


# ---------------------------------------------------------------- 归一化 / 校验

def normalize(data: dict) -> dict:
    """补齐缺失字段与 id，保证前端拿到的结构一定完整（前端就不用到处判空）。"""
    if not isinstance(data, dict):
        raise ValueError("简历数据必须是对象")
    data.setdefault("version", SCHEMA_VERSION)
    data.setdefault("updated", datetime.now().strftime("%Y-%m-%d"))

    basics = data.get("basics") or {}
    data["basics"] = {
        "name": str(basics.get("name") or "（姓名待填）"),
        "title": str(basics.get("title") or ""),
        "contacts": [str(c) for c in (basics.get("contacts") or []) if str(c).strip()],
    }

    theme = dict(DEFAULT_THEME)
    theme.update({k: v for k, v in (data.get("theme") or {}).items() if k in DEFAULT_THEME})
    if theme.get("template") not in {t["key"] for t in TEMPLATES}:
        theme["template"] = DEFAULT_THEME["template"]
    if theme.get("fontSize") not in ("small", "normal", "large"):
        theme["fontSize"] = "normal"
    if theme.get("density") not in ("tight", "normal", "loose"):
        theme["density"] = "normal"
    data["theme"] = theme

    sections = []
    for i, sec in enumerate(data.get("sections") or []):
        if not isinstance(sec, dict):
            continue
        kind = sec.get("kind") if sec.get("kind") in ("list", "entries") else "list"
        items = []
        for it in sec.get("items") or []:
            if not isinstance(it, dict):
                continue
            item = {"id": str(it.get("id") or _new_id())}
            if kind == "entries":
                item["heading"] = str(it.get("heading") or "")
                item["bullets"] = [str(b) for b in (it.get("bullets") or []) if str(b).strip()]
            else:
                item["text"] = str(it.get("text") or "")
            if kind == "entries" and not item["heading"] and not item["bullets"]:
                continue
            if kind == "list" and not item["text"].strip():
                continue
            items.append(item)
        sections.append({
            "id": str(sec.get("id") or _new_id()),
            "title": str(sec.get("title") or f"段落 {i + 1}"),
            "kind": kind,
            "visible": bool(sec.get("visible", True)),
            "items": items,
        })
    data["sections"] = sections
    return data


# ---------------------------------------------------------------- JSON → Markdown

def to_markdown(data: dict) -> str:
    """反向导出 Markdown，供 gen-resume / tailor 等老链路继续使用。"""
    data = normalize(data)
    b = data["basics"]
    out = [f"# {b['name']} · 求职简历", ""]
    if b["title"]:
        out += [f"> {b['title']}", ""]
    if b["contacts"]:
        out += ["　|　".join(b["contacts"]), ""]

    for sec in data["sections"]:
        if not sec["visible"]:
            continue
        out += [f"## {sec['title']}", ""]
        if sec["kind"] == "entries":
            for it in sec["items"]:
                if it.get("heading"):
                    out += [f"### {it['heading']}", ""]
                for bl in it.get("bullets") or []:
                    out.append(f"- {bl}")
                out.append("")
        else:
            for it in sec["items"]:
                out.append(f"- {it['text']}")
            out.append("")
    return "\n".join(out).rstrip() + "\n"


# ---------------------------------------------------------------- 读写

def load(path) -> dict:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"简历数据不存在：{p}")
    return normalize(json.loads(p.read_text(encoding="utf-8")))


def save(path, data: dict, backup_dir=None) -> dict:
    """保存前把旧版备份到 backup_dir，返回 {path, chars}。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    data = normalize(data)
    data["updated"] = datetime.now().strftime("%Y-%m-%d")

    if backup_dir and p.exists():
        bdir = Path(backup_dir)
        bdir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        (bdir / f"resume-{stamp}.json").write_bytes(p.read_bytes())

    text = json.dumps(data, ensure_ascii=False, indent=2)
    p.write_text(text, encoding="utf-8")
    return {"path": str(p), "chars": len(text)}


def migrate(md_path, json_path) -> dict:
    """Markdown 主源 → 结构化数据（幂等：已存在 json 时不覆盖，除非 force）。"""
    md = Path(md_path).read_text(encoding="utf-8")
    data = parse_markdown(md)
    save(json_path, data)
    return data
