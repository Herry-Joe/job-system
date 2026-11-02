#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobhunter.py — 个性化求职本地系统 CLI（纯标准库，零第三方依赖）

用法示例见 README.md。所有数据落在 job-system/data/ 下。
"""
import argparse
import csv
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse


def _console_encoding():
    """输出编码策略：写控制台时跟随控制台代码页，重定向/管道时用 utf-8。

    双击 .bat 时控制台是 GBK(936)，若强行把 stdout 设为 utf-8，
    Python 写出的字节和控制台解释方式不一致，中文提示会变乱码；
    反之在管道/重定向下用 cp936，下游按 utf-8 读取同样会乱码。
    """
    try:
        if not sys.stdout.isatty():
            return "utf-8"
    except Exception:
        return "utf-8"
    if os.name == "nt":
        try:
            import ctypes

            cp = ctypes.windll.kernel32.GetConsoleOutputCP()
            if cp:
                return f"cp{cp}"
        except Exception:
            pass
    return "utf-8"


if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(
            encoding=_console_encoding(), errors="replace", line_buffering=True
        )
    except Exception:
        try:
            sys.stdout.reconfigure(encoding=_console_encoding(), errors="replace")
        except Exception:
            pass

def _project_root():
    """项目根目录。

    优先级：
    1. JOBSYSTEM_ROOT 环境变量——桌面版找到数据目录后显式注入，避免打包后路径错乱；
    2. PyInstaller 打包后：__file__ 在临时解压目录 _MEIPASS 里，必须改用 exe 所在目录，
       否则 data/、resumes/ 会指向临时目录，用户数据等于每次启动都丢失；
    3. 源码运行：scripts/ 的上一级。
    """
    env = os.environ.get("JOBSYSTEM_ROOT")
    if env:
        return Path(env).resolve()
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


ROOT = _project_root()
DATA_DIR = ROOT / "data"
PROFILE_PATH = DATA_DIR / "profile.json"
DEFAULT_DB = DATA_DIR / "jobhunter.db"
BACKUP_DIR = ROOT / "backups"
OUTPUT_DIR = ROOT / "output"
RESUME_MASTER = ROOT / "resumes" / "master" / "resume-master.md"
VARIANTS_DIR = OUTPUT_DIR / "resumes" / "variants"
EMPLOYERS_PATH = DATA_DIR / "employers.json"
def _docx_python():
    """找一个能 import python-docx 的解释器。

    依次尝试：环境变量 JOBSYSTEM_DOCX_PYTHON → 当前解释器。
    都不可用时返回 None，调用方给出明确提示（而不是静默失败）。
    """
    env = os.environ.get("JOBSYSTEM_DOCX_PYTHON")
    if env and Path(env).is_file():
        return Path(env)
    try:
        import docx  # noqa: F401

        return Path(sys.executable)
    except ImportError:
        return None

if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
from resume_engine import PRESETS, list_presets, render as render_resume, suggest_preset  # noqa: E402
import resume_schema  # noqa: E402
from insights import (  # noqa: E402
    STAGES, STATUS_CN, TERMINALS, alias_hit,
    DEFAULT_FOLLOWUP_DAYS, DEFAULT_WEEKLY_GOAL, FOLLOWUP_HINT,
    load_settings, load_market_skills,
    build_followup, build_gap, build_weekly,
    add_interview, list_interviews, interview_stats,
)

SETTINGS_PATH = DATA_DIR / "settings.json"
MARKET_PATH = DATA_DIR / "market-skills.json"
RESUME_DATA = DATA_DIR / "resume.json"          # 结构化简历（简历制作页的编辑对象）


def _packed(sub: str) -> Path | None:
    """PyInstaller 打进包内的资源目录（_MEIPASS）；源码运行时返回 None。"""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        p = Path(base) / sub
        if p.exists():
            return p
    return None


def _web_dir() -> Path:
    """前端静态文件目录：打包后取 _MEIPASS/web，源码运行取 ROOT/web。"""
    return _packed("web") or (ROOT / "web")


def _script(name: str) -> Path:
    """定位脚本文件：打包后可能在 _MEIPASS/scripts，源码运行在 ROOT/scripts。"""
    packed = _packed(f"scripts/{name}")
    return packed if packed else (ROOT / "scripts" / name)

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    location TEXT DEFAULT '',
    url TEXT DEFAULT '',
    jd TEXT DEFAULT '',
    tags TEXT DEFAULT '',
    score REAL DEFAULT 0,
    score_detail TEXT DEFAULT '{}',
    status TEXT DEFAULT 'collected',
    created_at TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL,
    from_status TEXT,
    to_status TEXT,
    note TEXT DEFAULT '',
    created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_events_job ON events(job_id);
CREATE TABLE IF NOT EXISTS interviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER,
    company TEXT DEFAULT '',
    title TEXT DEFAULT '',
    round TEXT DEFAULT '',
    at TEXT DEFAULT '',
    mode TEXT DEFAULT '',
    questions TEXT DEFAULT '',
    answers TEXT DEFAULT '',
    rating INTEGER DEFAULT 0,
    result TEXT DEFAULT 'pending',
    created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_interviews_job ON interviews(job_id);
"""


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def load_profile():
    if not PROFILE_PATH.exists():
        sys.exit(f"[错误] 画像文件不存在: {PROFILE_PATH}")
    return json.loads(PROFILE_PATH.read_text(encoding="utf-8"))


def get_db(db_path):
    p = Path(db_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p))
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def score_jd(jd_text, profile):
    """确定性关键词加权评分：100 * 命中权重和 / 总权重和"""
    jd = (jd_text or "").lower()
    total, got = 0.0, 0.0
    matched, missing = [], []
    for sk in profile.get("skills", []):
        w = float(sk.get("weight", 0))
        total += w
        hit = None
        for alias in sk.get("aliases", []):
            if alias_hit(alias, jd):
                hit = alias
                break
        if hit:
            got += w
            matched.append({"name": sk["name"], "weight": w, "alias": hit})
        else:
            missing.append({"name": sk["name"], "weight": w})
    matched.sort(key=lambda x: -x["weight"])
    missing.sort(key=lambda x: -x["weight"])
    score = round(100.0 * got / total, 1) if total else 0.0
    return score, {"matched": matched, "missing": missing, "score": score}


def can_move(cur, nxt):
    if cur in TERMINALS:
        return False
    if nxt in ("rejected", "dropped"):
        return True
    order = {s: i for i, s in enumerate(STAGES)}
    return nxt in order and order[nxt] > order[cur]


def allowed_moves(cur):
    """当前状态可流转到的目标状态列表（不含自身），供看板下拉使用"""
    return [s for s in STATUS_CN if s != cur and can_move(cur, s)]


def fmt_row(row):
    d = dict(row)
    d["status_cn"] = STATUS_CN.get(d["status"], d["status"])
    return d


def _disp_width(text):
    """终端显示宽度：中文/全角占 2 列，避免表格错位。"""
    import unicodedata

    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in str(text))


def _pad(text, width):
    text = str(text)
    return text + " " * max(0, width - _disp_width(text))


def print_table(rows, cols):
    if not rows:
        print("(空)")
        return
    widths = {c: max(_disp_width(c), *(_disp_width(r[c]) for r in rows)) for c in cols}
    line = " | ".join(_pad(c, widths[c]) for c in cols)
    print(line)
    print("-" * _disp_width(line))
    for r in rows:
        print(" | ".join(_pad(r[c], widths[c]) for c in cols))


# ---------------- commands ----------------

def cmd_init(args):
    conn = get_db(args.db)
    conn.close()
    print(f"[OK] 数据库就绪: {args.db}")


def create_job(conn, profile, company, title, location="", url="", tags="", jd="", note="录入岗位"):
    """录入岗位并返回 (job_id, score, detail)。CLI 与 Web 共用同一口径。"""
    text_for_score = "\n".join([company, title, tags or "", jd or ""])
    score, detail = score_jd(text_for_score, profile)
    ts = now()
    cur = conn.execute(
        "INSERT INTO jobs (company,title,location,url,jd,tags,score,score_detail,status,created_at,updated_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (company, title, location or "", url or "", jd or "",
         tags or "", score, json.dumps(detail, ensure_ascii=False),
         "collected", ts, ts),
    )
    job_id = cur.lastrowid
    conn.execute(
        "INSERT INTO events (job_id,from_status,to_status,note,created_at) VALUES (?,?,?,?,?)",
        (job_id, None, "collected", note, ts),
    )
    conn.commit()
    return job_id, score, detail


def cmd_add_job(args):
    profile = load_profile()
    if args.jd_file and args.jd_file != "-":
        jd = Path(args.jd_file).read_text(encoding="utf-8")
    elif args.jd_file == "-" or not sys.stdin.isatty():
        jd = sys.stdin.read()
    else:
        jd = ""
    conn = get_db(args.db)
    job_id, score, detail = create_job(
        conn, profile, args.company, args.title, args.location, args.url, args.tags, jd
    )
    conn.close()
    print(f"[OK] 已录入 #{job_id} {args.company} · {args.title}")
    print(f"     匹配分: {score}  命中技能: {', '.join(m['name'] for m in detail['matched'][:8]) or '(无)'}")


def cmd_list(args):
    conn = get_db(args.db)
    sql = "SELECT id,company,title,location,score,status,updated_at FROM jobs"
    params = []
    if args.status:
        sql += " WHERE status = ?"
        params.append(args.status)
    sql += " ORDER BY score DESC, updated_at DESC"
    rows = [fmt_row(r) for r in conn.execute(sql, params).fetchall()]
    conn.close()
    for r in rows:
        r["score"] = str(r["score"])
    print_table(rows, ["id", "company", "title", "location", "score", "status_cn", "updated_at"])


def fetch_job(conn, job_id):
    row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if not row:
        sys.exit(f"[错误] 岗位不存在: #{job_id}")
    return row


def cmd_show(args):
    conn = get_db(args.db)
    job = fmt_row(fetch_job(conn, args.job_id))
    detail = json.loads(job["score_detail"] or "{}")
    print(f"#{job['id']} {job['company']} · {job['title']}")
    print(f"  地点: {job['location'] or '-'}   状态: {job['status_cn']}   匹配分: {job['score']}")
    print(f"  链接: {job['url'] or '-'}   标签: {job['tags'] or '-'}")
    print(f"  录入: {job['created_at']}   更新: {job['updated_at']}")
    if detail.get("matched"):
        print("  命中技能: " + ", ".join(f"{m['name']}({m['weight']})" for m in detail["matched"]))
    if detail.get("missing"):
        print("  缺失技能: " + ", ".join(f"{m['name']}({m['weight']})" for m in detail["missing"][:8]))
    if job["jd"]:
        preview = job["jd"].strip().replace("\n", " ")[:160]
        print(f"  JD 摘要: {preview}...")
    print("  时间线:")
    for e in conn.execute("SELECT * FROM events WHERE job_id=? ORDER BY created_at, id", (args.job_id,)):
        fr = e["from_status"] or "(新)"
        print(f"    {e['created_at']}  {fr} -> {e['to_status']}  {e['note'] or ''}")
    conn.close()


def cmd_match(args):
    profile = load_profile()
    conn = get_db(args.db)
    job = fetch_job(conn, args.job_id)
    text = "\n".join([job["company"], job["title"], job["tags"] or "", job["jd"] or ""])
    score, detail = score_jd(text, profile)
    conn.execute(
        "UPDATE jobs SET score=?, score_detail=?, updated_at=? WHERE id=?",
        (score, json.dumps(detail, ensure_ascii=False), now(), args.job_id),
    )
    conn.commit()
    conn.close()
    print(f"#{args.job_id} 匹配分: {score}")
    rows = [{"技能": m["name"], "权重": m["weight"], "命中别名": m["alias"]} for m in detail["matched"]]
    print_table(rows, ["技能", "权重", "命中别名"])
    if detail["missing"]:
        print("缺失(高权重优先): " + ", ".join(f"{m['name']}({m['weight']})" for m in detail["missing"][:10]))


def cmd_pipeline(args):
    conn = get_db(args.db)
    job = fetch_job(conn, args.job_id)
    cur_status = job["status"]
    nxt = args.to
    if nxt not in STATUS_CN:
        sys.exit(f"[错误] 未知状态: {nxt}  可选: {', '.join(STATUS_CN)}")
    if not can_move(cur_status, nxt):
        sys.exit(f"[错误] 不允许的状态流转: {cur_status} -> {nxt}")
    ts = now()
    conn.execute("UPDATE jobs SET status=?, updated_at=? WHERE id=?", (nxt, ts, args.job_id))
    conn.execute(
        "INSERT INTO events (job_id,from_status,to_status,note,created_at) VALUES (?,?,?,?,?)",
        (args.job_id, cur_status, nxt, args.note or "", ts),
    )
    conn.commit()
    conn.close()
    print(f"[OK] #{args.job_id} {cur_status} -> {nxt}")


def cmd_stats(args):
    conn = get_db(args.db)
    counts = {r["status"]: r["c"] for r in conn.execute("SELECT status, COUNT(*) c FROM jobs GROUP BY status")}
    total = sum(counts.values())
    print(f"岗位总数: {total}")
    print()
    print("状态分布:")
    rows = [{"状态": STATUS_CN.get(s, s), "数量": counts.get(s, 0)} for s in STAGES + ["rejected", "dropped"]]
    print_table(rows, ["状态", "数量"])
    collected = counts.get("collected", 0) + counts.get("evaluated", 0) + sum(
        counts.get(s, 0) for s in STAGES[2:]) + counts.get("rejected", 0) + counts.get("dropped", 0)
    applied = counts.get("applied", 0) + sum(counts.get(s, 0) for s in ["written_test", "interviewing", "offer"]) + counts.get("rejected", 0)
    interviewing = counts.get("interviewing", 0) + counts.get("offer", 0)
    offer = counts.get("offer", 0)

    def rate(a, b):
        return f"{100.0 * a / b:.1f}%" if b else "-"

    print()
    print("转化漏斗:")
    print(f"  收集 -> 投递 : {rate(applied, collected)}  ({applied}/{collected})")
    print(f"  投递 -> 面试 : {rate(interviewing, applied)}  ({interviewing}/{applied})")
    print(f"  面试 -> Offer: {rate(offer, interviewing)}  ({offer}/{interviewing})")
    conn.close()


def cmd_tailor(args):
    """生成 JD 定制建议书（确定性数据）；正式改写交给 WorkBuddy job-hunter 技能。"""
    profile = load_profile()
    conn = get_db(args.db)
    job = fmt_row(fetch_job(conn, args.job_id))
    text = "\n".join([job["company"], job["title"], job["tags"] or "", job["jd"] or ""])
    score, detail = score_jd(text, profile)

    jd_low = text.lower()
    proj_scores = []
    for rel in profile.get("projects", []):
        p = ROOT / rel
        content = p.read_text(encoding="utf-8") if p.exists() else ""
        c_low = content.lower()
        hits = [m["name"] for m in detail["matched"] if m["alias"].lower() in c_low]
        proj_scores.append({"file": rel, "name": p.stem, "hits": hits, "n": len(hits)})
    proj_scores.sort(key=lambda x: -x["n"])

    lines = []
    lines.append(f"# 简历定制建议 · {job['company']} · {job['title']}")
    lines.append("")
    lines.append(f"- 岗位编号: #{job['id']}   生成时间: {now()}")
    lines.append(f"- 匹配分: **{score}** / 100")
    lines.append(f"- 状态: {job['status_cn']}")
    lines.append("")
    lines.append("## 一、关键词覆盖检查表")
    lines.append("")
    lines.append("| 技能 | 权重 | 状态 | 命中别名 |")
    lines.append("|---|---|---|---|")
    for m in detail["matched"]:
        lines.append(f"| {m['name']} | {m['weight']} | ✅ 命中 | {m['alias']} |")
    for m in detail["missing"][:10]:
        lines.append(f"| {m['name']} | {m['weight']} | ❌ 缺失 | - |")
    lines.append("")
    lines.append("## 二、推荐项目顺序")
    lines.append("")
    for i, p in enumerate(proj_scores, 1):
        hits = ", ".join(p["hits"]) or "(无直接命中)"
        lines.append(f"{i}. `{p['name']}` — 与 JD 重叠技能: {hits}")
    lines.append("")
    lines.append("## 三、改写建议（确定性）")
    lines.append("")
    matched_names = [m["name"] for m in detail["matched"]]
    lines.append(f"- 「专业技能」段按命中顺序前置: {', '.join(matched_names[:8]) or '(无)'}")
    if detail["missing"]:
        miss = ", ".join(m["name"] for m in detail["missing"][:5])
        lines.append(f"- 高权重缺失项: {miss} — 仅在真实经历可支撑时举例，禁止编造")
    top_proj = proj_scores[0]["name"] if proj_scores else "-"
    lines.append(f"- 「项目经历」段把 `{top_proj}` 提到首位，描述句中显式出现 JD 关键词")
    lines.append("- 项目描述保持「动作 + 技术 + 量化结果」句式，删去与 JD 无关的细节")
    lines.append("")
    lines.append("## 四、下一步")
    lines.append("")
    lines.append("- 在 WorkBuddy 中说「按这份建议生成定制简历」，由 job-hunter 技能完成正式改写并导出 Word。")

    out_dir = OUTPUT_DIR / "resumes" / "variants"
    out_dir.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^\w\-]+", "-", job["company"]).strip("-") or "job"
    out = out_dir / f"resume-{job['id']}-{slug}-建议.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[OK] 定制建议已生成: {out}")
    print(f"     匹配分: {score}   推荐首项目: {top_proj}")
    conn.close()


def cmd_export(args):
    conn = get_db(args.db)
    rows = conn.execute("SELECT * FROM jobs ORDER BY score DESC").fetchall()
    out_dir = OUTPUT_DIR / "export"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"jobs-{datetime.now().strftime('%Y%m%d-%H%M%S')}.csv"
    cols = ["id", "company", "title", "location", "url", "tags", "score", "status", "created_at", "updated_at"]
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in rows:
            w.writerow([r[c] for c in cols])
    conn.close()
    print(f"[OK] 导出 {len(rows)} 条: {out}")


def cmd_backup(args):
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    src = Path(args.db)
    if not src.exists():
        sys.exit(f"[错误] 数据库不存在: {src}")
    dst = BACKUP_DIR / f"jobhunter-{datetime.now().strftime('%Y%m%d-%H%M%S')}.db"
    shutil.copy2(src, dst)
    print(f"[OK] 备份完成: {dst}")


# ---------------- insights: followup / gap / weekly / interview ----------------

def _gap_bundle(conn, top_n=12):
    """差距分析的公共装配：画像 + 市场词表 + 素材全文。CLI 与 Web 共用。"""
    profile = load_profile()
    market = load_market_skills(MARKET_PATH)
    return build_gap(conn, profile, market, ROOT, top_n=top_n)


def cmd_followup(args):
    settings = load_settings(SETTINGS_PATH)
    conn = get_db(args.db)
    data = build_followup(conn, settings)
    conn.close()
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return

    lim = data["limits"]
    print(f"待跟进 · 超期 {data['overdue_n']} 个 / 临期 {data['due_soon_n']} 个")
    print("节奏: " + "  ".join(f"{STATUS_CN[k]}{v}天" for k, v in lim.items()))
    print()
    if not data["items"]:
        print("没有需要处理的岗位。要么节奏很好，要么看板是空的。")
        return
    rows = []
    for it in data["items"]:
        flag = "超期" if it["state"] == "overdue" else "临期"
        rows.append({
            "!": flag,
            "ID": it["id"],
            "公司": it["company"],
            "岗位": it["title"],
            "状态": it["status_cn"],
            "停留": f"{it['days']}天",
            "上限": f"{it['limit']}天",
        })
    print_table(rows, ["!", "ID", "公司", "岗位", "状态", "停留", "上限"])
    print()
    for it in data["items"]:
        if it["state"] == "overdue":
            print(f"  #{it['id']} {it['label']} {it['days']} 天 → {it['hint']}")
    print()
    print("处理方式: python scripts/jobhunter.py pipeline <ID> --to <状态> [--note \"…\"]")


def cmd_gap(args):
    conn = get_db(args.db)
    data = _gap_bundle(conn, args.top)
    conn.close()
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return

    s = data["summary"]
    print(f"技能差距 · 基于 {data['job_count']} 个岗位 JD（市场词表更新 {data['market_updated'] or '-'}）")
    print(f"有料没写 {s['write']} 项 / 真缺口 {s['learn']} 项 / 只有声明没证据 {s['weak']} 项 / 已占住 {s['have']} 项")
    print()
    if not data["items"]:
        if data["job_count"] == 0:
            print("岗位库还是空的。先录几个目标岗位，差距才有参照物。")
        else:
            print("没有识别到差距——要么这些 JD 确实没提你不会的东西，要么 market-skills.json 该补词了。")
        return

    tag = {"write": "改简历", "learn": "要补", "weak": "补证据", "have": "已占住"}
    rows = [{
        "动作": tag[i["status"]],
        "优先级": i["priority"],
        "技能": i["name"],
        "类别": i["category"],
        "提及": f"{i['freq']}个",
        "重要度": f"{i['weight']}/10",
    } for i in data["items"]]
    print_table(rows, ["动作", "优先级", "技能", "类别", "提及", "重要度"])
    print()
    for i in data["items"]:
        if i["status"] == "write":
            print(f"  [改简历] {i['name']} — 项目卡里有素材，简历没写出来（我的「{i['my_skill']}」）")
    for i in data["items"]:
        if i["status"] == "learn":
            print(f"  [要补] {i['name']} — {i['why']}")
    for i in data["items"]:
        if i["status"] == "weak":
            print(f"  [补证据] {i['name']} — 技能清单里声明了「{i['my_skill']}」，但简历和项目卡都没有能讲的例子")
    shown = len(data["items"])
    if shown < s["learn"] + s["write"] + s["weak"]:
        print(f"\n  （仅显示前 {shown} 条，用 --top 调整）")
    print()
    print("说明: 「改简历」十分钟见效先做；「要补」决定投递命中率；「补证据」要么补经历要么从简历删掉。")


def cmd_weekly(args):
    settings = load_settings(SETTINGS_PATH)
    conn = get_db(args.db)
    gap = _gap_bundle(conn, top_n=5)
    md = build_weekly(conn, settings, days=args.days, gap=gap)
    conn.close()
    if args.out:
        out = Path(args.out)
    else:
        out_dir = OUTPUT_DIR / "weekly"
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / f"weekly-{datetime.now():%Y%m%d}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(md, encoding="utf-8")
    print(md)
    print(f"\n[OK] 周报已保存: {out}")


def cmd_interview(args):
    conn = get_db(args.db)
    try:
        if args.act == "add":
            questions = args.questions
            if args.questions_file:
                questions = Path(args.questions_file).read_text(encoding="utf-8")
            company, title = args.company, args.title
            job_id = args.job
            if job_id:
                job = dict(fetch_job(conn, job_id))
                company = company or job["company"]
                title = title or job["title"]
            iid = add_interview(
                conn, job_id, company, title, args.round, args.at, args.mode,
                questions, args.answers, args.rating, args.result,
            )
            qn = len([q for q in (questions or "").splitlines() if q.strip()])
            print(f"[OK] 已记录面试 #{iid} {company} · {title} · {args.round or '未标注轮次'}（{qn} 道题）")
            print(f"     自评 {args.rating or '-'}/5   结果: {args.result}")
        elif args.act == "list":
            rows = list_interviews(conn, args.job)
            if not rows:
                print("(还没有面试记录)")
            else:
                print_table(
                    [{"ID": r["id"], "公司": r["company"], "轮次": r["round"] or "-",
                      "时间": (r["at"] or r["created_at"])[:16], "题数": len(r["question_list"]),
                      "自评": r["rating"] or "-", "结果": r["result_cn"]} for r in rows],
                    ["ID", "公司", "轮次", "时间", "题数", "自评", "结果"],
                )
        else:  # stats
            st = interview_stats(conn)
            print(f"面试记录 {st['total']} 场 · 待结果 {st['pending']} · 通过 {st['passed']}"
                  f" · 平均自评 {st['avg_rating'] or '-'}/5")
            if st["top_questions"]:
                print("\n被反复问到的题（≥2 次）:")
                for t in st["top_questions"]:
                    print(f"  ×{t['n']}  {t['q']}")
            else:
                print("\n还没有重复出现的题。多记几场，题库才会显形。")
    finally:
        conn.close()


# ---------------- employers library ----------------

def load_employers():
    if not EMPLOYERS_PATH.exists():
        raise ValueError(f"企业库不存在: {EMPLOYERS_PATH}")
    return json.loads(EMPLOYERS_PATH.read_text(encoding="utf-8"))


def filter_employers(data, category="", region="", keyword=""):
    items = data.get("employers", [])
    if category:
        items = [e for e in items if e.get("category") == category]
    if region:
        items = [e for e in items if region in ((e.get("region") or "") + (e.get("province") or ""))]
    if keyword:
        k = keyword.lower()
        items = [
            e for e in items
            if k in " ".join([
                e.get("name", ""), e.get("short", ""), e.get("group", ""),
                e.get("region", ""), " ".join(e.get("fit") or []), e.get("notes", ""),
            ]).lower()
        ]
    return sorted(items, key=lambda e: (e.get("priority", 9), e.get("category", ""), e.get("short", "")))


def cmd_employers(args):
    data = load_employers()
    items = filter_employers(data, args.category, args.region, args.keyword)
    cats = data.get("categories", {})
    print(f"企业库 · {len(items)} 家（数据更新 {data.get('updated', '-')}）")
    print("优先级 1=主攻 2=重点 3=保底；招聘入口以官方公告为准\n")
    cur_cat = None
    for e in items:
        cat = e.get("category", "")
        if cat != cur_cat:
            cur_cat = cat
            print(f"[{cats.get(cat, cat)}]")
        print(f"  P{e.get('priority', 9)} {e['name']}")
        print(f"      区域: {e.get('region', '-')} | 对口: {', '.join(e.get('fit') or [])}")
        if e.get("recruit"):
            print(f"      招聘: {e['recruit']}")
        if e.get("channel"):
            print(f"      渠道: {e['channel']}")
        if e.get("notes"):
            print(f"      备注: {e['notes']}")
    if not items:
        print("(无匹配企业)")


# ---------------- resume variants ----------------

def _slug(text):
    return re.sub(r"[^\w\-]+", "-", text or "").strip("-") or "resume"


def _unique_path(directory, stem, suffix=".md"):
    p = directory / f"{stem}{suffix}"
    i = 2
    while p.exists():
        p = directory / f"{stem}-{i}{suffix}"
        i += 1
    return p


def generate_variant(conn, job_id=None, emphasis="auto", intent="", focus=""):
    """按侧重点生成定制简历（只重排主源内容，不新增经历）"""
    if not RESUME_MASTER.exists():
        raise ValueError(f"简历主源不存在: {RESUME_MASTER}")
    master = RESUME_MASTER.read_text(encoding="utf-8")
    job = dict(fetch_job(conn, int(job_id))) if job_id else None
    jd_text = " ".join([job["company"], job["title"], job.get("tags") or "", job.get("jd") or ""]) if job else ""
    key = emphasis if emphasis and emphasis != "auto" else (suggest_preset(jd_text) if job else "general")
    if key not in PRESETS:
        raise ValueError(f"未知侧重点: {key}")
    focus_list = [x for x in re.split(r"[,，、\s]+", focus or "") if x]
    md = render_resume(master, key, job=job, intent=intent or None, focus=focus_list)

    VARIANTS_DIR.mkdir(parents=True, exist_ok=True)
    base = f"resume-{job['id']}" if job else "resume-manual"
    company = job.get("company") if job else "自选"
    stem = f"{base}-{_slug(company)}-{_slug(PRESETS[key]['label'])}"
    out = _unique_path(VARIANTS_DIR, stem)
    out.write_text(md, encoding="utf-8")
    return {
        "path": str(out),
        "file": str(out.relative_to(ROOT)),
        "content": md,
        "emphasis": key,
        "label": PRESETS[key]["label"],
        "job_id": job["id"] if job else None,
        "company": company if job else "",
    }


def export_variant_docx(md_path):
    """用托管 venv 的 python-docx 导出 Word"""
    md_path = Path(md_path).resolve()
    variants_root = VARIANTS_DIR.resolve()
    if variants_root not in md_path.parents:
        raise ValueError("非法路径：只允许导出 output/resumes/variants 下的文件")
    if not md_path.exists():
        raise ValueError(f"文件不存在: {md_path.name}")
    dst = md_path.with_suffix(".docx")
    py = _docx_python()
    if not py:
        raise RuntimeError("未找到带 python-docx 的环境：pip install python-docx，"
                           "或用 JOBSYSTEM_DOCX_PYTHON 指定解释器路径")
    proc = subprocess.run(
        [str(py), str(ROOT / "scripts" / "export_docx.py"), str(md_path), str(dst)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        stdin=subprocess.DEVNULL,   # windowed 打包后无 stdin，子进程继承会出问题
    )
    if proc.returncode != 0 or not dst.exists():
        msg = (proc.stderr or proc.stdout or "导出失败（缺少 python-docx？）").strip()
        raise RuntimeError(msg.splitlines()[-1][:300])
    return {"docx": str(dst.relative_to(ROOT)), "path": str(dst)}


def save_master_resume(content):
    """保存主源，旧版自动备份到 backups/resume/（保持原有换行风格）"""
    if not (content or "").strip():
        raise ValueError("内容为空，未保存")
    RESUME_MASTER.parent.mkdir(parents=True, exist_ok=True)
    nl = "\n"
    if RESUME_MASTER.exists():
        with open(RESUME_MASTER, "rb") as f:
            nl = "\r\n" if b"\r\n" in f.read(4096) else "\n"
        bdir = BACKUP_DIR / "resume"
        bdir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(RESUME_MASTER, bdir / f"resume-master-{datetime.now():%Y%m%d-%H%M%S}.md")
    data = content.replace("\r\n", "\n").replace("\n", nl)
    with open(RESUME_MASTER, "wb") as f:
        f.write(data.encode("utf-8"))
    return {"file": str(RESUME_MASTER.relative_to(ROOT)), "chars": len(content)}


def cmd_gen_resume(args):
    conn = get_db(args.db)
    try:
        info = generate_variant(conn, args.job_id, args.emphasis, args.intent, args.focus)
    finally:
        conn.close()
    print(f"[OK] 定制简历已生成: {info['file']}  (侧重点: {info['label']})")
    if args.docx:
        out = export_variant_docx(info["path"])
        print(f"[OK] Word 已导出: {out['docx']}")


# ---------------- web dashboard ----------------

DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>求职作战看板</title>
<style>
*{box-sizing:border-box}
body{font-family:"Segoe UI","Microsoft YaHei",sans-serif;margin:0;background:#F7F8FA;color:#1F2329}
.wrap{max-width:1180px;margin:0 auto;padding:24px}
header{display:flex;align-items:baseline;gap:12px;flex-wrap:wrap}
h1{font-size:20px;font-weight:600;margin:0}
.muted{color:#888780;font-size:12px}
h2{font-size:15px;font-weight:600;margin:28px 0 12px;display:flex;align-items:center;gap:8px}
h2 .count{font-size:12px;font-weight:400;color:#888780}
.cards{display:flex;gap:12px;flex-wrap:wrap}
.card{background:#fff;border:1px solid #E3E6EB;border-radius:12px;padding:14px 18px;min-width:104px;cursor:pointer;transition:.15s}
.card:hover{border-color:#B9C6DA;transform:translateY(-1px)}
.card.active{border-color:#3B82C4;box-shadow:0 0 0 2px rgba(59,130,196,.18)}
.card .n{font-size:24px;font-weight:600;font-variant-numeric:tabular-nums}
.card .t{font-size:12px;color:#5F5E5A}
.funnel{background:#fff;border:1px solid #E3E6EB;border-radius:12px;padding:18px 20px}
.frow{display:grid;grid-template-columns:120px 1fr 110px;align-items:center;gap:14px;padding:9px 0}
.frow+.frow{border-top:1px dashed #EEF0F3}
.frow .lab{font-size:13px;color:#444441}
.fbar{height:14px;background:#EEF1F5;border-radius:999px;overflow:hidden}
.fbar i{display:block;height:100%;border-radius:999px;background:linear-gradient(90deg,#5B9BD5,#3B82C4);transition:width .4s}
.frow .val{font-size:13px;text-align:right;font-variant-numeric:tabular-nums;color:#333}
.toolbar{display:flex;gap:10px;align-items:center;margin:0 0 12px;flex-wrap:wrap}
input[type=search],select,button{font:inherit;padding:6px 11px;border-radius:8px;border:1px solid #D0D7E2;background:#fff;color:#1F2329}
input[type=search]{min-width:220px}
button{cursor:pointer;transition:.15s}
button:hover{background:#F0F4F9}
button.primary{background:#3B82C4;border-color:#3B82C4;color:#fff}
button.primary:hover{background:#2E6BA3}
button.danger{background:#fff;border-color:#E0B4B4;color:#B54A4A}
table{width:100%;border-collapse:collapse;background:#fff;border:1px solid #E3E6EB;border-radius:12px;overflow:hidden}
th,td{padding:10px 12px;text-align:left;font-size:13px;border-bottom:1px solid #EEF0F3}
th{background:#F1F3F6;font-weight:600;color:#444441;white-space:nowrap}
tr:last-child td{border-bottom:none}
tbody tr{cursor:pointer}
tbody tr:hover{background:#F7FAFD}
.tag{display:inline-block;padding:2px 8px;border-radius:999px;font-size:12px;background:#E6F1FB;color:#0C447C;font-variant-numeric:tabular-nums}
.tag.hi{background:#E3F3E8;color:#1F7A3D}
.tag.mid{background:#FCF3DD;color:#8A6217}
.tag.lo{background:#F3E9E9;color:#9A4141}
.status-pill{display:inline-block;padding:2px 9px;border-radius:999px;font-size:12px;background:#EEF1F5;color:#444441}
.status-pill.applied{background:#E6F1FB;color:#0C447C}
.status-pill.written_test{background:#EDE7F6;color:#5B3FA0}
.status-pill.interviewing{background:#FFF3E0;color:#A85E12}
.status-pill.offer{background:#E3F3E8;color:#1F7A3D}
.status-pill.rejected,.status-pill.dropped{background:#F5EAEA;color:#9A4141}
/* drawer */
.mask{position:fixed;inset:0;background:rgba(31,35,41,.35);opacity:0;pointer-events:none;transition:.2s;z-index:40}
.mask.open{opacity:1;pointer-events:auto}
.drawer{position:fixed;top:0;right:-520px;width:min(520px,94vw);height:100vh;background:#fff;z-index:50;transition:right .25s ease;display:flex;flex-direction:column;box-shadow:-8px 0 32px rgba(31,35,41,.12)}
.drawer.open{right:0}
.drawer .head{padding:18px 22px 14px;border-bottom:1px solid #E3E6EB;display:flex;justify-content:space-between;align-items:flex-start;gap:12px}
.drawer .head h3{margin:0 0 4px;font-size:16px}
.drawer .body{padding:18px 22px 40px;overflow:auto;flex:1}
.drawer h4{font-size:13px;margin:20px 0 8px;color:#5F5E5A;font-weight:600;letter-spacing:.2px}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.chip{font-size:12px;padding:3px 9px;border-radius:999px;background:#E3F3E8;color:#1F7A3D}
.chip.miss{background:#F5EAEA;color:#9A4141}
.timeline{list-style:none;margin:0;padding:0}
.timeline li{position:relative;padding:0 0 14px 18px;border-left:2px solid #E3E6EB;margin-left:5px}
.timeline li::before{content:"";position:absolute;left:-6px;top:4px;width:10px;height:10px;border-radius:50%;background:#3B82C4}
.timeline .when{font-size:12px;color:#888780}
.timeline .what{font-size:13px}
.jdbox{white-space:pre-wrap;font-size:12.5px;line-height:1.7;color:#333;background:#F7F8FA;border:1px solid #EEF0F3;border-radius:10px;padding:12px;max-height:260px;overflow:auto}
.close{border:none;background:#F1F3F6;border-radius:8px;width:30px;height:30px;font-size:16px;line-height:1;color:#5F5E5A}
.meta-grid{display:grid;grid-template-columns:70px 1fr;gap:6px 10px;font-size:13px}
.meta-grid .k{color:#888780}
.status-actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:8px}
.noteinput{width:100%;margin-top:8px;font:inherit;padding:7px 10px;border-radius:8px;border:1px solid #D0D7E2}
#toast{position:fixed;left:50%;bottom:28px;transform:translateX(-50%) translateY(20px);background:#1F2329;color:#fff;padding:10px 18px;border-radius:10px;font-size:13px;opacity:0;pointer-events:none;transition:.25s;z-index:99}
#toast.show{opacity:1;transform:translateX(-50%) translateY(0)}
.empty{text-align:center;color:#888780;padding:36px 0;font-size:13px}
@media(max-width:720px){.frow{grid-template-columns:1fr}.frow .val{text-align:left}}
/* tabs + resume workspace */
.tabs{display:flex;gap:8px;margin-left:auto}
.tabs button{padding:7px 16px;border-radius:9px;border:1px solid #D0D7E2;background:#fff}
.tabs button.on{background:#3B82C4;border-color:#3B82C4;color:#fff}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:16px;align-items:start}
@media(max-width:940px){.grid2{grid-template-columns:1fr}}
.panel{background:#fff;border:1px solid #E3E6EB;border-radius:12px;padding:16px 18px}
.editor{width:100%;height:540px;font-family:Consolas,"Courier New",monospace;font-size:12.5px;line-height:1.6;border:1px solid #E3E6EB;border-radius:10px;padding:12px;resize:vertical;color:#1F2329}
.preview{white-space:pre-wrap;background:#F7F8FA;border:1px solid #EEF0F3;border-radius:10px;padding:12px;font-size:12px;line-height:1.7;max-height:380px;overflow:auto;margin:10px 0 0}
.form{display:flex;flex-direction:column;gap:10px}
.form label{display:flex;flex-direction:column;gap:4px;font-size:12px;color:#5F5E5A}
.form input,.form select,.form textarea{font:inherit;padding:7px 10px;border-radius:8px;border:1px solid #D0D7E2;background:#fff;color:#1F2329}
.row{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:10px;font-size:13px}
.modal{position:fixed;top:50%;left:50%;width:min(640px,94vw);max-height:86vh;overflow:auto;background:#fff;border-radius:14px;padding:20px 22px;z-index:60;opacity:0;pointer-events:none;transform:translate(-50%,-46%) scale(.98);transition:.18s;box-shadow:0 16px 48px rgba(31,35,41,.18)}
.modal.open{opacity:1;pointer-events:auto;transform:translate(-50%,-50%) scale(1)}
.modal h3{margin:0 0 14px;font-size:16px}
.modal .form textarea{min-height:150px;resize:vertical}
.vitem{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:8px 0;border-bottom:1px dashed #EEF0F3;font-size:12.5px}
.vitem:last-child{border-bottom:none}
.vitem .nm{cursor:pointer;color:#2E6BA3;word-break:break-all}
.vitem .ops{display:flex;gap:6px;flex:0 0 auto}
.small{padding:3px 9px;font-size:12px;border-radius:7px}
.hintline{font-size:12px;color:#888780;margin-top:8px;line-height:1.6}
/* employers */
.chipbtn{padding:6px 13px;border-radius:999px;border:1px solid #D0D7E2;background:#fff;font-size:12.5px}
.chipbtn.on{background:#3B82C4;border-color:#3B82C4;color:#fff}
.emp-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(330px,1fr));gap:14px}
.emp-card{background:#fff;border:1px solid #E3E6EB;border-radius:12px;padding:16px;display:flex;flex-direction:column;gap:8px}
.emp-card h3{margin:0;font-size:14.5px;line-height:1.45}
.emp-meta{font-size:12px;color:#6B7280;display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.emp-meta .badge{padding:2px 8px;border-radius:999px;font-size:11.5px;font-weight:600}
.p1{background:#FDE8E8;color:#B42318}
.p2{background:#FEF3E2;color:#B45309}
.p3{background:#EEF1F5;color:#4B5563}
.emp-fit{display:flex;gap:6px;flex-wrap:wrap}
.emp-fit span{font-size:11.5px;padding:2px 8px;border-radius:999px;background:#EEF4FB;color:#2E5E8C}
.emp-note{font-size:12px;color:#5F5E5A;line-height:1.65}
.emp-ops{display:flex;gap:8px;flex-wrap:wrap;margin-top:auto;padding-top:8px}
.emp-ops a,.emp-ops button{font-size:12.5px;padding:5px 11px;border-radius:8px;border:1px solid #D0D7E2;background:#fff;color:#1F2329;text-decoration:none;cursor:pointer}
.emp-ops a.primary{background:#3B82C4;border-color:#3B82C4;color:#fff}
/* insights + interview */
.todobar{display:flex;align-items:center;gap:10px;background:#FEF3E2;border:1px solid #F3D9A8;color:#8A6217;border-radius:10px;padding:10px 14px;font-size:13px;margin-top:14px}
.todobar.zero{background:#E8F5EC;border-color:#BFE3CA;color:#1F7A3D}
.todobar b{font-variant-numeric:tabular-nums;font-size:14px}
.todobar button{margin-left:auto;flex:0 0 auto}
.gaprow{padding:11px 0;border-bottom:1px dashed #EEF0F3}
.gaprow:last-child{border-bottom:none}
.gaprow .top{display:flex;align-items:center;gap:9px;font-size:13px}
.gaprow .nm2{font-weight:600;min-width:92px}
.gaprow .bar{flex:1;height:8px;background:#EEF1F5;border-radius:999px;overflow:hidden;min-width:60px}
.gaprow .bar i{display:block;height:100%;border-radius:999px;transition:width .35s}
.gaprow .why{font-size:12px;color:#6B7280;line-height:1.65;margin-top:5px;padding-left:2px}
.badge-w{font-size:11px;padding:2px 7px;border-radius:999px;font-weight:600;flex:0 0 auto}
.bw-write{background:#E3F3E8;color:#1F7A3D}
.bw-learn{background:#FDE8E8;color:#B42318}
.bw-weak{background:#FEF3E2;color:#B45309}
.bw-have{background:#EEF1F5;color:#4B5563}
.legend{display:flex;gap:14px;flex-wrap:wrap;font-size:12px;color:#5F5E5A;margin-bottom:6px}
.legend i{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:5px}
.ifold{margin-top:10px;border:1px solid #E3E6EB;border-radius:10px;padding:9px 12px}
.ifold summary{cursor:pointer;font-size:13px;color:#2E6BA3;outline:none}
.ifold .form{margin-top:10px}
.ifold textarea{min-height:66px;resize:vertical}
.ivitem{border-bottom:1px dashed #EEF0F3;padding:9px 0;font-size:12.5px}
.ivitem:last-child{border-bottom:none}
.ivitem .hd{display:flex;gap:8px;align-items:center;color:#5F5E5A;flex-wrap:wrap}
.ivitem .qs{margin:6px 0 0;padding-left:16px;color:#333;line-height:1.7}
.ivitem .ans{font-size:12px;color:#6B7280;line-height:1.6;margin-top:5px;border-left:2px solid #E3E6EB;padding-left:8px}
.misslabel{font-size:11.5px;color:#888780;margin:10px 0 5px}
.btnlike{display:inline-block;padding:9px 16px;border-radius:9px;background:#3B82C4;color:#fff;text-decoration:none;font-size:13px;white-space:nowrap;transition:.15s}
.btnlike:hover{background:#2E6BA3}
</style>
</head>
<body>
<div class="wrap">
<header>
  <h1>求职作战看板</h1>
  <div class="muted">本地 SQLite 数据源</div>
  <nav class="tabs">
    <button id="tabBoard" class="on" onclick="switchView('board')">看板</button>
    <button id="tabInsight" onclick="switchView('insight')">洞察</button>
    <button id="tabResume" onclick="switchView('resume')">简历工作台</button>
    <button id="tabEmployers" onclick="switchView('employers')">企业库</button>
  </nav>
</header>

<section id="view-board">

<div class="todobar zero" id="todoBar" style="display:none"></div>

<h2>漏斗总览</h2>
<div class="cards" id="cards"></div>
<div class="funnel" id="funnel" style="margin-top:12px"></div>

<h2>岗位列表 <span class="count" id="listCount"></span></h2>
<div class="toolbar">
  <input type="search" id="search" placeholder="搜索公司 / 岗位 / 地点 / 标签…">
  <select id="statusFilter">
    <option value="">全部状态</option>
  </select>
  <button id="refresh" title="刷新数据">刷新</button>
  <button class="primary" id="addJobBtn">＋ 新增岗位</button>
</div>
<table>
<thead><tr><th>ID</th><th>公司</th><th>岗位</th><th>地点</th><th>匹配分</th><th>状态</th><th>更新</th></tr></thead>
<tbody id="tbody"></tbody>
</table>
<div class="empty" id="empty" style="display:none">没有符合条件的岗位</div>
</section>

<section id="view-resume" style="display:none">
  <div class="panel" style="margin-bottom:16px;display:flex;align-items:center;gap:16px;flex-wrap:wrap">
    <div style="flex:1;min-width:280px">
      <div style="font-size:14.5px;font-weight:600;margin-bottom:5px">简历制作器（结构化 · 模板化）</div>
      <div class="muted" style="line-height:1.7">
        左边填内容、右边实时看 A4 成品；4 套模板一键换、段落可排序/隐藏；导出 PDF（打印）、Word、Markdown。
        数据存在 <code>data/resume.json</code>，与下方 Markdown 主源互相独立。
      </div>
    </div>
    <a class="btnlike" href="/resume-editor">打开简历制作器 →</a>
  </div>
  <div class="grid2">
    <div class="panel">
      <h2 style="margin-top:0">简历主源 <span class="count" id="masterPath"></span></h2>
      <textarea id="masterText" class="editor" spellcheck="false"></textarea>
      <div class="row">
        <button class="primary" onclick="saveMaster()">保存主源</button>
        <button onclick="loadMaster()">重新加载</button>
        <span class="muted" id="masterHint"></span>
      </div>
      <div class="hintline">保存前会自动备份旧版到 <code>backups/resume/</code>。主源只增改真实内容，定制版不会回写主源。</div>
    </div>
    <div>
      <div class="panel">
        <h2 style="margin-top:0">生成定制简历 <span class="count">按侧重点重排，不改写、不新增经历</span></h2>
        <div class="form">
          <label>关联岗位
            <select id="vJob"><option value="">不关联（手动选择侧重点）</option></select>
          </label>
          <label>侧重点
            <select id="vEmphasis"><option value="auto">自动（按 JD 判断）</option></select>
          </label>
          <label>求职意向（可覆盖）
            <input id="vIntent" placeholder="留空则按岗位/预设自动生成">
          </label>
          <label>排序关键词（可选）
            <input id="vFocus" placeholder="如：继电保护,PLC,储能 —— 仅调整条目顺序">
          </label>
          <div class="row" style="margin-top:2px">
            <button class="primary" onclick="genVariant()">生成</button>
            <button onclick="exportDocx()">导出 Word</button>
          </div>
        </div>
        <div id="vResult" style="display:none">
          <div class="row" style="margin-top:4px"><b id="vFile"></b><button class="small" onclick="copyVariant()">复制路径</button></div>
          <pre class="preview" id="vPreview"></pre>
        </div>
      </div>
      <div class="panel" style="margin-top:16px">
        <h2 style="margin-top:0">已有变体 <span class="count" id="vCount"></span></h2>
        <div id="vList"><div class="muted">暂无变体</div></div>
      </div>
    </div>
  </div>
</section>

<section id="view-employers" style="display:none">
  <div class="toolbar" style="margin-top:4px">
    <input type="search" id="eSearch" placeholder="搜索单位 / 对口方向 / 备注…">
    <button class="chipbtn on" data-cat="">全部</button>
    <button class="chipbtn" data-cat="grid">电网系</button>
    <button class="chipbtn" data-cat="generation">发电集团</button>
    <button class="chipbtn" data-cat="equipment">装备制造</button>
    <button class="chipbtn" data-cat="epc">电建/设计院</button>
    <button class="chipbtn" data-cat="defense">军工航天/电子</button>
    <button class="chipbtn" data-cat="local">省属国企</button>
    <span class="muted" id="eCount"></span>
  </div>
  <div class="hintline" style="margin:-4px 0 12px">
    招聘入口只收录官方渠道；标「待核实」的以官网/公众号公告为准。优先级 P1 主攻 · P2 重点 · P3 保底。
  </div>
  <div id="eGrid" class="emp-grid"></div>
</section>

<section id="view-insight" style="display:none">
  <div class="grid2">
    <div class="panel">
      <h2 style="margin-top:0">技能差距 <span class="count" id="gSub"></span></h2>
      <div class="legend">
        <span><i style="background:#3FA56A"></i>改简历：项目卡有素材、简历没写</span>
        <span><i style="background:#C4453F"></i>要补：JD 高频、画像里没有</span>
        <span><i style="background:#D98A1F"></i>补证据：只有声明，扛不住追问</span>
      </div>
      <div id="gapList"><div class="muted">加载中…</div></div>
    </div>
    <div>
      <div class="panel">
        <h2 style="margin-top:0">周报 <span class="count">投递节奏复盘，可直接存档</span></h2>
        <div class="row" style="margin-top:0">
          <select id="wDays">
            <option value="7">近 7 天</option>
            <option value="30">近 30 天</option>
            <option value="90">近 90 天（整个秋招）</option>
          </select>
          <button class="primary" onclick="genWeekly()">生成周报</button>
          <button onclick="copyWeekly()">复制全文</button>
        </div>
        <pre class="preview" id="wOut" style="max-height:420px">点「生成周报」，会按岗位库的真实流转算出来。</pre>
      </div>
      <div class="panel" style="margin-top:16px">
        <h2 style="margin-top:0">被反复问到的题 <span class="count" id="qSub"></span></h2>
        <div id="qList"><div class="muted">还没有面试记录。面完在岗位详情里记一场，这里会自动聚合。</div></div>
      </div>
    </div>
  </div>
</section>
</div>

<div class="mask" id="mask"></div>
<div class="modal" id="addModal">
  <h3>新增岗位</h3>
  <div class="form">
    <label>公司名 *<input id="ajCompany" placeholder="如：贵州电网有限责任公司"></label>
    <label>岗位名 *<input id="ajTitle" placeholder="如：自动化技术岗"></label>
    <label>地点<input id="ajLocation" placeholder="如：贵阳"></label>
    <label>链接<input id="ajUrl" placeholder="招聘页 URL（可选）"></label>
    <label>标签<input id="ajTags" placeholder="如：电网,自动化,校招"></label>
    <label>JD 原文<textarea id="ajJd" placeholder="粘贴 JD 全文：用于匹配评分与自动判断侧重点"></textarea></label>
    <div class="row">
      <button class="primary" onclick="submitJob()">保存并评分</button>
      <button onclick="closeAdd()">取消</button>
    </div>
  </div>
</div>
<aside class="drawer" id="drawer" aria-hidden="true">
  <div class="head">
    <div>
      <h3 id="dTitle">—</h3>
      <div class="muted" id="dSub"></div>
    </div>
    <button class="close" id="dClose">×</button>
  </div>
  <div class="body">
    <h4>基本信息</h4>
    <div class="meta-grid" id="dMeta"></div>
    <h4>技能匹配</h4>
    <div class="chips" id="dMatch"></div>
    <div class="misslabel" id="dMissLabel">我有、但这份 JD 没提到（不是缺陷，别误读）</div>
    <div class="chips" id="dMiss"></div>
    <h4>JD 原文</h4>
    <div class="jdbox" id="dJd"></div>
    <h4>投递时间线</h4>
    <ul class="timeline" id="dEvents"></ul>
    <h4>状态流转</h4>
    <div class="status-actions" id="dActions"></div>
    <input class="noteinput" id="dNote" placeholder="流转备注（可选），如：Boss 直聘投递">
    <h4>面试复盘</h4>
    <div id="dInterviews"><div class="muted">加载中…</div></div>
    <details class="ifold">
      <summary>＋ 记录一场面试</summary>
      <div class="form">
        <label>轮次<input id="iRound" placeholder="技术面 / 一面 / HR 面"></label>
        <label>日期<input id="iAt" type="date"></label>
        <label>形式<input id="iMode" placeholder="线上 / 线下"></label>
        <label>被问到的题（一行一道）<textarea id="iQuestions" placeholder="YOLO 模型怎么训练的，标了多少张？&#10;串口丢帧怎么处理的？"></textarea></label>
        <label>自己怎么答的 / 下次怎么改<textarea id="iAnswers" placeholder="哪里卡住了，下次补什么"></textarea></label>
        <div class="row" style="margin-top:0">
          <label style="flex:0 0 92px">自评 1-5<input id="iRating" type="number" min="0" max="5" value="3"></label>
          <label style="flex:0 0 118px">结果<select id="iResult"><option value="pending">等结果</option><option value="pass">通过</option><option value="fail">未通过</option></select></label>
        </div>
        <div class="row" style="margin-top:0">
          <button class="primary" onclick="addInterview()">保存</button>
          <span class="muted">题目会进「高频题」统计，多记几场就能看出被反复问什么</span>
        </div>
      </div>
    </details>
    <div class="row"><button id="dGenResume">生成定制简历 →</button></div>
  </div>
</aside>
<div id="toast"></div>

<script>
const CN={"collected":"已收集","evaluated":"已评估","applied":"已投递","written_test":"笔试","interviewing":"面试中","offer":"Offer","rejected":"已拒绝","dropped":"已放弃"};
const ORDER=["collected","evaluated","applied","written_test","interviewing","offer"];
let ALL=[];
let filterStatus="";
let filterText="";
let drawerJobId=null;
let PRESETS=[];
let currentVariant="";
let EMP=[];
let empCat="";
let empQ="";

function esc(s){return String(s??"").replace(/[&<>"']/g,m=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[m]));}
function scoreClass(s){return s>=70?"hi":s>=40?"mid":"lo";}
function toast(msg){const t=document.getElementById("toast");t.textContent=msg;t.classList.add("show");clearTimeout(t._h);t._h=setTimeout(()=>t.classList.remove("show"),2600);}

async function api(url,opt){
  const r=await fetch(url,opt);
  const j=await r.json().catch(()=>({}));
  if(!r.ok)throw new Error(j.error||("HTTP "+r.status));
  return j;
}

async function load(){
  try{
    const [jobs,stats]=await Promise.all([api("/api/jobs"),api("/api/stats")]);
    ALL=jobs;
    renderCards(stats);
    renderFunnel(stats.funnel);
    renderList();
    fillJobSelect();
  }catch(e){toast("加载失败："+e.message);}
  loadFollowup();
  applyHash();
}

function fillJobSelect(){
  const sel=document.getElementById("vJob");
  const cur=sel.value;
  sel.innerHTML='<option value="">不关联（手动选择侧重点）</option>'+
    ALL.map(j=>`<option value="${j.id}">#${j.id} ${esc(j.company)} · ${esc(j.title)}</option>`).join("");
  if(cur&&[...sel.options].some(o=>o.value===cur))sel.value=cur;
}

function renderCards(stats){
  const el=document.getElementById("cards");
  el.innerHTML=stats.cards.map(c=>{
    const key=Object.keys(CN).find(k=>CN[k]===c.label);
    const active=key&&filterStatus===key?" active":"";
    return `<div class="card${active}" data-status="${key||""}"><div class="n">${c.n}</div><div class="t">${esc(c.label)}</div></div>`;
  }).join("");
  el.querySelectorAll(".card").forEach(card=>{
    card.onclick=()=>{
      const s=card.dataset.status||"";
      filterStatus=(filterStatus===s)?"":s;
      document.getElementById("statusFilter").value=filterStatus;
      renderList();
      loadCardsOnly();
    };
  });
}

async function loadCardsOnly(){
  try{renderCards(await api("/api/stats"));}catch(e){}
}

function renderFunnel(rows){
  document.getElementById("funnel").innerHTML=rows.map(f=>{
    const pct=f.rate==null?0:f.rate;
    const label=f.rate==null?"-":f.rate.toFixed(1)+"%";
    return `<div class="frow">
      <div class="lab">${esc(f.label)}</div>
      <div class="fbar"><i style="width:${Math.min(100,pct)}%"></i></div>
      <div class="val"><strong>${label}</strong> · ${f.to_n}/${f.from_n}</div>
    </div>`;
  }).join("");
}

function renderList(){
  const q=filterText.trim().toLowerCase();
  let rows=ALL.filter(j=>{
    if(filterStatus&&j.status!==filterStatus)return false;
    if(!q)return true;
    return [j.company,j.title,j.location,j.tags].join(" ").toLowerCase().includes(q);
  });
  const tb=document.getElementById("tbody");
  document.getElementById("listCount").textContent=rows.length+" / "+ALL.length;
  document.getElementById("empty").style.display=rows.length?"none":"block";
  tb.innerHTML=rows.map(j=>`<tr data-id="${j.id}">
    <td>${j.id}</td>
    <td>${esc(j.company)}</td>
    <td>${esc(j.title)}</td>
    <td>${esc(j.location||"-")}</td>
    <td><span class="tag ${scoreClass(j.score)}">${j.score}</span></td>
    <td><span class="status-pill ${j.status}">${CN[j.status]||esc(j.status)}</span></td>
    <td class="muted">${esc((j.updated_at||"").slice(5,16))}</td>
  </tr>`).join("");
  tb.querySelectorAll("tr").forEach(tr=>tr.onclick=()=>openDrawer(+tr.dataset.id));
}

async function openDrawer(id){
  try{
    const j=await api("/api/jobs/"+id);
    drawerJobId=id;
    document.getElementById("dTitle").textContent=`#${j.id} ${j.company} · ${j.title}`;
    document.getElementById("dSub").innerHTML=
      `<span class="status-pill ${j.status}">${CN[j.status]||esc(j.status)}</span> · 匹配分 <span class="tag ${scoreClass(j.score)}">${j.score}</span>`;
    document.getElementById("dMeta").innerHTML=`
      <div class="k">地点</div><div>${esc(j.location||"-")}</div>
      <div class="k">链接</div><div>${j.url?`<a href="${esc(j.url)}" target="_blank" rel="noreferrer">${esc(j.url)}</a>`:"-"}</div>
      <div class="k">标签</div><div>${esc(j.tags||"-")}</div>
      <div class="k">录入</div><div>${esc(j.created_at||"-")}</div>
      <div class="k">更新</div><div>${esc(j.updated_at||"-")}</div>`;
    const d=j.score_detail||{matched:[],missing:[]};
    document.getElementById("dMatch").innerHTML=d.matched.length
      ? d.matched.map(m=>`<span class="chip">${esc(m.name)}（${m.weight}）</span>`).join("")
      : `<span class="muted">无命中技能</span>`;
    const miss=(d.missing||[]).slice(0,8);
    document.getElementById("dMissLabel").style.display=miss.length?"":"none";
    document.getElementById("dMiss").innerHTML=miss
      .map(m=>`<span class="chip miss">${esc(m.name)}（${m.weight}）</span>`).join("");
    document.getElementById("dJd").textContent=j.jd||"(未录入 JD)";
    document.getElementById("dEvents").innerHTML=(j.events||[]).length
      ? j.events.map(e=>`<li>
          <div class="when">${esc(e.created_at)} · ${esc(CN[e.from_status]||e.from_status||"新")} → ${esc(CN[e.to_status]||e.to_status)}</div>
          <div class="what">${esc(e.note||"")}</div>
        </li>`).join("")
      : `<li><div class="muted">暂无记录</div></li>`;
    const acts=document.getElementById("dActions");
    const allowed=allowedFor(j.status);
    acts.innerHTML=allowed.map(s=>`<button data-to="${s}" class="${s==="offer"?"primary":(s==="rejected"||s==="dropped")?"danger":""}">→ ${CN[s]}</button>`).join("")
      ||`<span class="muted">已处于终态，不能再流转</span>`;
    acts.querySelectorAll("button").forEach(b=>b.onclick=()=>moveTo(id,b.dataset.to));
    document.getElementById("dGenResume").onclick=()=>genFromJob(id);
    loadInterviews(id);
    document.getElementById("mask").classList.add("open");
    document.getElementById("drawer").classList.add("open");
    document.getElementById("drawer").setAttribute("aria-hidden","false");
  }catch(e){toast(e.message);}
}

function allowedFor(cur){
  if(["rejected","dropped","offer"].includes(cur))return [];
  const out=[];
  for(const s of ORDER)if(ORDER.indexOf(s)>ORDER.indexOf(cur))out.push(s);
  out.push("rejected","dropped");
  return out;
}

async function moveTo(id,to){
  const note=document.getElementById("dNote").value.trim();
  try{
    await api(`/api/jobs/${id}/status`,{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({status:to,note:note||"看板操作"})});
    toast(`#${id} 已流转到「${CN[to]}」`);
    document.getElementById("dNote").value="";
    await load();
    openDrawer(id);
  }catch(e){toast(e.message);}
}

function closeDrawer(){
  drawerJobId=null;
  document.getElementById("mask").classList.remove("open");
  document.getElementById("drawer").classList.remove("open");
  document.getElementById("drawer").setAttribute("aria-hidden","true");
}

document.getElementById("dClose").onclick=closeDrawer;
document.getElementById("mask").onclick=()=>{closeDrawer();closeAdd();};
document.addEventListener("keydown",e=>{if(e.key==="Escape"){closeDrawer();closeAdd();}});
document.getElementById("refresh").onclick=()=>{load();toast("已刷新");};
document.getElementById("addJobBtn").onclick=openAdd;
document.getElementById("search").addEventListener("input",e=>{filterText=e.target.value;renderList();});
document.getElementById("statusFilter").addEventListener("change",e=>{
  filterStatus=e.target.value;renderList();loadCardsOnly();
});

// ---------- 视图切换 ----------
function switchView(v){
  const views={board:"view-board",insight:"view-insight",resume:"view-resume",employers:"view-employers"};
  Object.keys(views).forEach(k=>{
    document.getElementById(views[k]).style.display=(k===v)?"":"none";
  });
  ["tabBoard","tabInsight","tabResume","tabEmployers"].forEach(id=>{
    document.getElementById(id).classList.remove("on");
  });
  const tid="tab"+v.charAt(0).toUpperCase()+v.slice(1);
  const btn=document.getElementById(tid);
  if(btn)btn.classList.add("on");
  if(v==="resume"){loadMaster();loadVariants();}
  if(v==="employers"){loadEmployers();}
  if(v==="insight"){loadGap();loadQuestions();}
}

// ---------- 新增岗位 ----------
function openAdd(){
  document.getElementById("addModal").classList.add("open");
  document.getElementById("mask").classList.add("open");
}
function closeAdd(){
  document.getElementById("addModal").classList.remove("open");
  document.getElementById("mask").classList.remove("open");
}
async function submitJob(){
  const body={
    company:document.getElementById("ajCompany").value.trim(),
    title:document.getElementById("ajTitle").value.trim(),
    location:document.getElementById("ajLocation").value.trim(),
    url:document.getElementById("ajUrl").value.trim(),
    tags:document.getElementById("ajTags").value.trim(),
    jd:document.getElementById("ajJd").value
  };
  if(!body.company||!body.title){toast("公司名与岗位名必填");return;}
  try{
    const r=await api("/api/jobs",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    toast(`已录入 #${r.id} · 匹配分 ${r.score}`);
    ["ajCompany","ajTitle","ajLocation","ajUrl","ajTags","ajJd"].forEach(k=>document.getElementById(k).value="");
    closeAdd();
    await load();
  }catch(e){toast(e.message);}
}

// ---------- 简历工作台 ----------
async function loadPresets(){
  try{
    const r=await api("/api/presets");
    PRESETS=r.presets||[];
    const sel=document.getElementById("vEmphasis");
    sel.innerHTML='<option value="auto">自动（按 JD 判断）</option>'+
      PRESETS.map(p=>`<option value="${p.key}">${esc(p.label)}</option>`).join("");
  }catch(e){}
}
async function loadMaster(){
  try{
    const r=await api("/api/resume/master");
    document.getElementById("masterText").value=r.content||"";
    document.getElementById("masterPath").textContent=r.file||"";
  }catch(e){toast(e.message);}
}
async function saveMaster(){
  const content=document.getElementById("masterText").value;
  if(!content.trim()){toast("内容为空，未保存");return;}
  try{
    const r=await api("/api/resume/master",{method:"PUT",headers:{"Content-Type":"application/json"},body:JSON.stringify({content})});
    document.getElementById("masterHint").textContent="已保存 · "+new Date().toLocaleTimeString();
    toast("主源已保存（"+r.chars+" 字符）");
  }catch(e){toast(e.message);}
}
async function genVariant(){
  const body={
    job_id:document.getElementById("vJob").value||null,
    emphasis:document.getElementById("vEmphasis").value,
    intent:document.getElementById("vIntent").value.trim(),
    focus:document.getElementById("vFocus").value.trim()
  };
  try{
    const r=await api("/api/resume/variants",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    currentVariant=r.file;
    document.getElementById("vResult").style.display="";
    document.getElementById("vFile").textContent=r.file+"  ·  "+r.label+(r.job_id?"  ·  #"+r.job_id:"");
    document.getElementById("vPreview").textContent=r.content;
    toast("已生成："+r.label);
    loadVariants();
  }catch(e){toast(e.message);}
}
async function exportDocx(name){
  const n=name||(currentVariant||"").split("/").pop();
  if(!n){toast("先生成或选择一份变体");return;}
  try{
    const r=await api("/api/resume/variants/"+encodeURIComponent(n)+"/docx",
      {method:"POST",headers:{"Content-Type":"application/json"},body:"{}"});
    toast("Word 已导出："+r.docx);
    loadVariants();
  }catch(e){toast(e.message);}
}
function copyVariant(){
  if(!currentVariant){toast("先生成一份变体");return;}
  const text=currentVariant;
  if(navigator.clipboard&&navigator.clipboard.writeText){
    navigator.clipboard.writeText(text).then(()=>toast("路径已复制"),()=>toast(text));
  }else{toast(text);}
}
async function previewVariant(name){
  try{
    const r=await api("/api/resume/variants/"+encodeURIComponent(name));
    currentVariant="output/resumes/variants/"+r.name;
    document.getElementById("vResult").style.display="";
    document.getElementById("vFile").textContent=currentVariant;
    document.getElementById("vPreview").textContent=r.content;
  }catch(e){toast(e.message);}
}
async function loadVariants(){
  try{
    const items=await api("/api/resume/variants");
    document.getElementById("vCount").textContent=items.length+" 份";
    document.getElementById("vList").innerHTML=items.length?items.map(it=>`
      <div class="vitem">
        <span class="nm" onclick="previewVariant(decodeURIComponent('${encodeURIComponent(it.name)}'))">${esc(it.name)}</span>
        <span class="muted">${esc(it.mtime)}</span>
        <span class="ops"><button class="small" onclick="exportDocx(decodeURIComponent('${encodeURIComponent(it.name)}'))">Word</button></span>
      </div>`).join(""):'<div class="muted">暂无变体</div>';
  }catch(e){}
}
function genFromJob(id){
  switchView("resume");
  const sel=document.getElementById("vJob");
  sel.value=String(id);
  genVariant();
}

// ---------- 企业库 ----------
async function loadEmployers(){
  try{
    const r=await api("/api/employers");
    EMP=r.items||[];
    renderEmployers();
  }catch(e){toast(e.message);}
}
function renderEmployers(){
  const q=empQ.trim().toLowerCase();
  let rows=EMP.filter(e=>{
    if(empCat&&e.category!==empCat)return false;
    if(!q)return true;
    return [e.name,e.short,e.group,(e.fit||[]).join(" "),e.notes||""].join(" ").toLowerCase().includes(q);
  });
  rows=rows.slice().sort((a,b)=>(a.priority||9)-(b.priority||9));
  document.getElementById("eCount").textContent=rows.length+" / "+EMP.length;
  const grid=document.getElementById("eGrid");
  if(!rows.length){grid.innerHTML='<div class="empty">没有匹配的企业</div>';return;}
  grid.innerHTML=rows.map(e=>{
    const catLabel={grid:"电网系",generation:"发电集团",equipment:"装备制造",epc:"电建/设计院",defense:"军工航天/电子",local:"省属国企"}[e.category]||e.category;
    const links=[];
    if(e.recruit) links.push(`<a class="primary" href="${esc(e.recruit)}" target="_blank" rel="noreferrer">招聘入口 ↗</a>`);
    if(e.official&&e.official!==e.recruit) links.push(`<a href="${esc(e.official)}" target="_blank" rel="noreferrer">官网 ↗</a>`);
    links.push(`<button onclick="seedJob(decodeURIComponent('${encodeURIComponent(e.name)}'), decodeURIComponent('${encodeURIComponent((e.fit||[]).join(','))}'))">加入岗位库</button>`);
    return `<div class="emp-card">
      <h3>${esc(e.name)}</h3>
      <div class="emp-meta">
        <span class="badge p${e.priority||3}">P${e.priority||3}</span>
        <span>${esc(catLabel)}</span><span>·</span><span>${esc(e.region||"-")}</span>
        ${e.undergrad?`<span>·</span><span>${esc(e.undergrad)}</span>`:""}
      </div>
      <div class="emp-fit">${(e.fit||[]).map(f=>`<span>${esc(f)}</span>`).join("")}</div>
      ${e.channel?`<div class="emp-note">渠道：${esc(e.channel)}</div>`:""}
      ${e.notes?`<div class="emp-note">${esc(e.notes)}</div>`:""}
      <div class="emp-ops">${links.join("")}</div>
    </div>`;
  }).join("");
}
function seedJob(name, fit){
  openAdd();
  document.getElementById("ajCompany").value=name;
  document.getElementById("ajTags").value=(fit||"").split(",").filter(Boolean).join(",");
  document.getElementById("ajTitle").focus();
}


// ---------- 跟进提醒 ----------
async function loadFollowup(){
  try{
    const r=await api("/api/followup");
    const bar=document.getElementById("todoBar");
    bar.style.display="";
    if(!r.overdue_n&&!r.due_soon_n){
      bar.className="todobar zero";
      bar.innerHTML="<span>节奏正常：没有压在手里没推进的岗位。</span>";
    }else{
      bar.className="todobar";
      const soon=r.due_soon_n?`，另有 <b>${r.due_soon_n}</b> 个今天到期`:"";
      bar.innerHTML=`<span>有 <b>${r.overdue_n}</b> 个岗位超期没推进${soon}</span>
        <button class="small" onclick="switchView('insight')">去看看 →</button>`;
    }
  }catch(e){}
}

// ---------- 洞察：技能差距 + 周报 ----------
const GAP_COLOR={write:"#3FA56A",learn:"#C4453F",weak:"#D98A1F",have:"#9AA3AE"};
const GAP_TAG={write:"改简历",learn:"要补",weak:"补证据",have:"已占住"};
async function loadGap(){
  try{
    const r=await api("/api/gap");
    const s=r.summary;
    document.getElementById("gSub").textContent=
      `${r.job_count} 个 JD · 改简历 ${s.write} / 要补 ${s.learn} / 补证据 ${s.weak} / 已占住 ${s.have}`;
    const el=document.getElementById("gapList");
    if(!r.items.length){
      el.innerHTML='<div class="empty">岗位库还没有 JD。先录几个目标岗位，「差距」才有参照物。</div>';
      return;
    }
    el.innerHTML=r.items.map(i=>`
      <div class="gaprow">
        <div class="top">
          <span class="badge-w bw-${i.status}">${GAP_TAG[i.status]}</span>
          <span class="nm2">${esc(i.name)}</span>
          <span class="bar"><i style="width:${Math.max(3,i.priority)}%;background:${GAP_COLOR[i.status]}"></i></span>
          <span class="muted">${i.freq}个 · ${i.weight}/10</span>
        </div>
        <div class="why">${esc(i.why)}${i.status==="weak"&&i.my_skill?`　<b>技能清单写了「${esc(i.my_skill)}」，简历里找不到证据</b>`:""}</div>
      </div>`).join("");
  }catch(e){toast(e.message);}
}
async function genWeekly(){
  const d=document.getElementById("wDays").value;
  try{
    const r=await api("/api/weekly?days="+d);
    document.getElementById("wOut").textContent=r.markdown;
    toast("周报已生成");
  }catch(e){toast(e.message);}
}
function copyWeekly(){
  const text=document.getElementById("wOut").textContent;
  if(!text||text.indexOf("点「生成周报」")===0){toast("先生成周报");return;}
  if(navigator.clipboard&&navigator.clipboard.writeText){
    navigator.clipboard.writeText(text).then(()=>toast("周报已复制"),()=>toast("复制失败，手动选中"));
  }else{toast("浏览器不支持剪贴板");}
}
async function loadQuestions(){
  try{
    const r=await api("/api/interviews");
    const st=r.stats||{};
    document.getElementById("qSub").textContent=
      `${st.total||0} 场 · 待结果 ${st.pending||0} · 平均自评 ${st.avg_rating||"-"}/5`;
    const el=document.getElementById("qList");
    const qs=st.top_questions||[];
    if(!qs.length){
      el.innerHTML='<div class="muted">还没有重复出现的题。多记几场，题库才会显形——重复问的就是这家单位真正在意的。</div>';
      return;
    }
    el.innerHTML=qs.map(q=>`<div class="gaprow">
      <div class="top">
        <span class="badge-w bw-learn">×${q.n}</span>
        <span style="font-size:13px;line-height:1.6">${esc(q.q)}</span>
      </div></div>`).join("");
  }catch(e){}
}

// ---------- 面试复盘 ----------
async function loadInterviews(jobId){
  const el=document.getElementById("dInterviews");
  try{
    const r=await api("/api/interviews?job_id="+jobId);
    if(!r.items||!r.items.length){el.innerHTML='<div class="muted">这场还没记过面试。面完趁热记，隔天细节就忘光了。</div>';return;}
    el.innerHTML=r.items.map(it=>`
      <div class="ivitem">
        <div class="hd">
          <b>${esc(it.round||"面试")}</b>
          <span>${esc(it.at||(it.created_at||"").slice(0,10))}</span>
          ${it.mode?`<span>${esc(it.mode)}</span>`:""}
          <span class="muted">自评 ${it.rating||"-"}/5 · ${esc(it.result_cn)}</span>
        </div>
        ${it.question_list.length?`<ul class="qs">${it.question_list.map(q=>`<li>${esc(q)}</li>`).join("")}</ul>`:""}
        ${it.answers?`<div class="ans">${esc(it.answers)}</div>`:""}
      </div>`).join("");
  }catch(e){el.innerHTML='<div class="muted">加载失败</div>';}
}
async function addInterview(){
  if(!drawerJobId){toast("先打开一个岗位");return;}
  const body={
    job_id:drawerJobId,
    round:document.getElementById("iRound").value.trim(),
    at:document.getElementById("iAt").value,
    mode:document.getElementById("iMode").value.trim(),
    questions:document.getElementById("iQuestions").value,
    answers:document.getElementById("iAnswers").value,
    rating:+document.getElementById("iRating").value||0,
    result:document.getElementById("iResult").value
  };
  if(!body.questions.trim()&&!body.answers.trim()){toast("至少记一道题或一段复盘");return;}
  try{
    await api("/api/interviews",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    toast("面试已记录");
    ["iRound","iAt","iMode","iQuestions","iAnswers"].forEach(k=>document.getElementById(k).value="");
    document.getElementById("iRating").value=3;
    loadInterviews(drawerJobId);
  }catch(e){toast(e.message);}
}


// ---------- 初始化 ----------
(function(){
  const sel=document.getElementById("statusFilter");
  for(const s of Object.keys(CN)){
    const o=document.createElement("option");
    o.value=s;o.textContent=CN[s];
    sel.appendChild(o);
  }
  // 企业库分类按钮
  document.querySelectorAll(".chipbtn").forEach(b=>{
    b.onclick=()=>{
      empCat=b.dataset.cat||"";
      document.querySelectorAll(".chipbtn").forEach(x=>x.classList.toggle("on",x===b));
      renderEmployers();
    };
  });
  const es=document.getElementById("eSearch");
  if(es)es.addEventListener("input",ev=>{empQ=ev.target.value;renderEmployers();});
})();

// URL 深链：#insight / #resume / #employers / #job-3，方便收藏某个视图
function applyHash(){
  const h=decodeURIComponent(location.hash.replace(/^#\/?/,""));
  if(!h)return;
  const m=/^job-(\d+)$/.exec(h);
  if(m){
    if(ALL.some(j=>j.id===+m[1]))openDrawer(+m[1]);
    return;
  }
  if(["board","insight","resume","employers"].includes(h))switchView(h);
}

loadPresets();
loadMaster();
loadVariants();
load();
</script>
</body>
</html>"""


def build_stats_payload(conn):
    counts = {r["status"]: r["c"] for r in conn.execute("SELECT status, COUNT(*) c FROM jobs GROUP BY status")}
    total = sum(counts.values())
    cards = [{"label": "岗位总数", "n": total}]
    for s in STAGES:
        cards.append({"label": STATUS_CN[s], "n": counts.get(s, 0)})
    for s in ("rejected", "dropped"):
        cards.append({"label": STATUS_CN[s], "n": counts.get(s, 0)})
    collected = total
    applied = sum(counts.get(s, 0) for s in ["applied", "written_test", "interviewing", "offer", "rejected"])
    interviewing = counts.get("interviewing", 0) + counts.get("offer", 0)
    offer = counts.get("offer", 0)

    def rate(a, b):
        return round(100.0 * a / b, 1) if b else None

    funnel = [
        {"label": "收集 → 投递", "to_n": applied, "from_n": collected, "rate": rate(applied, collected)},
        {"label": "投递 → 面试", "to_n": interviewing, "from_n": applied, "rate": rate(interviewing, applied)},
        {"label": "面试 → Offer", "to_n": offer, "from_n": interviewing, "rate": rate(offer, interviewing)},
    ]
    recent = [
        fmt_row(dict(r))
        for r in conn.execute(
            "SELECT id,company,title,status,updated_at FROM jobs ORDER BY updated_at DESC LIMIT 8"
        )
    ]
    return {"cards": cards, "funnel": funnel, "recent": recent, "status_dist": counts}


class Handler(BaseHTTPRequestHandler):
    db_path = None

    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path, ctype):
        """返回磁盘上的静态文件（简历制作页等）。"""
        p = Path(path)
        if not p.is_file():
            self._json({"error": f"文件不存在: {p.name}"}, 404)
            return
        body = p.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        conn = get_db(self.db_path)
        try:
            m = re.match(r"^/api/jobs/(\d+)$", self.path)
            if m:
                job = fmt_row(fetch_job(conn, int(m.group(1))))
                detail = json.loads(job["score_detail"] or "{}")
                events = [
                    dict(e)
                    for e in conn.execute(
                        "SELECT from_status,to_status,note,created_at FROM events"
                        " WHERE job_id=? ORDER BY created_at, id",
                        (int(m.group(1)),),
                    )
                ]
                out = dict(job)
                out["score_detail"] = detail
                out["events"] = events
                self._json(out)
            elif self.path.startswith("/api/jobs"):
                rows = conn.execute("SELECT * FROM jobs ORDER BY score DESC, updated_at DESC").fetchall()
                self._json([fmt_row(r) for r in rows])
            elif self.path.startswith("/api/stats"):
                self._json(build_stats_payload(conn))
            elif self.path.startswith("/api/followup"):
                self._json(build_followup(conn, load_settings(SETTINGS_PATH)))
            elif self.path.startswith("/api/gap"):
                self._json(_gap_bundle(conn, top_n=12))
            elif self.path.startswith("/api/weekly"):
                q = parse_qs(urlparse(self.path).query)
                try:
                    days = int((q.get("days") or ["7"])[0])
                except ValueError:
                    days = 7
                days = max(1, min(days, 365))
                self._json({
                    "days": days,
                    "markdown": build_weekly(
                        conn, load_settings(SETTINGS_PATH), days=days, gap=_gap_bundle(conn, top_n=5)
                    ),
                })
            elif self.path.startswith("/api/interviews"):
                q = parse_qs(urlparse(self.path).query)
                raw = (q.get("job_id") or [""])[0]
                jid = int(raw) if raw.isdigit() else None
                self._json({"items": list_interviews(conn, jid), "stats": interview_stats(conn)})
            elif self.path == "/api/presets":
                self._json({"presets": list_presets()})
            elif self.path.startswith("/api/employers"):
                q = parse_qs(urlparse(self.path).query)
                data = load_employers()
                items = filter_employers(
                    data,
                    (q.get("category") or [""])[0],
                    (q.get("region") or [""])[0],
                    (q.get("q") or [""])[0],
                )
                self._json({
                    "updated": data.get("updated"),
                    "categories": data.get("categories", {}),
                    "items": items,
                })
            elif self.path == "/api/resume/data":
                if not RESUME_DATA.exists():
                    self._json({"error": "尚未创建结构化简历：先运行 python scripts/migrate_resume.py"}, 404)
                else:
                    self._json(resume_schema.load(RESUME_DATA))
            elif self.path == "/api/resume/templates":
                self._json({"templates": resume_schema.TEMPLATES})
            elif self.path.startswith("/resume-editor"):
                self._send_file(_web_dir() / "resume-editor.html", "text/html; charset=utf-8")
            elif self.path == "/api/resume/master":
                content = RESUME_MASTER.read_text(encoding="utf-8") if RESUME_MASTER.exists() else ""
                self._json({"file": str(RESUME_MASTER.relative_to(ROOT)), "content": content})
            elif self.path == "/api/resume/variants":
                items = []
                if VARIANTS_DIR.exists():
                    for p in sorted(VARIANTS_DIR.glob("*.md"), key=lambda x: x.stat().st_mtime, reverse=True):
                        st = p.stat()
                        items.append({
                            "name": p.name,
                            "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
                            "size": st.st_size,
                            "docx": p.with_suffix(".docx").exists(),
                        })
                self._json(items)
            elif re.match(r"^/api/resume/variants/[^/]+$", self.path):
                name = unquote(self.path.rsplit("/", 1)[-1])
                p = (VARIANTS_DIR / name).resolve()
                if VARIANTS_DIR.resolve() not in p.parents or not p.exists() or p.suffix != ".md":
                    self._json({"error": "文件不存在"}, 404)
                else:
                    self._json({"name": p.name, "content": p.read_text(encoding="utf-8")})
            elif self.path == "/" or self.path.startswith("/index"):
                body = DASHBOARD_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self._json({"error": "not found"}, 404)
        except SystemExit as e:
            self._json({"error": str(e)}, 404)
        finally:
            conn.close()

    def _payload(self):
        length = int(self.headers.get("Content-Length", 0))
        return json.loads(self.rfile.read(length) or b"{}")

    def do_POST(self):
        try:
            if self.path == "/api/jobs":
                self._post_create_job()
                return
            m = re.match(r"^/api/jobs/(\d+)/status$", self.path)
            if m:
                self._post_status(int(m.group(1)))
                return
            if self.path == "/api/resume/variants":
                self._post_variant()
                return
            if self.path == "/api/interviews":
                self._post_interview()
                return
            if self.path == "/api/resume/docx":
                self._post_resume_docx()
                return
            if self.path == "/api/resume/markdown":
                data = resume_schema.load(RESUME_DATA)
                self._json({"ok": True, "markdown": resume_schema.to_markdown(data)})
                return
            m = re.match(r"^/api/resume/variants/([^/]+)/docx$", self.path)
            if m:
                p = (VARIANTS_DIR / unquote(m.group(1))).resolve()
                if VARIANTS_DIR.resolve() not in p.parents:
                    raise ValueError("非法路径")
                self._json({"ok": True, **export_variant_docx(p)})
                return
            self._json({"error": "not found"}, 404)
        except ValueError as e:
            self._json({"error": str(e)}, 400)
        except SystemExit as e:
            self._json({"error": str(e)}, 404)
        except Exception as e:  # noqa: BLE001
            self._json({"error": str(e)}, 500)

    def do_PUT(self):
        try:
            if self.path == "/api/resume/master":
                payload = self._payload()
                self._json({"ok": True, **save_master_resume(payload.get("content", ""))})
                return
            if self.path == "/api/resume/data":
                payload = self._payload()
                info = resume_schema.save(RESUME_DATA, payload, BACKUP_DIR / "resume")
                self._json({"ok": True, **info})
                return
            self._json({"error": "not found"}, 404)
        except ValueError as e:
            self._json({"error": str(e)}, 400)
        except Exception as e:  # noqa: BLE001
            self._json({"error": str(e)}, 500)

    def _post_create_job(self):
        p = self._payload()
        company = (p.get("company") or "").strip()
        title = (p.get("title") or "").strip()
        if not company or not title:
            self._json({"error": "公司名与岗位名必填"}, 400)
            return
        profile = load_profile()
        conn = get_db(self.db_path)
        try:
            job_id, score, detail = create_job(
                conn, profile, company, title,
                p.get("location", ""), p.get("url", ""), p.get("tags", ""), p.get("jd", ""),
                "看板录入",
            )
        finally:
            conn.close()
        self._json({
            "ok": True, "id": job_id, "score": score,
            "matched": [m["name"] for m in detail["matched"][:8]],
            "missing": [m["name"] for m in detail["missing"][:8]],
        })

    def _post_variant(self):
        p = self._payload()
        job_id = p.get("job_id") or None
        conn = get_db(self.db_path)
        try:
            info = generate_variant(
                conn, int(job_id) if job_id else None,
                p.get("emphasis") or "auto",
                p.get("intent", ""), p.get("focus", ""),
            )
        finally:
            conn.close()
        self._json({"ok": True, **info})

    def _post_interview(self):
        p = self._payload()
        job_id = p.get("job_id") or None
        questions = p.get("questions", "") or ""
        answers = p.get("answers", "") or ""
        if not questions.strip() and not answers.strip():
            self._json({"error": "至少记一道题或一段复盘"}, 400)
            return
        try:
            rating = int(p.get("rating") or 0)
        except (TypeError, ValueError):
            rating = 0
        result = p.get("result") or "pending"
        if result not in ("pending", "pass", "fail"):
            result = "pending"

        company = (p.get("company") or "").strip()
        title = (p.get("title") or "").strip()
        conn = get_db(self.db_path)
        try:
            if job_id:
                job = dict(fetch_job(conn, int(job_id)))
                company = company or job["company"]
                title = title or job["title"]
            iid = add_interview(
                conn, int(job_id) if job_id else None, company, title,
                (p.get("round") or "").strip(), (p.get("at") or "").strip(),
                (p.get("mode") or "").strip(), questions, answers, rating, result,
            )
        finally:
            conn.close()
        self._json({"ok": True, "id": iid})

    def _post_resume_docx(self):
        """结构化简历 → Word。

        优先在进程内生成（桌面应用已把 python-docx 打进包）；
        源码环境没装 python-docx 时，回退到托管 venv 的子进程。
        之所以不再默认走子进程：windowed 打包下子进程会在导出完成后把主进程带崩。
        """
        if not RESUME_DATA.exists():
            self._json({"error": "简历数据不存在，先打开「简历制作」页"}, 400)
            return
        out_dir = OUTPUT_DIR / "resumes"
        out_dir.mkdir(parents=True, exist_ok=True)
        dst = out_dir / f"resume-{datetime.now():%Y%m%d-%H%M%S}.docx"

        try:
            import resume_docx

            resume_docx.build(resume_schema.load(RESUME_DATA), dst)
        except ImportError:
            err = self._docx_via_subprocess(dst)
            if err:
                self._json({"error": err}, 500)
                return
        except Exception as e:  # noqa: BLE001
            self._json({"error": f"生成失败：{type(e).__name__}: {e}"}, 500)
            return

        if not dst.exists():
            self._json({"error": "生成结束但文件不存在"}, 500)
            return
        self._json({"ok": True, "docx": str(dst.relative_to(ROOT)), "path": str(dst)})

    def _docx_via_subprocess(self, dst):
        """回退路径：调用托管 venv 的解释器执行导出脚本。返回错误信息，成功返回 None。"""
        script = _script("resume_docx.py")
        if not script.exists():
            return f"找不到导出脚本：{script.name}"
        py = _docx_python()
        if not py:
            return ("未找到带 python-docx 的环境：pip install python-docx，"
                    "或用 JOBSYSTEM_DOCX_PYTHON 指定解释器路径")
        try:
            proc = subprocess.run(
                [str(py), str(script), str(RESUME_DATA), str(dst)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                # windowed 打包后 sys.stdin 是 None，子进程继承会拿到无效句柄
                stdin=subprocess.DEVNULL,
            )
        except OSError as e:
            return f"调用导出脚本失败：{e}"
        if proc.returncode != 0 or not dst.exists():
            msg = (proc.stderr or proc.stdout or "导出失败").strip()
            lines = [ln for ln in msg.splitlines() if ln.strip()]
            return lines[-1][:300] if lines else "导出失败"
        return None

    def _post_status(self, job_id):
        payload = self._payload()
        nxt = payload.get("status")
        note = payload.get("note", "")
        conn = get_db(self.db_path)
        try:
            job = fetch_job(conn, job_id)
            cur_status = job["status"]
            if nxt not in STATUS_CN or not can_move(cur_status, nxt):
                self._json({"error": f"不允许: {cur_status} -> {nxt}"}, 400)
                return
            ts = now()
            conn.execute("UPDATE jobs SET status=?, updated_at=? WHERE id=?", (nxt, ts, job_id))
            conn.execute(
                "INSERT INTO events (job_id,from_status,to_status,note,created_at) VALUES (?,?,?,?,?)",
                (job_id, cur_status, nxt, note, ts),
            )
            conn.commit()
            self._json({"ok": True, "id": job_id, "status": nxt})
        except SystemExit as e:
            self._json({"error": str(e)}, 404)
        finally:
            conn.close()


def _progid_to_exe(progid):
    """把注册表 ProgId（如 ChromeHTML）解析成浏览器可执行文件路径。"""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, f"{progid}\\shell\\open\\command") as k:
            cmd, _ = winreg.QueryValueEx(k, "")
    except Exception:
        return None
    m = re.match(r'^\s*"([^"]+\.exe)"', cmd) or re.match(r"^\s*([^\s]+\.exe)", cmd)
    return m.group(1) if m else None


def _default_browser_exe():
    """按 Windows 的 UserChoice 顺序找出默认浏览器 exe。"""
    if os.name != "nt":
        return None
    try:
        import winreg

        base = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations"
        for scheme in ("http", "https"):
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, f"{base}\\{scheme}\\UserChoice") as k:
                    progid, _ = winreg.QueryValueEx(k, "ProgId")
            except Exception:
                continue
            exe = _progid_to_exe(progid)
            if exe and Path(exe).exists():
                return exe
    except Exception:
        pass
    return None


def _open_browser(url):
    """打开默认浏览器，多级回退。返回 True 表示至少有一条链路成功。

    之所以不用裸的 webbrowser.open：它在 Windows 上失败时只返回 False、
    不抛异常，从外部完全看不出来，用户只会看到“浏览器没反应”。
    """
    # 1) Windows shell 原生调用：等价于双击一个链接，最贴近用户预期
    if os.name == "nt":
        try:
            os.startfile(url)  # type: ignore[attr-defined]
            return True
        except Exception:
            pass
        try:
            import ctypes

            rc = ctypes.windll.shell32.ShellExecuteW(None, "open", url, None, None, 1)
            if int(rc) > 32:  # ShellExecute 约定：>32 才是成功
                return True
        except Exception:
            pass

    # 2) 标准库回退（跨平台）
    try:
        if webbrowser.open(url):
            return True
    except Exception:
        pass

    # 3) 兜底：直接拉起注册表登记的默认浏览器可执行文件
    exe = _default_browser_exe()
    if exe:
        try:
            subprocess.Popen([exe, url], close_fds=True)
            return True
        except Exception:
            pass
    return False


def _is_our_dashboard(host, port, timeout=1.5):
    """端口被占用时，判断占用者是不是本系统看板（而不是别的程序）。"""
    try:
        import urllib.request

        # 显式禁用代理：回环地址若被系统代理接管会误判
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(f"http://{host}:{port}/api/stats")
        with opener.open(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        return isinstance(data, dict) and "cards" in data
    except Exception:
        return False


def cmd_serve(args):
    Handler.db_path = args.db
    get_db(args.db).close()
    host, port = args.host, args.port
    url = f"http://{host}:{port}"
    want_open = getattr(args, "open", False)

    # 端口已被占用：先分清“本系统的看板”还是“别的程序”，避免打开错误页面
    def _port_busy():
        try:
            with socket.create_connection((host, port), timeout=0.3):
                return True
        except OSError:
            return False

    if _port_busy():
        if _is_our_dashboard(host, port):
            print(f"[OK] 看板已在运行: {url}")
            if want_open and not _open_browser(url):
                print("[!] 自动打开浏览器失败，请手动复制上面的地址")
        else:
            print(f"[ERR] 端口 {port} 已被其他程序占用，看板无法启动。")
            print(f"      换个端口再试：python scripts\\jobhunter.py serve --port {port + 1} --open")
        return

    try:
        server = ThreadingHTTPServer((host, port), Handler)
    except OSError as e:
        print(f"[ERR] 端口 {port} 无法监听：{e}")
        print(f"      换个端口再试：python scripts\\jobhunter.py serve --port {port + 1} --open")
        return

    # 构造函数里已完成 bind+listen，此刻打开浏览器不会再撞“连接被拒”
    print(f"[OK] 求职看板已启动: {url}   (Ctrl+C 退出)")
    if want_open:
        if _open_browser(url):
            print(f"[OK] 已请求浏览器打开 {url}")
        else:
            print("[!] 无法自动打开浏览器，请手动复制地址到浏览器")
    print(f"[TIP] 地址：{url}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[OK] 看板已停止")
    finally:
        try:
            server.server_close()
        except Exception:
            pass


# ---------------- argparse ----------------

def main():
    ap = argparse.ArgumentParser(description="个性化求职本地系统 CLI")
    ap.add_argument("--db", default=str(DEFAULT_DB), help="数据库路径（默认 data/jobhunter.db）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="初始化数据库").set_defaults(func=cmd_init)

    p = sub.add_parser("add-job", help="录入岗位（JD 从 --jd-file 或 stdin）")
    p.add_argument("--company", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--location", default="")
    p.add_argument("--url", default="")
    p.add_argument("--tags", default="")
    p.add_argument("--jd-file", default="")
    p.set_defaults(func=cmd_add_job)

    p = sub.add_parser("list", help="岗位列表")
    p.add_argument("--status", default="")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("show", help="岗位详情 + 时间线")
    p.add_argument("job_id", type=int)
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("match", help="重算匹配分")
    p.add_argument("job_id", type=int)
    p.set_defaults(func=cmd_match)

    p = sub.add_parser("pipeline", help="投递状态流转")
    p.add_argument("job_id", type=int)
    p.add_argument("--to", required=True, choices=list(STATUS_CN))
    p.add_argument("--note", default="")
    p.set_defaults(func=cmd_pipeline)

    sub.add_parser("stats", help="漏斗统计").set_defaults(func=cmd_stats)

    p = sub.add_parser("tailor", help="生成 JD 定制建议书")
    p.add_argument("job_id", type=int)
    p.set_defaults(func=cmd_tailor)

    p = sub.add_parser("gen-resume", help="生成带侧重点的定制简历")
    p.add_argument("job_id", type=int, nargs="?", default=None, help="关联岗位编号（可省略）")
    p.add_argument("--emphasis", default="auto",
                   choices=["auto"] + list(PRESETS), help="侧重点，auto 按 JD 自动判断")
    p.add_argument("--intent", default="", help="覆盖求职意向一行")
    p.add_argument("--focus", default="", help="额外排序关键词，逗号分隔")
    p.add_argument("--docx", action="store_true", help="同时导出 Word")
    p.set_defaults(func=cmd_gen_resume)

    sub.add_parser("export", help="导出 CSV").set_defaults(func=cmd_export)
    sub.add_parser("backup", help="备份数据库").set_defaults(func=cmd_backup)

    p = sub.add_parser("employers", help="查看预存企业库（含官方招聘入口）")
    p.add_argument("--category", default="", help="grid/generation/epc/defense/local/equipment")
    p.add_argument("--region", default="", help="按区域过滤，如 贵州")
    p.add_argument("--keyword", default="", help="按名称/方向/备注搜索")
    p.set_defaults(func=cmd_employers)

    p = sub.add_parser("followup", help="待跟进提醒（按状态停留天数判超期）")
    p.add_argument("--json", action="store_true", help="输出 JSON，便于脚本消费")
    p.set_defaults(func=cmd_followup)

    p = sub.add_parser("gap", help="技能差距：JD 要什么 vs 我有什么")
    p.add_argument("--top", type=int, default=12, help="最多列多少条")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_gap)

    p = sub.add_parser("weekly", help="生成周报 Markdown")
    p.add_argument("--days", type=int, default=7, help="统计最近多少天")
    p.add_argument("--out", default="", help="输出路径（默认 output/weekly/）")
    p.set_defaults(func=cmd_weekly)

    p = sub.add_parser("interview", help="面试复盘：记录 / 列表 / 高频题")
    isub = p.add_subparsers(dest="act", required=True)
    a = isub.add_parser("add", help="记录一场面试")
    a.add_argument("--job", type=int, default=None, help="关联岗位编号（可省略）")
    a.add_argument("--company", default="")
    a.add_argument("--title", default="")
    a.add_argument("--round", default="", help="一面/二面/技术面/HR面")
    a.add_argument("--at", default="", help="面试日期 YYYY-MM-DD")
    a.add_argument("--mode", default="", help="线上/线下")
    a.add_argument("--questions", default="", help="被问到的题，换行分隔")
    a.add_argument("--questions-file", default="", help="题目从文件读（适合长文本）")
    a.add_argument("--answers", default="", help="自己的答法与改进")
    a.add_argument("--rating", type=int, default=0, help="自评 1-5")
    a.add_argument("--result", default="pending", choices=["pending", "pass", "fail"])
    l = isub.add_parser("list", help="面试记录列表")
    l.add_argument("--job", type=int, default=None, help="只看某个岗位")
    isub.add_parser("stats", help="高频题与通过情况")
    p.set_defaults(func=cmd_interview)

    p = sub.add_parser("serve", help="启动本地 Web 看板")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8650)
    p.add_argument("--open", action="store_true", help="启动后自动打开浏览器")
    p.set_defaults(func=cmd_serve)

    args = ap.parse_args()
    try:
        args.func(args)
    except (BrokenPipeError, OSError) as e:
        # 输出被下游提前关闭时（典型场景：python jobhunter.py list | head -5），
        # Windows 报 Errno 22 而不是 BrokenPipeError。这属于正常结束，不该甩一堆堆栈。
        if isinstance(e, BrokenPipeError) or getattr(e, "errno", None) == 22:
            os._exit(0)   # 绕过解释器退出时的 flush，避免二次异常
        raise


if __name__ == "__main__":
    main()
