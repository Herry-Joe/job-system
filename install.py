#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""install.py — 一键安装 / 卸载桌面应用

做的事（按顺序）：
1. 调 build.py 构建 dist/JobSystem.exe（--skip-build 可跳过）；
2. 在桌面和开始菜单创建快捷方式，指向该 exe，并带上自制图标；
3. --uninstall 时只删快捷方式，不动 data/ 里的求职数据。

为什么不做「复制到 Program Files」：
本应用的数据（data/、resumes/）是可写资产，且与源码目录同源。
就地运行能保证「源码改一行 → exe 立刻用上新数据」，也避免出现两份数据各改各的。
分发给他人的正确做法见 README「分发」一节：整个 job-system 目录一起复制。
"""
import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
EXE = ROOT / "dist" / "JobSystem.exe"
ICO = ROOT / "assets" / "app.ico"
SHORTCUT_NAME = "求职作战看板"


def _shortcut_paths():
    sys.path.insert(0, str(ROOT / "scripts"))
    from make_shortcut import FOLDERID_DESKTOP, FOLDERID_PROGRAMS, known_folder
    import os

    desktop = known_folder(FOLDERID_DESKTOP) or (Path(os.environ["USERPROFILE"]) / "Desktop")
    programs = known_folder(FOLDERID_PROGRAMS) or (
        Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    )
    return [desktop / f"{SHORTCUT_NAME}.lnk", programs / f"{SHORTCUT_NAME}.lnk"]


def uninstall():
    removed = 0
    for p in _shortcut_paths():
        if p.exists():
            p.unlink()
            print(f"[OK] 已删除快捷方式：{p}")
            removed += 1
    if not removed:
        print("[..] 没找到已安装的快捷方式")
    print("[TIP] data/、resumes/ 里的求职数据保持原样，未被删除。")


def main():
    ap = argparse.ArgumentParser(description="安装 / 卸载求职作战看板桌面版")
    ap.add_argument("--skip-build", action="store_true", help="跳过构建，直接用现有 exe")
    ap.add_argument("--no-start-menu", action="store_true", help="只在桌面创建快捷方式")
    ap.add_argument("--uninstall", action="store_true", help="删除快捷方式")
    args = ap.parse_args()

    if args.uninstall:
        uninstall()
        return 0

    if not args.skip_build or not EXE.exists():
        print("[..] 构建 exe …")
        proc = subprocess.run([sys.executable, str(ROOT / "build.py")])
        if proc.returncode != 0:
            return proc.returncode
    if not EXE.exists():
        print(f"[ERR] 找不到 {EXE}，构建可能失败")
        return 1

    cmd = [
        sys.executable, str(ROOT / "scripts" / "make_shortcut.py"),
        "--target", str(EXE),
        "--name", SHORTCUT_NAME,
        "--icon", str(ICO),
        "--workdir", str(ROOT),
        "--description", "求职作战看板 · 本地求职决策系统",
        "--desktop",
    ]
    if not args.no_start_menu:
        cmd.append("--start-menu")
    proc = subprocess.run(cmd)
    if proc.returncode != 0:
        return proc.returncode

    print("\n[OK] 安装完成。双击桌面「求职作战看板」即可启动。")
    print(f"     程序：{EXE}")
    print(f"     数据：{ROOT / 'data'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
