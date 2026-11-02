#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""migrate_resume.py — 把简历 Markdown 主源迁成结构化 resume.json

一次性操作。之后 resume.json 成为可编辑主源，Markdown 由它反向导出。
已有的 resume.json 默认不覆盖（避免把编辑器里改过的内容冲掉），要覆盖加 --force。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import resume_schema as rs  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "resumes" / "master" / "resume-master.md"
DST = ROOT / "data" / "resume.json"


def main():
    force = "--force" in sys.argv
    if not SRC.exists():
        sys.exit(f"[错误] 找不到 Markdown 主源：{SRC}")
    if DST.exists() and not force:
        print(f"[..] 已存在 {DST}，跳过迁移（覆盖请加 --force）")
        data = rs.load(DST)
    else:
        data = rs.migrate(SRC, DST)
        print(f"[OK] 已生成 {DST}")

    print(f"     姓名：{data['basics']['name']}")
    print(f"     联系方式：{' | '.join(data['basics']['contacts'])}")
    print(f"     段落 {len(data['sections'])} 个：" +
          "、".join(f"{s['title']}({len(s['items'])}{'*' if not s['visible'] else ''})"
                   for s in data["sections"]))
    print("     （带 * 的是元信息段落，已在简历中隐藏，但内容保留）")


if __name__ == "__main__":
    main()
