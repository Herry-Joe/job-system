#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""build.py — 一键构建桌面应用

产物：dist/JobSystem.exe（单文件、无控制台、带图标）

用法：
    python build.py              # 默认单文件（onefile）
    python build.py --onedir     # 目录模式，启动更快，便于排查缺失依赖
    python build.py --clean      # 先清掉 build/ 与 dist/ 再构建

关于打包配置的三个关键点（踩过才知道）：
1. pywebview 的 Windows 后端依赖 pythonnet/clr 动态加载 .NET 程序集，
   PyInstaller 的静态分析看不到，必须显式 collect-all pythonnet。
2. --windowed 去掉控制台：desktop.py 里所有致命错误都走 MessageBoxW 弹窗，
   否则用户只会看到「双击没反应」。
3. 数据（data/、resumes/）不打进 exe：那是用户的可写数据，
   必须留在 exe 旁边的真实目录里，否则每次启动都从只读包内读、改了也存不住。
"""
import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ICON = ROOT / "assets" / "app.ico"
APP_NAME = "JobSystem"
ENTRY = ROOT / "desktop.py"


def main():
    ap = argparse.ArgumentParser(description="构建 JobSystem 桌面应用")
    ap.add_argument("--onedir", action="store_true", help="目录模式（启动更快）")
    ap.add_argument("--clean", action="store_true", help="构建前清理 build/ 与 dist/")
    ap.add_argument("--console", action="store_true", help="保留控制台窗口（排查启动崩溃用）")
    ap.add_argument("--name", default=APP_NAME, help=f"产物名（默认 {APP_NAME}）")
    args = ap.parse_args()

    if not ICON.exists():
        sys.exit(f"[错误] 图标不存在：{ICON}\n先跑：python scripts/make_icon.py")
    if not ENTRY.exists():
        sys.exit(f"[错误] 入口文件不存在：{ENTRY}")

    if args.clean:
        for d in ("build", "dist"):
            shutil.rmtree(ROOT / d, ignore_errors=True)
        print("[OK] 已清理 build/ dist/")

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--console" if args.console else "--windowed",   # 调试时用 --console 看 traceback
        "--name", args.name,
        "--icon", str(ICON),
        "--onefile" if not args.onedir else "--onedir",
        # 图标打进包内，运行时通过 sys._MEIPASS 读取，exe 可脱离 assets/ 独立分发
        "--add-data", f"{ICON}{os.pathsep}assets",
        # 简历制作页与导出脚本：运行时同样从 _MEIPASS 读
        "--add-data", f"{ROOT / 'web'}{os.pathsep}web",
        "--add-data", f"{ROOT / 'scripts' / 'resume_docx.py'}{os.pathsep}scripts",
        # python-docx + lxml 打进包：Word 导出在进程内完成，不再依赖外部解释器，
        # 也避免 windowed 模式下子进程把主进程带崩
        "--collect-all", "docx",
        "--collect-all", "lxml",
        # pywebview 的 Windows 后端是动态 import，静态分析看不到
        "--hidden-import", "webview.platforms.edgechromium",
        "--hidden-import", "clr",
        # 业务模块在 scripts/ 下，必须显式加搜索路径，否则静态分析找不到 jobhunter/insights
        "--paths", str(ROOT / "scripts"),
        "--hidden-import", "resume_docx",
        "--hidden-import", "resume_schema",
        "--collect-all", "pythonnet",
        "--collect-all", "clr_loader",
        str(ENTRY),
    ]
    print("[..] 开始构建：", " ".join(cmd[:6]), "...")
    proc = subprocess.run(cmd, cwd=str(ROOT))
    if proc.returncode != 0:
        sys.exit(f"[错误] PyInstaller 构建失败，退出码 {proc.returncode}")

    exe = ROOT / "dist" / f"{args.name}.exe"
    if not exe.exists():
        sys.exit("[错误] 构建结束但找不到 exe，请检查 PyInstaller 输出")

    size_mb = exe.stat().st_size / 1024 / 1024
    print(f"\n[OK] 构建完成：{exe}  ({size_mb:.1f} MB)")
    print(f"     双击即可运行；数据目录保持在 {ROOT / 'data'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
