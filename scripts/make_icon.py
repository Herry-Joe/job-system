#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""make_icon.py — 生成应用图标（app.ico / app.png）

设计：深蓝渐变圆角方块 + 三根递增白色柱条。取「看板 / 统计 / 投递推进」之意，
图形极简、无细线，保证 16x16 缩到任务栏时仍可辨认。

每个尺寸单独渲染（不是从大图缩），小尺寸会自动加粗圆角比例，避免糊成一团。
ICO 由本脚本手工封装（Vista+ 允许内嵌 PNG），从而完全控制每个尺寸的图像。
"""
import io
import struct
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

SIZES = [16, 24, 32, 48, 64, 128, 256]
SS = 4                # 超采样倍数（抗锯齿）
ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"

C_TOP = (24, 78, 124)     # #184E7C 深蓝
C_BOT = (74, 158, 226)    # #4A9EE2 亮蓝


def _gradient(w, h):
    """竖向渐变，返回 RGB 图。"""
    img = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(img)
    for y in range(h):
        t = y / max(1, h - 1)
        d.line([(0, y), (w, y)], fill=tuple(int(C_TOP[i] + (C_BOT[i] - C_TOP[i]) * t) for i in range(3)))
    return img


def render(size):
    S = size * SS
    canvas = Image.new("RGBA", (S, S), (0, 0, 0, 0))

    # 圆角底板（小尺寸圆角比例略大，视觉更饱满）
    radius = int(S * (0.26 if size <= 32 else 0.22))
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, S - 1, S - 1], radius=radius, fill=255)

    canvas.paste(_gradient(S, S), (0, 0))
    canvas.putalpha(mask)

    # 顶部柔光，提升质感（小尺寸省略，避免发灰）
    if size >= 48:
        glow = Image.new("L", (S, S), 0)
        ImageDraw.Draw(glow).ellipse([-S * 0.35, -S * 0.55, S * 1.35, S * 0.42], fill=42)
        glow = glow.filter(ImageFilter.GaussianBlur(S * 0.06))
        glow = Image.composite(glow, Image.new("L", (S, S), 0), mask)
        canvas = Image.composite(Image.new("RGBA", (S, S), (255, 255, 255, 255)), canvas, glow)

    d = ImageDraw.Draw(canvas)

    # 三根递增柱条：底边对齐 0.80，高度依次抬升
    bar_w = S * 0.172
    xs = [S * 0.168, S * 0.412, S * 0.656]
    tops = [S * 0.615, S * 0.425, S * 0.235]
    bottom = S * 0.800
    r = bar_w * (0.42 if size <= 32 else 0.36)
    for i, (x, top) in enumerate(zip(xs, tops)):
        # 最后一根稍亮，形成视觉落点
        fill = (255, 255, 255, 255) if i < 2 else (255, 255, 255, 255)
        d.rounded_rectangle([x, top, x + bar_w, bottom], radius=r, fill=fill)

    return canvas.resize((size, size), Image.LANCZOS)


def build_ico(png_bytes_list):
    """手工封装 ICO：每个尺寸存一份独立 PNG（Vista+ 支持）。"""
    n = len(png_bytes_list)
    header = struct.pack("<HHH", 0, 1, n)
    offset = 6 + 16 * n
    entries, blob = b"", b""
    for size, png in png_bytes_list:
        w = 0 if size >= 256 else size          # 256 在 ICO 里记作 0
        entries += struct.pack("<BBBBHHII", w, w, 0, 0, 1, 32, len(png), offset + len(blob))
        blob += png
    return header + entries + blob


def main():
    ASSETS.mkdir(parents=True, exist_ok=True)
    pngs = []
    for s in SIZES:
        im = render(s)
        buf = io.BytesIO()
        im.save(buf, format="PNG", optimize=True)
        pngs.append((s, buf.getvalue()))
        if s == 256:
            im.save(ASSETS / "app.png")

    ico_path = ASSETS / "app.ico"
    ico_path.write_bytes(build_ico(pngs))
    print(f"[OK] {ico_path}  ({ico_path.stat().st_size} bytes, {len(SIZES)} 个尺寸: {SIZES})")
    print(f"[OK] {ASSETS / 'app.png'}")


if __name__ == "__main__":
    main()
