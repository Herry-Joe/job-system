#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""desktop.py — 求职作战看板（桌面版）

双击运行后做三件事：
1. 后台线程起本地 HTTP 服务（复用 jobhunter.Handler，接口与 CLI 完全一致）；
2. 用系统自带的 WebView2 开一个原生窗口加载看板，没有地址栏、没有标签页；
3. 关窗即退出（服务线程是 daemon，不残留后台进程）。

设计取舍：
- 不自绘 UI，直接复用已打磨好的 HTML 看板，避免同一套界面维护两份；
- 数据全部在 exe 同级的 data/ 里，源码运行与打包运行共享同一份，不做数据副本；
- 无控制台窗口，因此所有致命错误必须走弹窗，否则用户只看到「双击没反应」。
"""
import os
import shutil
import socket
import sys
import threading
import traceback
from datetime import datetime
from pathlib import Path

APP_NAME = "求职作战看板"
HOST = "127.0.0.1"
BASE_PORT = 8650
PORT_TRIES = 10


def _base_dir() -> Path:
    """exe 所在目录 / 源码运行时的项目根。

    注意 desktop.py 本身就在项目根（不在 scripts/ 下），所以非 frozen 时取 .parent，
    而 jobhunter.py 在 scripts/ 下取 .parent.parent —— 两者不同，别抄错。
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _data_root(base: Path) -> Path:
    """向上最多找三层，定位含 data/profile.json 的目录。

    打包后 exe 常在 dist/ 下，而 data/ 在项目根；分发时又可能把 exe 与 data 放同一层。
    两种布局都要能跑，所以按「自身 → 上一级 → 上两级」依次探测。
    """
    cur = base
    for _ in range(3):
        if (cur / "data" / "profile.json").is_file():
            return cur
        if cur.parent == cur:
            break
        cur = cur.parent
    return base


ROOT = _data_root(_base_dir())
# 显式告诉 jobhunter 数据在哪，避免它在打包环境里按 _MEIPASS 算路径
os.environ.setdefault("JOBSYSTEM_ROOT", str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

# 顶层导入（不要放进 main）：PyInstaller 靠静态分析收集依赖，
# 动态 sys.path + 函数内 import 会让它漏掉 jobhunter/insights，打包后启动即崩。
import jobhunter as jh  # noqa: E402


def _packed(sub: str) -> Path | None:
    """PyInstaller 解压出来的资源目录；源码运行时返回 None。"""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        p = Path(base) / sub
        if p.exists():
            return p
    return None


def _asset(name: str) -> Path:
    """优先用打进包里的资源，其次用 exe 旁边的 assets/。"""
    packed = _packed(f"assets/{name}")
    return packed if packed else ROOT / "assets" / name


ICON = _asset("app.ico")
STORAGE = ROOT / "data" / ".webview"

# 打包时打进 _MEIPASS/seed 的示例数据 → 首次运行复制到 exe 旁边的 data/
SEED_FILES = {
    "profile.example.json": "profile.json",
    "resume.example.json": "resume.json",
    "employers.json": "employers.json",
    "market-skills.json": "market-skills.json",
    "settings.json": "settings.json",
}
SEED_DIRS = {
    "questions": "data/questions",
    "projects": "data/projects",
    "resumes": "resumes/master",
}


def _bootstrap_data() -> bool:
    """首次运行：把包内示例数据铺到 exe 旁边，做到「下载一个 exe 就能用」。

    只在目标文件不存在时复制，绝不覆盖用户已经改过的数据。
    返回 True 表示 data/profile.json 已就绪。
    """
    seed = _packed("seed")
    if not seed:
        print("[bootstrap] 包内找不到 seed 目录，无法自动初始化")
        return False
    data_dir = ROOT / "data"
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        for src_name, dst_name in SEED_FILES.items():
            src, dst = seed / src_name, data_dir / dst_name
            if src.is_file() and not dst.exists():
                shutil.copy2(src, dst)
        for src_rel, dst_rel in SEED_DIRS.items():
            src = seed / src_rel
            if not src.is_dir():
                print(f"[bootstrap] seed 中缺少目录 {src_rel}")
                continue
            dst = ROOT / dst_rel
            dst.mkdir(parents=True, exist_ok=True)
            for f in src.iterdir():
                if f.is_file() and not (dst / f.name).exists():
                    shutil.copy2(f, dst / f.name)
    except OSError as e:
        print(f"[bootstrap] 复制失败：{e}")
        return False
    ok = (data_dir / "profile.json").is_file()
    print(f"[bootstrap] 完成，profile.json 就绪={ok}，来源={seed}")
    return ok


def _fatal(msg: str):
    """无控制台环境下，错误必须弹窗，否则表现为「双击没反应」。"""
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, msg, APP_NAME, 0x10)
    except Exception:
        pass
    sys.exit(1)


def _port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.25):
            return True
    except OSError:
        return False


def _enable_dpi_awareness() -> bool:
    """声明进程 DPI 感知。

    不做这一步时进程处于 DPI-unaware：窗口按「逻辑像素」创建，而 WebView2 是独立进程、
    会自己按物理像素渲染，结果内部视口比窗口大一圈——页面右侧（页签、按钮）直接被裁掉。
    系统缩放 150% 时这个现象尤其明显。
    """
    import ctypes

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)   # PER_MONITOR_AWARE
        return True
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
            return True
        except Exception:
            return False


def _dpi_scale() -> float:
    """系统缩放比例（96 DPI = 1.0），仅用于诊断输出。"""
    try:
        import ctypes

        return max(1.0, ctypes.windll.user32.GetDpiForSystem() / 96.0)
    except Exception:
        return 1.0


def _pick_port(jh):
    """从 8650 起找一个可用端口；若已有本系统看板在跑则复用它（开第二个窗口不会冲突）。"""
    for p in range(BASE_PORT, BASE_PORT + PORT_TRIES):
        if not _port_open(HOST, p):
            return p, False          # 端口空着，需要自己起服务
        if jh._is_our_dashboard(HOST, p):
            return p, True           # 已有本系统实例，直接连
    return None, False


def _serve(jh, port):
    from http.server import ThreadingHTTPServer

    jh.Handler.db_path = str(jh.DEFAULT_DB)
    jh.get_db(jh.DEFAULT_DB).close()          # 确保建表 + 触发器，失败尽早暴露
    srv = ThreadingHTTPServer((HOST, port), jh.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _fallback_browser(jh, url):
    """WebView2 不可用时的降级：用 Chromium 系浏览器的 --app 模式开无地址栏窗口。"""
    import subprocess

    candidates = [jh._default_browser_exe() or ""]
    candidates += [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for exe in candidates:
        if exe and Path(exe).exists():
            proc = subprocess.Popen([exe, f"--app={url}", "--window-size=1320,880"])
            proc.wait()
            return True
    return False


def _probe(window):
    """诊断用：标定「请求尺寸 → 实际视口」的映射，供排查高 DPI 下的布局问题。"""
    import json
    import time

    time.sleep(1.5)
    rows = []
    for req_w in (1000, 1400, 1980):
        try:
            window.resize(req_w, 900)
            time.sleep(0.9)
            rows.append({
                "req": req_w,
                "innerWidth": window.evaluate_js("window.innerWidth"),
                "outerWidth": window.evaluate_js("window.outerWidth"),
                "screenW": window.evaluate_js("screen.width"),
                "dpr": window.evaluate_js("window.devicePixelRatio"),
            })
        except Exception as e:  # noqa: BLE001
            rows.append({"req": req_w, "error": f"{type(e).__name__}: {e}"})
    (ROOT / "data" / "_probe.json").write_text(
        json.dumps({"rows": rows}, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _setup_crash_log():
    """打包后没有控制台，任何未捕获异常/原生崩溃都会「窗口突然消失」。

    把 stdout/stderr 和 faulthandler 重定向到 data/app.log，事后可查。
    """
    if not getattr(sys, "frozen", False):
        return
    try:
        log_dir = ROOT / "data"
        log_dir.mkdir(parents=True, exist_ok=True)
        log = open(log_dir / "app.log", "a", encoding="utf-8", buffering=1)
    except Exception:
        return
    sys.stdout = log
    sys.stderr = log

    def _hook(etype, value, tb):
        traceback.print_exception(etype, value, tb, file=log)
        log.flush()

    sys.excepthook = _hook
    try:
        import faulthandler

        faulthandler.enable(log)
    except Exception:
        pass
    print(f"\n=== 启动 {datetime.now():%Y-%m-%d %H:%M:%S} ===")


def main():
    # DPI 感知必须最先声明：一旦 WinForms / WebView2 完成初始化再设就无效了
    _enable_dpi_awareness()
    _setup_crash_log()

    if not (ROOT / "data" / "profile.json").exists():
        # 打包版自带示例数据：首次运行自动铺开，用户不需要手动 setup
        if not _bootstrap_data():
            _fatal(
                "找不到数据目录，且包内没有可用的示例数据：\n"
                f"{ROOT / 'data'}\n\n"
                "如果这是源码运行，请先执行：python scripts/setup.py"
            )

    port, reused = _pick_port(jh)
    if port is None:
        _fatal(f"端口 {BASE_PORT}–{BASE_PORT + PORT_TRIES - 1} 全被占用，无法启动看板。")

    server = None
    if not reused:
        try:
            server = _serve(jh, port)
        except OSError as e:
            _fatal(f"无法监听端口 {port}：{e}")

    url = f"http://{HOST}:{port}/"

    try:
        import webview

        # 注意：pywebview/WinForms 在 DPI 感知下按「逻辑像素」创建窗口，系统会自动放大到
        # 物理像素。所以这里必须传逻辑尺寸；再乘一次 scale 会把窗口撑出屏幕。
        win = webview.create_window(
            APP_NAME,
            url,
            width=1320,
            height=880,
            min_size=(1000, 680),
            background_color="#F7F8FA",
        )
        STORAGE.mkdir(parents=True, exist_ok=True)

        def _on_closed():
            print(f"[{datetime.now():%H:%M:%S}] 窗口关闭事件 → 正常退出")

        try:
            win.events.closed += _on_closed
        except Exception:
            pass

        webview.start(
            func=_probe if os.environ.get("JOBSYSTEM_PROBE") else None,
            args=win if os.environ.get("JOBSYSTEM_PROBE") else None,
            icon=str(ICON) if ICON.exists() else None,
            private_mode=False,                 # 让 localStorage 持久，记住上次看的视图
            storage_path=str(STORAGE),
        )
    except Exception as e:  # noqa: BLE001
        # WebView2 缺失 / .NET 初始化失败时退到浏览器窗口，别让用户面对一个报错框
        if not _fallback_browser(jh, url):
            _fatal(f"窗口组件启动失败：{type(e).__name__}: {e}\n\n系统可能缺少 WebView2 运行时。")
    finally:
        if server is not None:
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass


if __name__ == "__main__":
    main()
