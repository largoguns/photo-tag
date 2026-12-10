"""Titles and captions drawn with Pillow (OpenCV cannot draw accents or «ñ»).

Text is rendered once into an RGBA overlay and blended into frames with numpy, so a
caption repeated on hundreds of frames costs a single Pillow call.
"""

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
from django.conf import settings
from PIL import Image, ImageDraw, ImageFilter, ImageFont

WHITE = (255, 255, 255, 255)
SOFT_WHITE = (235, 235, 235, 255)
SHADOW = (0, 0, 0, 170)
LINE_SPACING = 0.35  # extra space between lines, relative to the font size
# A hidden name («███», anecdote videos) is drawn as a bar, whatever the font has.
MASK = "\u2588\u2588\u2588"
MASK_STAND_IN = "MMMM"


@lru_cache(maxsize=32)
def font(size, bold=False):
    path = Path(settings.VIDEO_FONT_BOLD_PATH if bold else settings.VIDEO_FONT_PATH)
    if path.is_file():
        return ImageFont.truetype(str(path), size)
    return ImageFont.load_default(size)


@dataclass(frozen=True)
class Line:
    text: str
    size: int
    bold: bool = False
    color: tuple = WHITE


@dataclass
class Overlay:
    """Premultiplied RGBA patch (as BGR + alpha) placed at (x, y) on the canvas."""

    bgr: np.ndarray
    alpha: np.ndarray
    x: int
    y: int

    def apply(self, frame):
        frame = frame.copy()
        height, width = self.alpha.shape
        x0, y0 = max(0, self.x), max(0, self.y)
        x1, y1 = min(frame.shape[1], self.x + width), min(frame.shape[0], self.y + height)
        if x1 <= x0 or y1 <= y0:
            return frame
        patch = (slice(y0 - self.y, y1 - self.y), slice(x0 - self.x, x1 - self.x))
        alpha = self.alpha[patch][..., None]
        region = frame[y0:y1, x0:x1].astype(np.float32)
        frame[y0:y1, x0:x1] = (region * (1 - alpha) + self.bgr[patch] * alpha).astype(np.uint8)
        return frame


def length(line_font, text):
    """Width of `text` in pixels, a hidden name counted as its bar."""
    return line_font.getlength(text.replace(MASK, MASK_STAND_IN))


def _draw(draw, xy, text, line_font, fill):
    """Draw `text` at `xy`; each hidden name is a rounded bar of the text's height."""
    x, y = xy
    parts = text.split(MASK)
    for index, part in enumerate(parts):
        if part:
            draw.text((x, y), part, font=line_font, fill=fill)
            x += line_font.getlength(part)
        if index < len(parts) - 1:
            width = line_font.getlength(MASK_STAND_IN)
            size = getattr(line_font, "size", 20)
            top, bottom = y + size * 0.18, y + size * 0.98
            draw.rounded_rectangle((x, top, x + width, bottom), radius=size * 0.12, fill=fill)
            x += width


def wrap(text, line_font, max_width):
    """Split `text` into lines no wider than `max_width` pixels (long words stay whole)."""
    words, lines, current = text.split(), [], ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if current and length(line_font, candidate) > max_width:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines or [""]


def render(lines, canvas, align="center", anchor="middle", margin=0.06):
    """Overlay with `lines` (list of Line), wrapped to the canvas width.

    align: "center" or "left". anchor: "middle" (vertically centred block) or "bottom".
    """
    max_width = int(canvas.width * (1 - 2 * margin))
    rows = []  # (text, font, color)
    for line in lines:
        line_font = font(line.size, line.bold)
        rows += [
            (text, line_font, line.color, line.size)
            for text in wrap(line.text, line_font, max_width)
        ]

    pad = max((size for *_, size in rows), default=0) // 3 + 4
    heights = [size for *_, size in rows]
    block_height = sum(heights) + int(LINE_SPACING * sum(heights[1:]))
    block_width = max((int(length(f, text)) for text, f, *_ in rows), default=0)
    width, height = block_width + 2 * pad, block_height + 2 * pad

    text_layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    shadow_layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw, shadow = ImageDraw.Draw(text_layer), ImageDraw.Draw(shadow_layer)
    y = pad
    for text, line_font, color, size in rows:
        line_width = length(line_font, text)
        x = pad + ((block_width - line_width) / 2 if align == "center" else 0)
        offset = max(1, size // 18)
        _draw(shadow, (x + offset, y + offset), text, line_font, SHADOW)
        _draw(draw, (x, y), text, line_font, color)
        y += size + int(LINE_SPACING * size)
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(max(1, pad // 4)))
    combined = Image.alpha_composite(shadow_layer, text_layer)

    rgba = np.asarray(combined, np.float32)
    alpha = rgba[..., 3] / 255.0
    bgr = rgba[..., 2::-1].copy()

    x = (canvas.width - width) // 2 if align == "center" else int(canvas.width * margin) - pad
    if anchor == "bottom":
        y = canvas.height - int(canvas.height * margin) - height + pad
    else:
        y = (canvas.height - height) // 2
    return Overlay(bgr=bgr, alpha=alpha, x=x, y=y)


def caption(text, canvas):
    """Small label in the bottom-left corner (year, decade or event of each frame)."""
    size = max(18, canvas.short_side // 22)
    return render([Line(text, size, bold=True)], canvas, align="left", anchor="bottom")
