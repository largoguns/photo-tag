"""Colour mode of a photo: colour, sepia, tinted monochrome or black and white.

No AI: chroma and hue statistics in Lab (docs/spec/colorize.md, section 2.2).
"""

import logging
import math
from dataclasses import dataclass

import cv2
import numpy as np
from django.conf import settings

from catalog.models import Photo
from scanner.services.images import photo_path

logger = logging.getLogger("scanner")

MAX_SIDE = 512
BORDER_MARGIN = 0.03  # scan leftovers along each edge
MIN_LIGHTNESS, MAX_LIGHTNESS = 10, 95  # near black and near white carry no colour
MIN_HUE_CHROMA = 3  # below this the hue is just noise
# Enough valid pixels: this share of the analysed ones, and never fewer than MIN_PIXELS.
MIN_VALID_RATIO = 0.05
MIN_PIXELS = 500


@dataclass
class ColorResult:
    mode: str
    metrics: dict


def _shrink(image):
    height, width = image.shape[:2]
    scale = MAX_SIDE / max(height, width)
    if scale >= 1:
        return image
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    return cv2.resize(image, size, interpolation=cv2.INTER_AREA)


def _without_border(image):
    height, width = image.shape[:2]
    dy, dx = round(height * BORDER_MARGIN), round(width * BORDER_MARGIN)
    return image[dy : height - dy or None, dx : width - dx or None]


def measure(image):
    """Chroma and hue statistics of a BGR image (see `classify` for their use)."""
    if image.ndim == 2:
        image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    image = _without_border(_shrink(image))
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).reshape(-1, 3).astype(np.float32)
    lightness = lab[:, 0] * (100 / 255)
    valid = (lightness >= MIN_LIGHTNESS) & (lightness <= MAX_LIGHTNESS)
    a, b = lab[valid, 1] - 128, lab[valid, 2] - 128
    analysed = lab.shape[0]
    metrics = {
        "valid_ratio": round(float(valid.sum()) / analysed, 4) if analysed else 0.0,
        "chroma_p90": None,
        "hue_spread": None,
        "hue_mean": None,
    }
    if valid.sum() < max(MIN_PIXELS, MIN_VALID_RATIO * analysed):
        return metrics  # not enough pixels: no chroma, so the mode is unknown
    chroma = np.hypot(a, b)
    metrics["chroma_p90"] = round(float(np.percentile(chroma, 90)), 2)
    chromatic = chroma >= MIN_HUE_CHROMA
    if chromatic.any():
        # Chroma-weighted circular statistics: C·e^{ih} is just a + ib.
        sum_a, sum_b = float(a[chromatic].sum()), float(b[chromatic].sum())
        length = math.hypot(sum_a, sum_b) / float(chroma[chromatic].sum())
        length = min(max(length, 1e-12), 1.0)
        metrics["hue_spread"] = round(math.degrees(math.sqrt(-2 * math.log(length))), 2)
        metrics["hue_mean"] = round(math.degrees(math.atan2(sum_b, sum_a)) % 360, 2)
    return metrics


def decide(metrics):
    """Colour mode from measured metrics, with the current thresholds."""
    if not metrics or metrics.get("chroma_p90") is None:
        return str(Photo.ColorMode.UNKNOWN)
    if metrics["chroma_p90"] < settings.COLOR_GRAYSCALE_MAX_CHROMA:
        mode = Photo.ColorMode.GRAYSCALE
    elif metrics.get("hue_spread") is None:
        mode = Photo.ColorMode.COLOR  # chroma without a measurable hue: nothing monochrome
    elif metrics["hue_spread"] < settings.COLOR_MONO_MAX_HUE_SPREAD:
        sepia = settings.COLOR_SEPIA_HUE_MIN <= metrics["hue_mean"] <= settings.COLOR_SEPIA_HUE_MAX
        mode = Photo.ColorMode.SEPIA if sepia else Photo.ColorMode.TINTED
    else:
        mode = Photo.ColorMode.COLOR
    return str(mode)


def classify(image):
    """Colour mode of a BGR image, with the metrics it was decided on (and those of
    restoring: cast, chroma and specks, docs/spec/restore.md)."""
    from scanner.services import restore

    metrics = measure(image)
    try:
        metrics["restore"] = restore.analyse(image)
    except Exception:  # restoring metrics are only a hint
        metrics["restore"] = None
    return ColorResult(decide(metrics), metrics)


def needs_restore(mode, metrics):
    """Faded or with a cast (colour photos), or with many specks (any photo)."""
    from scanner.services import restore

    return restore.needs_restore((metrics or {}).get("restore"), mode == Photo.ColorMode.COLOR)


def assign(photo, result):
    """Set the result on the instance; a manual correction keeps its mode. Returns fields."""
    photo.color_metrics = result.metrics
    if not photo.color_mode_manual:
        photo.color_mode = result.mode
    photo.needs_restore = needs_restore(photo.color_mode, result.metrics)
    if photo.color_mode_manual:
        return ["color_metrics", "needs_restore"]
    return ["color_mode", "color_metrics", "needs_restore"]


def apply(photo, image):
    """Classify `image` (the photo's current file) and store the result."""
    result = classify(image)
    fields = assign(photo, result)
    Photo.objects.filter(pk=photo.pk).update(**{f: getattr(photo, f) for f in fields})
    return result


def set_manual(photo, mode):
    """An administrator's correction: kept when the photo is classified again."""
    photo.color_mode, photo.color_mode_manual = mode, True
    Photo.objects.filter(pk=photo.pk).update(color_mode=mode, color_mode_manual=True)


def automatic_mode(photo):
    """What the detection says about the photo (from its stored metrics), or None."""
    return decide(photo.color_metrics) if photo.color_metrics is not None else None


def set_automatic(photo):
    """Drop a manual correction and go back to the detected mode."""
    photo.color_mode_manual = False
    mode = automatic_mode(photo)
    if mode is None:  # never classified: measure the file (None if it cannot be read)
        image = read(photo)
        if image is not None:
            apply(photo, image)
        Photo.objects.filter(pk=photo.pk).update(color_mode_manual=False)
        return
    photo.color_mode = mode
    Photo.objects.filter(pk=photo.pk).update(color_mode=mode, color_mode_manual=False)


def read(photo):
    """The photo's file as a BGR image, or None if it cannot be read."""
    # original on purpose (best-version-everywhere.md)
    return cv2.imread(str(photo_path(photo.file_name)), cv2.IMREAD_COLOR)
