#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""resume_engine.py — 简历侧重引擎（纯标准库）

职责：把 `resumes/master/resume-master.md` 渲染成带侧重点的定制版。
原则：
1. **只重排、不改写**——技能条目与项目段落原文保留，仅调整顺序与卷首意向；不新增任何经历。
2. 主源缺什么就不写什么，绝不补写（禁止编造）。
3. 输出为 Markdown，Word 导出交给 export_docx.py。
"""
from __future__ import annotations

import re

# 侧重点预设：skills/projects 为排序优先级关键词（越靠前越优先），intent 为默认求职意向
PRESETS = {
    "embedded": {
        "label": "嵌入式 / 测控",
        "intent": "嵌入式 / 测控 / 智能硬件方向技术岗（MCU + 视觉协同）",
        "skills": ["嵌入式", "C / Python", "单片机", "STM32", "ESP32", "K230", "闭环", "通信", "CET-4", "Git", "Matlab", "Altium", "竞赛"],
        "projects": ["电赛", "ESP32-CAM", "云台", "数学建模"],
    },
    "power": {
        "label": "电力 / 自动化（央国企）",
        "intent": "电力 / 自动化 / 热能动力方向技术岗，电网系、发电集团与省属国企",
        "skills": ["CET-4", "Matlab", "闭环", "自动控制", "竞赛", "嵌入式", "C / Python", "通信", "Git", "Altium", "单片机", "K230"],
        "projects": ["数学建模", "微网", "电赛", "云台", "ESP32-CAM"],
    },
    "vision": {
        "label": "视觉 / 机器人",
        "intent": "机器视觉 / 机器人感知与控制方向技术岗，具备 K230 嵌入式视觉与 YOLO 模型部署经验",
        "skills": ["K230", "YOLO", "视觉", "闭环", "嵌入式", "C / Python", "ESP32", "通信", "CET-4", "Git", "Matlab", "Altium", "竞赛"],
        "projects": ["电赛", "云台", "视觉", "ESP32-CAM", "数学建模"],
    },
    "general": {
        "label": "综合 / 通用",
        "intent": "自动化 / 嵌入式相关技术岗",
        "skills": [],
        "projects": [],
    },
}

# 各预设的判别关键词（用于根据 JD 自动选侧重）
DETECT = {
    "embedded": ["嵌入式", "单片机", "stm32", "firmware", "固件", "mcu", "rtos", "驱动", "c语言", "c/c++"],
    "power": ["电力", "电网", "发电", "热工", "自动化", "电气", "继电", "变电", "新能源", "储能", "微网", "热能", "汽机"],
    "vision": ["视觉", "图像", "yolo", "opencv", "机器视觉", "机器人", "感知", "算法"],
}

META_SECTIONS = ("素材库", "待填清单", "更新记录")  # 不进对外简历的段落


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def split_sections(md: str):
    """按 `## ` 切段，返回 (title, [(heading, [lines])])"""
    title = ""
    sections = []
    cur_head, cur_lines = None, []
    for line in md.splitlines():
        if line.startswith("# ") and not title:
            title = line[2:].strip()
            continue
        if line.startswith("## "):
            if cur_head is not None:
                sections.append((cur_head, cur_lines))
            cur_head, cur_lines = line[3:].strip(), []
        elif cur_head is not None:
            cur_lines.append(line)
    if cur_head is not None:
        sections.append((cur_head, cur_lines))
    return title, sections


def get_section(sections, keyword):
    for head, lines in sections:
        if keyword in head:
            return lines
    return []


def _bullets(lines):
    return [ln for ln in lines if re.match(r"^\s*[-*]\s+", ln)]


def _score_by_keywords(text, keywords):
    """返回 (首个命中关键词的下标, 命中数)；未命中给一个较大下标"""
    low = text.lower()
    for i, kw in enumerate(keywords):
        if kw.lower() in low:
            return i, sum(1 for k in keywords if k.lower() in low)
    return len(keywords) + 1, 0


def extract_contact(basic_lines):
    """从「基本信息」段提取姓名/电话/邮箱/GitHub，拼成一行联系方式"""
    text = "\n".join(basic_lines)

    def find(pattern):
        m = re.search(pattern, text)
        return _norm(m.group(1)) if m else ""

    name = find(r"姓名[：:]\s*([^\n　|]+)")
    phone = find(r"(1[3-9]\d{9})")
    email = find(r"([\w.+-]+@[\w-]+\.[\w.]+)")
    github = find(r"GitHub[：:]\s*([^\s　|]+)")
    parts = [p for p in (phone, email, (f"GitHub: {github}" if github else "")) if p]
    return name, "　|　".join(parts)


def _split_projects(lines):
    """把项目经历按 `### ` 切成块，返回 [(heading, [lines])]"""
    blocks, head, buf = [], None, []
    for ln in lines:
        if ln.startswith("### "):
            if head is not None:
                blocks.append((head, buf))
            head, buf = ln[4:].strip(), []
        elif head is not None:
            buf.append(ln)
    if head is not None:
        blocks.append((head, buf))
    return blocks


def suggest_preset(jd_text: str) -> str:
    """按 JD 关键词命中数选侧重；无明显信号时返回 general"""
    low = (jd_text or "").lower()
    best, best_n = "general", 0
    for key, kws in DETECT.items():
        n = sum(1 for kw in kws if kw.lower() in low)
        if n > best_n:
            best, best_n = key, n
    return best


def render(master_md: str, preset_key: str, job=None, intent=None, focus=None) -> str:
    """渲染定制简历 Markdown。

    preset_key: PRESETS 的键；job: dict(company,title) 可选；intent: 覆盖默认意向；
    focus: 额外关键词列表，用于微调技能/项目排序（不新增内容）。
    """
    preset = PRESETS.get(preset_key) or PRESETS["general"]
    focus = [f for f in (focus or []) if _norm(f)]
    _, sections = split_sections(master_md)

    name, contact = extract_contact(get_section(sections, "基本信息"))
    name = name or "（姓名待填）"

    if intent:
        target = _norm(intent)
    elif job and (job.get("company") or job.get("title")):
        target = f"应聘 {job.get('company', '')} · {job.get('title', '')}；方向：{preset['label']}"
    else:
        target = preset["intent"]

    out = [f"# {name} · 简历", ""]
    out.append(f"> 求职意向：{target}")
    out.append("")
    if contact:
        out.append(contact)
        out.append("")
    p = preset.get("projects") or []
    sk = preset.get("skills") or []
    if p or sk:
        out.append(f"> 版本侧重点：{preset['label']}")
        out.append("")

    # 教育背景
    edu = get_section(sections, "教育背景")
    if edu:
        out += ["## 教育背景", ""] + [ln for ln in edu if ln.strip()] + [""]

    # 专业技能（按侧重重排，原文保留）
    skills = _bullets(get_section(sections, "专业技能"))
    if skills:
        kws = sk + focus
        if kws:
            skills = sorted(skills, key=lambda ln: _score_by_keywords(ln, kws)[0])
        out += ["## 专业技能", ""] + skills + [""]

    # 项目经历（按侧重重排）
    projects = _split_projects(get_section(sections, "项目经历"))
    if projects:
        kws = p + focus
        if kws:
            projects = sorted(projects, key=lambda b: (_score_by_keywords(b[0], kws)[0],
                                                       -_score_by_keywords(" ".join(b[1]), kws)[1]))
        out += ["## 项目经历", ""]
        for head, body in projects:
            out += [f"### {head}", ""] + [ln for ln in body if ln.strip()] + [""]

    # 其他段落（竞赛与荣誉 / 实践等），跳过元信息段
    skip = ("基本信息", "教育背景", "专业技能", "项目经历")
    for head, lines in sections:
        if any(s in head for s in skip) or any(m in head for m in META_SECTIONS):
            continue
        body = [ln for ln in lines if ln.strip()]
        if body:
            out += [f"## {head}", ""] + body + [""]

    return "\n".join(out).rstrip() + "\n"


def list_presets():
    return [{"key": k, "label": v["label"], "intent": v["intent"]} for k, v in PRESETS.items()]
