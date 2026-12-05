"""生成 guide 页社交分享封面图（OG / Twitter card），1200×630 PNG。

用法：uv run --with pillow python frontend/apps/web/scripts/gen-og-cover.py
产物：frontend/apps/web/public/guide/og-cover.png

纯品牌图形（无外部依赖、可复现），不烘焙域名，避免换域后图片过时。
仅在需要调整封面视觉时重跑；提交的是产物 PNG，本脚本只用于复现。
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H = 1200, 630
OUT = Path(__file__).resolve().parents[1] / "public" / "guide" / "og-cover.png"

BG_TOP = (246, 245, 240)  # #f6f5f0（guide theme-color）
BG_BOTTOM = (232, 229, 220)
INK = (28, 28, 28)
MUTED = (90, 90, 90)
ACCENT = (47, 109, 246)  # #2f6df6（guide 主按钮色）
PILL_BG = (255, 255, 255)
PILL_LINE = (215, 212, 202)

FONT_DIR = Path("/System/Library/Fonts")
FONT_HEI = str(FONT_DIR / "STHeiti Medium.ttc")
FONT_SANS = str(FONT_DIR / "Hiragino Sans GB.ttc")


def font(path: str, size: int, index: int = 0) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size, index=index)


def vgradient(size: tuple[int, int], top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    w, h = size
    base = Image.new("RGB", (1, h))
    for y in range(h):
        t = y / max(1, h - 1)
        base.putpixel((0, y), tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)))
    return base.resize((w, h))


def rounded(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], radius: int, **kw) -> None:
    draw.rounded_rectangle(box, radius=radius, **kw)


def center_text(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], text: str, fnt, fill) -> None:
    x0, y0, x1, y1 = box
    bbox = draw.textbbox((0, 0), text, font=fnt)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.text((x0 + (x1 - x0 - tw) / 2 - bbox[0], y0 + (y1 - y0 - th) / 2 - bbox[1]), text, font=fnt, fill=fill)


def wrap(draw: ImageDraw.ImageDraw, text: str, fnt, max_w: int) -> list[str]:
    lines: list[str] = []
    cur = ""
    for ch in text:
        trial = cur + ch
        if draw.textlength(trial, font=fnt) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = ch
    if cur:
        lines.append(cur)
    return lines


def main() -> None:
    img = vgradient((W, H), BG_TOP, BG_BOTTOM)
    draw = ImageDraw.Draw(img)

    # 右侧装饰：淡色大圆环，增加层次（不抢主体）
    for r, a in [(380, 26), (280, 34)]:
        overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        od = ImageDraw.Draw(overlay)
        od.ellipse((W - r, H // 2 - r, W + r, H // 2 + r), outline=ACCENT + (a,), width=2)
        img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
        draw = ImageDraw.Draw(img)

    f_title = font(FONT_HEI, 92)
    f_sub = font(FONT_SANS, 38)
    f_pill = font(FONT_SANS, 30)
    f_foot = font(FONT_SANS, 26)

    # 品牌标：直接粘贴网站 favicon（public/favicon_64.png），与浏览器标签栏图标保持一致
    fav = Image.open(OUT.parent.parent / "favicon_64.png").convert("RGBA").resize(
        (96, 96), Image.Resampling.LANCZOS
    )
    img.paste(fav, (100, 92), fav)

    # 标题
    draw.text((220, 100), "交易复盘", font=f_title, fill=INK)

    # 副标题（自动换行）
    sub = "把券商对账单，变成看得懂的投资复盘"
    lines = wrap(draw, sub, f_sub, 820)
    y = 250
    for ln in lines:
        draw.text((100, y), ln, font=f_sub, fill=MUTED)
        y += 52

    # 特性胶囊
    pills = ["导入对账单", "FIFO 回合", "净值与归因", "星星助手"]
    px = 100
    py = 410
    for p in pills:
        tw = draw.textlength(p, font=f_pill)
        bw = int(tw) + 56
        rounded(draw, (px, py, px + bw, py + 56), 28, fill=PILL_BG, outline=PILL_LINE, width=2)
        draw.text((px + 28, py + 10), p, font=f_pill, fill=INK)
        px += bw + 18

    # 底部标语
    draw.text((100, 540), "个人交易复盘工作台 · 让每一笔买卖都有迹可循", font=f_foot, fill=MUTED)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    img.save(OUT, "PNG", optimize=True)
    print(f"[gen-og-cover] wrote {OUT} ({W}x{H})")


if __name__ == "__main__":
    main()
