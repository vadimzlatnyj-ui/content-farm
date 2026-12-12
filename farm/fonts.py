"""Шрифты роликов: только свободные (SIL Open Font License), лежат в папке fonts рядом с программой.

Текст рисуется из файлов шрифтов (Pillow), а не из системных шрифтов Windows,
поэтому в ролике всегда тот шрифт, лицензия которого разрешает бесплатное использование.
Субтитры (libass в ffmpeg) получают эту же папку через fontsdir.
"""
import functools
import os
import re

import numpy as np

from . import store

# имя в настройках → (жирный файл, обычный файл)
FONTS = {
    "Montserrat": ("Montserrat-Black.ttf", "Montserrat-Medium.ttf"),
    "Russo One": ("RussoOne-Regular.ttf", "RussoOne-Regular.ttf"),
    "PT Sans": ("PTSans-Bold.ttf", "PTSans-Bold.ttf"),
}
DEFAULT = "Montserrat"
# имя семейства для субтитров (как записано внутри файла шрифта)
ASS_NAME = {"Montserrat": "Montserrat Black", "Russo One": "Russo One", "PT Sans": "PT Sans"}


def fonts_dir():
    for base in (store.RES, store.ROOT):
        d = os.path.join(base, "fonts")
        if os.path.isdir(d):
            return d
    return os.path.join(store.ROOT, "fonts")


def family(name):
    """Несвободные и неизвестные шрифты (Arial и т.п.) заменяются на Montserrat."""
    return name if name in FONTS else DEFAULT


@functools.lru_cache(maxsize=64)
def pil_font(name, size, bold=True):
    from PIL import ImageFont
    f = FONTS[family(name)][0 if bold else 1]
    return ImageFont.truetype(os.path.join(fonts_dir(), f), max(1, int(round(size))))


def width(name, size, text, bold=True):
    return pil_font(name, size, bold).getlength(text)


def wrap(name, size, text, max_w, bold=True):
    lines, line = [], ""
    for word in re.split(r"[ \t\n]+", text.strip()):  # неразрывный пробел не переносится
        t = f"{line} {word}".strip()
        if width(name, size, t, bold) > max_w and line:
            lines.append(line)
            line = word
        else:
            line = t
    if line:
        lines.append(line)
    return lines


@functools.lru_cache(maxsize=512)
def _surface(name, size, text, rgb, alpha, stroke, stroke_rgb, stroke_alpha, bold):
    """Готовая картинка текста для cairo: (surface, ширина текста, ascent, отступ)."""
    import cairo
    from PIL import Image, ImageDraw
    ft = pil_font(name, size, bold)
    pad = int(stroke) + 2
    l, t, r, b = ft.getbbox(text, stroke_width=int(stroke), anchor="ls")
    w, h = max(1, r - l + pad * 2), max(1, b - t + pad * 2)
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(img).text(
        (pad - l, pad - t), text, font=ft, anchor="ls",
        fill=tuple(int(c * 255) for c in rgb) + (int(alpha * 255),),
        stroke_width=int(stroke),
        stroke_fill=tuple(int(c * 255) for c in stroke_rgb) + (int(stroke_alpha * 255),))
    a = np.asarray(img, dtype=np.uint16)
    al = a[..., 3:4]
    pm = (a[..., :3] * al // 255).astype(np.uint8)  # cairo хранит премультиплицированный BGRA
    bgra = np.dstack([pm[..., 2], pm[..., 1], pm[..., 0], al[..., 0].astype(np.uint8)])
    stride = cairo.ImageSurface.format_stride_for_width(cairo.FORMAT_ARGB32, w)
    buf = np.zeros((h, stride // 4, 4), dtype=np.uint8)
    buf[:, :w] = bgra
    surf = cairo.ImageSurface.create_for_data(memoryview(buf).cast("B"), cairo.FORMAT_ARGB32, w, h, stride)
    # buf возвращаем вместе с картинкой: кэш держит его живым, пока жива картинка
    return surf, ft.getlength(text), pad - l, pad - t, buf


def draw(ctx, text, x, y, size, rgb=(1, 1, 1), alpha=1.0, stroke=0, stroke_rgb=(0, 0, 0),
         stroke_alpha=1.0, align="center", name=DEFAULT, bold=True):
    """Рисует text на cairo-контексте; y — базовая линия, align — center/left."""
    if not text:
        return 0
    surf, tw, ox, oy, _ = _surface(family(name), round(size, 1), text, tuple(rgb), round(alpha, 3),
                                int(round(stroke)), tuple(stroke_rgb), round(stroke_alpha, 3), bold)
    x0 = x - tw / 2 if align == "center" else x
    ctx.save()
    ctx.set_source_surface(surf, x0 - ox, y - oy)
    ctx.paint()
    ctx.restore()
    return tw
