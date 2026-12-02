"""Output canvas and the ways a photo is laid on it (never black bars, never cut faces)."""

from dataclasses import dataclass

import cv2
import numpy as np

SQUARE = "square"
LANDSCAPE = "landscape"
VERTICAL = "vertical"  # 9:16, for phones and social networks


@dataclass(frozen=True)
class Canvas:
    width: int
    height: int

    @property
    def size(self):
        return self.width, self.height

    @property
    def short_side(self):
        """Titles and captions are sized by it, so they look the same in any format."""
        return min(self.width, self.height)

    def blank(self, value=0):
        return np.full((self.height, self.width, 3), value, np.uint8)


FORMATS = {
    SQUARE: Canvas(1080, 1080),
    LANDSCAPE: Canvas(1920, 1080),
    VERTICAL: Canvas(1080, 1920),
}


def for_format(name):
    return FORMATS.get(name, FORMATS[SQUARE])


def contain_rect(image_size, canvas, scale=1.0):
    """(x, y, w, h) of an image of `image_size` scaled to fit inside the canvas, centred."""
    width, height = image_size
    factor = min(canvas.width / width, canvas.height / height) * scale
    w, h = width * factor, height * factor
    return (canvas.width - w) / 2, (canvas.height - h) / 2, w, h


def cover(image, canvas):
    """Scale and centre-crop `image` so it fills the whole canvas."""
    height, width = image.shape[:2]
    factor = max(canvas.width / width, canvas.height / height)
    scaled = cv2.resize(
        image,
        (max(canvas.width, round(width * factor)), max(canvas.height, round(height * factor))),
        interpolation=cv2.INTER_AREA if factor < 1 else cv2.INTER_LINEAR,
    )
    y0 = (scaled.shape[0] - canvas.height) // 2
    x0 = (scaled.shape[1] - canvas.width) // 2
    return scaled[y0 : y0 + canvas.height, x0 : x0 + canvas.width]


def blurred(image, canvas, strength=0.04, darken=0.0):
    """The image filling the canvas, blurred (strength = sigma relative to the canvas).

    Blurs a downscaled copy and scales it back up: same look, a fraction of the cost.
    """
    small = Canvas(max(16, canvas.width // 8), max(16, canvas.height // 8))
    background = cover(image, small)
    sigma = max(1.0, strength * small.width)
    background = cv2.GaussianBlur(background, (0, 0), sigma)
    background = cv2.resize(background, canvas.size, interpolation=cv2.INTER_LINEAR)
    if darken:
        background = cv2.convertScaleAbs(background, alpha=1.0 - darken)
    return background


def backdrop(image, canvas):
    """Very blurred and darkened version of a photo, behind title and chapter cards."""
    return blurred(image, canvas, strength=0.12, darken=0.55)


def fit_with_blur(image, canvas, background=None):
    """The whole photo, centred, over a blurred copy of itself where proportions differ."""
    if background is None:
        background = blurred(image, canvas, darken=0.15)
    frame = background.copy()
    x, y, w, h = contain_rect((image.shape[1], image.shape[0]), canvas)
    x0, y0, x1, y1 = round(x), round(y), round(x + w), round(y + h)
    if x1 > x0 and y1 > y0:
        frame[y0:y1, x0:x1] = cv2.resize(
            image,
            (x1 - x0, y1 - y0),
            interpolation=cv2.INTER_AREA if w < image.shape[1] else cv2.INTER_LINEAR,
        )
    return frame
