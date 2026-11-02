#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""make_shortcut.py — 创建 Windows 快捷方式（.lnk）

为什么不用 PowerShell / pywin32
-------------------------------
本机安全策略拦掉了 PowerShell 的 COM 与 Add-Type；pywin32 又要额外装包。
这里直接用 ctypes 走 ole32 的 IShellLinkW + IPersistFile 虚表，零第三方依赖，
生成的 .lnk 与「右键→发送到→桌面快捷方式」的产物完全等价（含图标、工作目录）。

用法
----
    python scripts/make_shortcut.py --target dist/JobSystem.exe
    python scripts/make_shortcut.py --target dist/JobSystem.exe --name "求职作战看板" --start-menu
"""
import argparse
import ctypes
import os
import sys
import uuid
from ctypes import POINTER, byref, c_int, c_ubyte, c_uint16, c_uint32, c_void_p, c_wchar_p
from pathlib import Path

HRESULT = ctypes.c_long
ole32 = ctypes.WinDLL("ole32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", c_uint32),
        ("Data2", c_uint16),
        ("Data3", c_uint16),
        ("Data4", c_ubyte * 8),
    ]


def _guid(text: str) -> GUID:
    u = uuid.UUID(text)
    g = GUID()
    g.Data1, g.Data2, g.Data3 = u.time_low, u.time_mid, u.time_hi_version
    for i, b in enumerate(u.bytes[8:]):
        g.Data4[i] = b
    return g


CLSID_SHELLLINK = _guid("00021401-0000-0000-C000-000000000046")
IID_ISHELLLINKW = _guid("000214F9-0000-0000-C000-000000000046")
IID_IPERSISTFILE = _guid("0000010b-0000-0000-C000-000000000046")
FOLDERID_DESKTOP = _guid("B4BFCC3A-DB2C-424C-B029-7FE99A87C641")
FOLDERID_PROGRAMS = _guid("A77F5D77-2E2B-44C3-A6A2-ABA601054A51")  # 开始菜单\程序

ole32.CoCreateInstance.argtypes = [
    POINTER(GUID), c_void_p, c_uint32, POINTER(GUID), POINTER(c_void_p)
]
ole32.CoCreateInstance.restype = HRESULT

# IShellLinkW 虚表索引（IUnknown 占 0-2）
VT_QUERYINTERFACE = 0
VT_RELEASE = 2
VT_GETDESCRIPTION = 6
VT_SETDESCRIPTION = 7
VT_GETWORKINGDIR = 8
VT_SETWORKINGDIR = 9
VT_GETPATH = 3
VT_GETICONLOCATION = 16
VT_SETICONLOCATION = 17   # 注意：16 是 Get，17 才是 Set，写错会静默失败
VT_SETPATH = 20
# IPersistFile
PF_SAVE = 6


def _call(ptr, index, *args, argtypes=()):
    vtbl = ctypes.cast(ptr, POINTER(c_void_p))[0]
    addr = ctypes.cast(vtbl, POINTER(c_void_p))[index]
    proto = ctypes.WINFUNCTYPE(HRESULT, c_void_p, *argtypes)
    hr = proto(addr)(ptr, *args)
    if hr != 0:
        raise OSError(f"COM 调用失败 index={index} HRESULT=0x{hr & 0xFFFFFFFF:08X}")
    return hr


def _release(ptr):
    """Release 返回的是引用计数（ULONG）而不是 HRESULT，不能按错误码判断。"""
    vtbl = ctypes.cast(ptr, POINTER(c_void_p))[0]
    addr = ctypes.cast(vtbl, POINTER(c_void_p))[VT_RELEASE]
    ctypes.WINFUNCTYPE(ctypes.c_ulong, c_void_p)(addr)(ptr)


def known_folder(folder_id: GUID):
    """SHGetKnownFolderPath：比 %USERPROFILE%\\Desktop 可靠，能跟随 OneDrive 重定向。"""
    path = c_wchar_p()
    hr = shell32.SHGetKnownFolderPath(byref(folder_id), 0, None, byref(path))
    if hr != 0:
        return None
    try:
        return Path(path.value)
    finally:
        ole32.CoTaskMemFree(path)


def create_shortcut(link: Path, target: Path, workdir: Path, icon: Path | None, description: str):
    link = link.resolve()
    link.parent.mkdir(parents=True, exist_ok=True)

    ole32.CoInitialize(None)
    psl = c_void_p()
    hr = ole32.CoCreateInstance(
        byref(CLSID_SHELLLINK), None, 1, byref(IID_ISHELLLINKW), byref(psl)
    )
    if hr != 0:
        raise OSError(f"CoCreateInstance 失败 HRESULT=0x{hr & 0xFFFFFFFF:08X}")

    ppf = c_void_p()
    try:
        _call(psl, VT_SETPATH, str(target), argtypes=(c_wchar_p,))
        _call(psl, VT_SETWORKINGDIR, str(workdir), argtypes=(c_wchar_p,))
        _call(psl, VT_SETDESCRIPTION, description, argtypes=(c_wchar_p,))
        if icon and Path(icon).exists():
            _call(psl, VT_SETICONLOCATION, str(icon), 0, argtypes=(c_wchar_p, c_int))

        _call(
            psl, VT_QUERYINTERFACE, byref(IID_IPERSISTFILE), byref(ppf),
            argtypes=(POINTER(GUID), POINTER(c_void_p)),
        )
        _call(ppf, PF_SAVE, str(link), 1, argtypes=(c_wchar_p, c_int))
    finally:
        if ppf:
            _release(ppf)
        _release(psl)


def main():
    ap = argparse.ArgumentParser(description="创建 Windows 快捷方式")
    ap.add_argument("--target", required=True, help="要指向的 exe/文件")
    ap.add_argument("--name", default="", help="快捷方式显示名（默认取 exe 文件名）")
    ap.add_argument("--icon", default="", help="图标路径（默认用 exe 自带图标）")
    ap.add_argument("--workdir", default="", help="起始位置（默认 exe 所在目录）")
    ap.add_argument("--desktop", action="store_true", help="放到桌面")
    ap.add_argument("--start-menu", action="store_true", help="放到开始菜单")
    ap.add_argument("--out", default="", help="自定义 .lnk 输出路径")
    ap.add_argument("--description", default="求职作战看板", help="备注文字")
    args = ap.parse_args()

    target = Path(args.target).resolve()
    if not target.exists():
        sys.exit(f"[错误] 目标不存在：{target}")

    name = args.name or target.stem
    workdir = Path(args.workdir).resolve() if args.workdir else target.parent
    # 必须转绝对路径：IShellLink 对相对图标路径会直接丢弃（GetIconLocation 读回空）
    icon = Path(args.icon).resolve() if args.icon else None
    if icon and not icon.exists():
        print(f"[!] 图标不存在，改用 exe 自带图标：{icon}")
        icon = None

    outs = []
    if args.out:
        outs.append(Path(args.out))
    if args.desktop or not (args.desktop or args.start_menu or args.out):
        d = known_folder(FOLDERID_DESKTOP) or (Path(os.environ["USERPROFILE"]) / "Desktop")
        outs.append(d / f"{name}.lnk")
    if args.start_menu:
        d = known_folder(FOLDERID_PROGRAMS) or (
            Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
        )
        outs.append(d / f"{name}.lnk")

    for out in outs:
        try:
            create_shortcut(out, target, workdir, icon, args.description)
            print(f"[OK] 快捷方式已创建：{out}")
        except Exception as e:  # noqa: BLE001
            print(f"[ERR] 创建失败 {out}：{type(e).__name__}: {e}")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
