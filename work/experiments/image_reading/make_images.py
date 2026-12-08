"""cases.py の架空の画像を PNG にする（ADR 0063 判断6）。

Pillow と日本語のフォントが要る（AI 係の箱で：`apt install fonts-noto-cjk`・`pip install pillow`）。
出力は同じフォルダの images/（Git に入れない）。

使い方：
    python3 make_images.py [--font /usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc]
"""

from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from cases import CASES

HERE = Path(__file__).resolve().parent
DEFAULT_FONT = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"


def text_block(lines: list[str], font: ImageFont.FreeTypeFont, fg, bg, pad: int, gap: int, width: int | None = None) -> Image.Image:
    """行を上から並べた画像を作る。"""
    probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    sizes = [probe.textbbox((0, 0), line or " ", font=font) for line in lines] or [(0, 0, 200, 40)]
    w = width or max(b[2] for b in sizes) + pad * 2
    line_h = max(b[3] for b in sizes) + gap
    img = Image.new("RGB", (w, line_h * max(len(lines), 1) + pad * 2), bg)
    draw = ImageDraw.Draw(img)
    for i, line in enumerate(lines):
        draw.text((pad, pad + i * line_h), line, font=font, fill=fg)
    return img


def make(case: dict, font_path: str) -> Image.Image:
    style, lines = case["style"], case["lines"]
    font = ImageFont.truetype(font_path, 28)
    if style == "chat_dark":
        return text_block(lines, font, (220, 221, 222), (49, 51, 56), 32, 18, 900)
    if style == "chat_light":
        return text_block(lines, font, (30, 31, 34), (255, 255, 255), 32, 18, 900)
    if style == "memo":
        img = text_block(lines, ImageFont.truetype(font_path, 32), (40, 40, 60), (250, 246, 225), 48, 22)
        return img.rotate(2, expand=True, fillcolor=(120, 110, 100))
    if style == "table":
        cells = [line.split(" | ") for line in lines]
        col_w, row_h = 260, 64
        img = Image.new("RGB", (col_w * 3 + 40, row_h * len(cells) + 40), "white")
        draw = ImageDraw.Draw(img)
        for r, row in enumerate(cells):
            for c, cell in enumerate(row):
                x, y = 20 + c * col_w, 20 + r * row_h
                draw.rectangle((x, y, x + col_w, y + row_h), outline="black", width=2)
                draw.text((x + 12, y + 14), cell, font=font, fill="black")
        return img
    if style == "poster":
        img = Image.new("RGB", (900, 1100), (255, 210, 120))
        draw = ImageDraw.Draw(img)
        draw.ellipse((620, 40, 860, 280), fill=(255, 120, 60))
        sizes = [72, 44, 44, 40]
        y = 360
        for line, size in zip(lines, sizes):
            draw.text((60, y), line, font=ImageFont.truetype(font_path, size), fill=(60, 30, 10))
            y += size + 50
        return img
    if style == "code":
        return text_block(lines, ImageFont.truetype(font_path, 26), (200, 220, 255), (30, 30, 40), 32, 14, 900)
    if style == "small":
        return text_block(lines, ImageFont.truetype(font_path, 14), (90, 90, 90), (245, 245, 245), 16, 8)
    if style == "tilted":
        sign = text_block(lines, ImageFont.truetype(font_path, 40), (20, 20, 20), (240, 240, 235), 50, 30)
        photo = Image.new("RGB", (sign.width + 300, sign.height + 300), (90, 100, 110))
        photo.paste(sign.rotate(8, expand=True, fillcolor=(90, 100, 110)), (120, 110))
        noise = Image.effect_noise(photo.size, 30).convert("RGB")
        return Image.blend(photo, noise, 0.15).filter(ImageFilter.GaussianBlur(1))
    if style == "drawing":
        img = Image.new("RGB", (800, 600), (170, 220, 255))
        draw = ImageDraw.Draw(img)
        draw.rectangle((0, 420, 800, 600), fill=(110, 190, 90))
        draw.ellipse((600, 50, 720, 170), fill=(255, 220, 50))
        draw.rectangle((250, 260, 450, 440), fill=(200, 80, 60))
        draw.polygon([(230, 260), (350, 160), (470, 260)], fill=(120, 60, 40))
        draw.rectangle((330, 350, 380, 440), fill=(90, 50, 30))
        return img
    raise ValueError(f"知らない style：{style}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--font", default=DEFAULT_FONT)
    args = parser.parse_args()
    out = HERE / "images"
    out.mkdir(exist_ok=True)
    for case in CASES:
        path = out / f"{case['id']}.png"
        make(case, args.font).save(path)
        print(f"作った：{path.name}")


if __name__ == "__main__":
    main()
