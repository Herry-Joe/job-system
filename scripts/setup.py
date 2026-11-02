#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""setup.py — 初始化个人数据

仓库里只有代码与 *.example 模板，个人数据（画像、简历、项目卡、数据库）不进版本控制。
clone 之后跑一次本脚本，就会生成你自己的数据文件。

用法：
    python scripts/setup.py                    # 交互式，一路回车用示例值
    python scripts/setup.py --yes              # 全用示例值，不问
    python scripts/setup.py --from-md 简历.md  # 已有 Markdown 简历，直接迁移
    python scripts/setup.py --force            # 覆盖已存在的个人数据（会先备份）
"""
import argparse
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import resume_schema as rs  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
BACKUP = ROOT / "backups" / "setup"

PROFILE = DATA / "profile.json"
RESUME = DATA / "resume.json"
RESUME_MD = ROOT / "resumes" / "master" / "resume-master.md"


def _ask(prompt, default, enabled=True):
    """交互提问；非交互环境或 --yes 时直接返回默认值。"""
    if not enabled:
        return default
    try:
        val = input(f"{prompt} [{default}]: ").strip()
        return val or default
    except (EOFError, KeyboardInterrupt):
        print()
        return default


def _backup(path: Path):
    if not path.exists():
        return
    BACKUP.mkdir(parents=True, exist_ok=True)
    dst = BACKUP / f"{path.stem}-{datetime.now():%Y%m%d-%H%M%S}{path.suffix}"
    shutil.copy2(path, dst)
    print(f"     旧文件已备份到 {dst.relative_to(ROOT)}")


def _copy_example(src: Path, dst: Path, label: str, force: bool):
    if dst.exists() and not force:
        print(f"[..] {label} 已存在，跳过（要覆盖加 --force）")
        return False
    if not src.exists():
        print(f"[!] 缺少模板 {src.name}，跳过 {label}")
        return False
    if force:
        _backup(dst)
    shutil.copy2(src, dst)
    print(f"[OK] 已生成 {label}  ← {src.name}")
    return True


def _fill_basics(interactive: bool):
    """把姓名/联系方式/意向写进 profile.json 与 resume.json。"""
    prof = json.loads(PROFILE.read_text(encoding="utf-8"))
    res = json.loads(RESUME.read_text(encoding="utf-8"))

    print("\n填写基本信息（直接回车则用示例值，之后也可以在看板里改）：")
    name = _ask("姓名", prof["identity"]["name"], interactive)
    phone = _ask("手机", prof["identity"]["contact"]["phone"], interactive)
    email = _ask("邮箱", prof["identity"]["contact"]["email"], interactive)
    intent = _ask("求职意向", prof["target"]["primary"], interactive)

    prof["identity"]["name"] = name
    prof["identity"]["contact"]["phone"] = phone
    prof["identity"]["contact"]["email"] = email
    prof["target"]["primary"] = intent
    prof.pop("_note", None)

    res["basics"]["name"] = name
    res["basics"]["contacts"] = [c for c in [phone, email] if c] + \
        [c for c in res["basics"]["contacts"] if c.startswith("GitHub")]
    res["basics"]["title"] = intent
    res.pop("_note", None)

    PROFILE.write_text(json.dumps(prof, ensure_ascii=False, indent=2), encoding="utf-8")
    RESUME.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[OK] 已写入姓名「{name}」与联系方式")


def _from_md(md_path: Path, force: bool):
    """把已有的 Markdown 简历直接迁成结构化数据。"""
    if not md_path.exists():
        sys.exit(f"[错误] 找不到文件：{md_path}")
    text = md_path.read_text(encoding="utf-8")
    data = rs.parse_markdown(text)
    if force:
        _backup(RESUME)
    rs.save(RESUME, data)
    print(f"[OK] 已从 {md_path.name} 迁移到 data/resume.json")
    print(f"     识别到段落：" + "、".join(s["title"] for s in data["sections"]))

    if force or not RESUME_MD.exists():
        _backup(RESUME_MD)
        RESUME_MD.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(md_path, RESUME_MD)
        print(f"[OK] 已复制为 {RESUME_MD.relative_to(ROOT)}")


def _init_db():
    db = DATA / "jobhunter.db"
    if db.exists():
        print("[..] 数据库已存在，跳过")
        return
    import sqlite3

    conn = sqlite3.connect(str(db))
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT, company TEXT NOT NULL, title TEXT NOT NULL,
        location TEXT DEFAULT '', url TEXT DEFAULT '', jd TEXT DEFAULT '', tags TEXT DEFAULT '',
        score REAL DEFAULT 0, score_detail TEXT DEFAULT '{}', status TEXT DEFAULT 'collected',
        created_at TEXT, updated_at TEXT);
    CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER NOT NULL, from_status TEXT,
        to_status TEXT, note TEXT DEFAULT '', created_at TEXT);
    CREATE TABLE IF NOT EXISTS interviews (
        id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER, company TEXT DEFAULT '',
        title TEXT DEFAULT '', round TEXT DEFAULT '', at TEXT DEFAULT '', mode TEXT DEFAULT '',
        questions TEXT DEFAULT '', answers TEXT DEFAULT '', rating INTEGER DEFAULT 0,
        result TEXT DEFAULT 'pending', created_at TEXT);
    CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
    CREATE INDEX IF NOT EXISTS idx_events_job ON events(job_id);
    CREATE INDEX IF NOT EXISTS idx_interviews_job ON interviews(job_id);
    """)
    conn.commit()
    conn.close()
    print("[OK] 已初始化 data/jobhunter.db")


def main():
    ap = argparse.ArgumentParser(description="初始化求职系统的个人数据")
    ap.add_argument("--yes", action="store_true", help="不交互，全用示例值")
    ap.add_argument("--force", action="store_true", help="覆盖已存在的个人数据（先备份）")
    ap.add_argument("--from-md", default="", help="从已有 Markdown 简历迁移")
    args = ap.parse_args()
    interactive = not args.yes

    print("=== 求职作战系统 · 初始化 ===\n")

    if args.from_md:
        _copy_example(DATA / "profile.example.json", PROFILE, "data/profile.json", args.force)
        _from_md(Path(args.from_md), args.force)
        _init_db()
    else:
        p_new = _copy_example(DATA / "profile.example.json", PROFILE, "data/profile.json", args.force)
        r_new = _copy_example(DATA / "resume.example.json", RESUME, "data/resume.json", args.force)
        _copy_example(ROOT / "resumes" / "master" / "resume-master.example.md",
                      RESUME_MD, "resumes/master/resume-master.md", args.force)
        if p_new or r_new:
            _fill_basics(interactive)
        _init_db()

    print("\n下一步：")
    print("  python scripts/jobhunter.py serve --open        # 打开看板")
    print("  python scripts/jobhunter.py employers           # 看看示例企业库")
    print("\n数据都在 data/ 下，已被 .gitignore 排除，不会被提交。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
