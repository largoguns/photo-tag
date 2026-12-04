"""Restoring photos with classic image processing (docs/spec/restore.md): dust and specks,
scratches, faded colours and colour casts, contrast, and optionally grain and sharpness.

No AI: nothing is invented, only cleaned and corrected, with OpenCV and NumPy. Each step is
optional; faces (boxes of the photo) are protected (higher dust threshold, skin kept from
turning green or magenta). The original is never touched: the result is a variant.
"""

from dataclasses import dataclass

import cv2
import numpy as np
from django.conf import settings

# Detection (scanner, «Para restaurar»): named so they can be tuned after `restore_report`.
CAST_MAX = 8.0  # distance of the neutral tones' mean (a, b) from grey, Lab units
LOW_CHROMA = 12.0  # mean chroma below this is too little for a colour photo
DUST_MANY = 40.0  # specks per megapixel (of the analysis copy) that make it worth it
ANALYSIS_SIDE = 1000
PREVIEW_SIDE = 1000

DUST_THRESHOLDS = {"low": 40, "medium": 28, "high": 18}  # contrast of a speck with its surround
FACE_DUST_FACTOR = 2.0  # light specks inside faces need this much more contrast
CATCHLIGHT_MAX = 80  # a light speck on a background this dark is a catchlight in a pupil
WHITE_BALANCE_MIX = 0.7  # warm scenes (sunsets, bulbs) are not fully neutralized
LEVELS_MIX = 0.5  # levels per channel, mixed with the same levels for all of them
SKIN_TONE_LIMIT = 6.0  # largest change of a/b allowed inside faces
NEUTRAL_CHROMA = 12.0
SCRATCH_ANGLES = range(0, 180, 15)
SCRATCH_MIN_ELONGATION = 6.0
SCRATCH_MAX_WIDTH = 6
SCRATCH_THRESHOLD = 22

DEFAULT_OPTIONS = {
    "dust": True,
    "dust_strength": "medium",
    "scratches": True,
    "color": True,
    "contrast": True,
    "grain": False,
    "sharpen": False,
}


@dataclass
class Box:
    x: int
    y: int
    w: int
    h: int


def options_from(data):
    """Validated options (anything unknown takes its default)."""
    options = dict(DEFAULT_OPTIONS)
    for key in ("dust", "scratches", "color", "contrast", "grain", "sharpen"):
        if key in data:
            options[key] = bool(data[key])
    if data.get("dust_strength") in DUST_THRESHOLDS:
        options["dust_strength"] = data["dust_strength"]
    return options


def _face_mask(shape, faces, ellipse=False, feather=0):
    mask = np.zeros(shape[:2], np.uint8)
    for face in faces:
        if ellipse:
            centre = (int(face.x + face.w / 2), int(face.y + face.h / 2))
            cv2.ellipse(mask, centre, (int(face.w / 2), int(face.h / 2)), 0, 0, 360, 255, -1)
        else:
            cv2.rectangle(mask, (face.x, face.y), (face.x + face.w, face.y + face.h), 255, -1)
    if feather:
        mask = cv2.GaussianBlur(mask, (0, 0), feather)
    return mask


def _strong_edges(lightness, sigma):
    """Real edges (window frames, cables, outlines): those of a blurred copy, which thin
    specks and scratches do not survive."""
    blurred = cv2.GaussianBlur(lightness, (0, 0), sigma)
    median = float(np.median(blurred))
    edges = cv2.Canny(blurred, int(max(10, 0.66 * median)), int(min(255, 1.33 * median + 20)))
    return cv2.dilate(edges, np.ones((5, 5), np.uint8))


# ---------------------------------------------------------------------------
# 1. Dust and specks
# ---------------------------------------------------------------------------


def dust_mask(image, faces=(), strength="medium"):
    """Small, high-contrast specks, light or dark (top-hat / black-hat), not on real edges.
    Inside faces the bar is higher: dark specks (pupils, moles) stay, and light ones need
    more contrast and must not sit on something dark (the catchlight of an eye)."""
    lightness = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)[..., 0]
    height, width = lightness.shape
    size = max(5, (min(height, width) // 200) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))
    light = cv2.morphologyEx(lightness, cv2.MORPH_TOPHAT, kernel)
    dark = cv2.morphologyEx(lightness, cv2.MORPH_BLACKHAT, kernel)
    threshold = DUST_THRESHOLDS.get(strength, DUST_THRESHOLDS["medium"])
    light_specks, dark_specks = light > threshold, dark > threshold
    if faces:
        in_faces = _face_mask(lightness.shape, faces) > 0
        under = cv2.morphologyEx(lightness, cv2.MORPH_OPEN, kernel)  # without the light specks
        catchlight = cv2.erode(under, kernel) < CATCHLIGHT_MAX
        light_specks &= ~in_faces | ((light > threshold * FACE_DUST_FACTOR) & ~catchlight)
        dark_specks &= ~in_faces
    candidates = (light_specks | dark_specks).astype(np.uint8)
    max_area = max(4, int(settings.RESTORE_DUST_MAX_AREA * height * width))
    count, labels, stats, _centroids = cv2.connectedComponentsWithStats(candidates, connectivity=8)
    edges = _strong_edges(lightness, 2.0) > 0
    keep = np.zeros(count, bool)
    for label in range(1, count):
        area = stats[label, cv2.CC_STAT_AREA]
        w, h = stats[label, cv2.CC_STAT_WIDTH], stats[label, cv2.CC_STAT_HEIGHT]
        if area <= max_area and max(w, h) <= 4 * max(3, size):
            keep[label] = True
    mask = keep[labels].astype(np.uint8) * 255
    mask[edges & (mask > 0)] = 0  # specks on long, strong edges are details
    return cv2.dilate(mask, np.ones((3, 3), np.uint8))


def remove_dust(image, faces=(), strength="medium"):
    mask = dust_mask(image, faces, strength)
    if not mask.any():
        return image
    return cv2.inpaint(image, mask, 3, cv2.INPAINT_TELEA)


# ---------------------------------------------------------------------------
# 2. Scratches
# ---------------------------------------------------------------------------


def scratch_mask(image):
    """Thin, long light lines: a small top-hat keeps thin bright structures, an opening
    with a line in each orientation keeps the long ones; real edges are left out."""
    lightness = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)[..., 0]
    height, width = lightness.shape
    thin = cv2.morphologyEx(
        lightness, cv2.MORPH_TOPHAT, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    )
    # A little thicker, so a 1 px line between two tested angles still holds a line.
    thin = cv2.dilate(thin, np.ones((3, 3), np.uint8))
    length = max(15, min(height, width) // 25)
    edges = _strong_edges(lightness, 3.0) > 0
    mask = np.zeros_like(thin)
    # One orientation at a time: two scratches that cross are two lines, not an «X».
    for angle in SCRATCH_ANGLES:
        line = np.zeros((length, length), np.uint8)
        centre = length // 2
        dx = int(round(np.cos(np.radians(angle)) * centre))
        dy = int(round(np.sin(np.radians(angle)) * centre))
        cv2.line(line, (centre - dx, centre - dy), (centre + dx, centre + dy), 1, 1)
        opened = cv2.morphologyEx(thin, cv2.MORPH_OPEN, line)
        candidates = (opened > SCRATCH_THRESHOLD).astype(np.uint8)
        count, labels, stats, _c = cv2.connectedComponentsWithStats(candidates, connectivity=8)
        for label in range(1, count):
            x, y, w, h, area = stats[label]
            if area < length // 2:
                continue
            component = labels[y : y + h, x : x + w] == label
            points = np.column_stack(np.nonzero(component))[:, ::-1].astype(np.float32)
            (_cx, _cy), (a, b), _angle = cv2.minAreaRect(points)
            long_side, short_side = max(a, b), max(1.0, min(a, b))
            if long_side / short_side < SCRATCH_MIN_ELONGATION or short_side > SCRATCH_MAX_WIDTH:
                continue
            if edges[y : y + h, x : x + w][component].mean() >= 0.5:
                continue  # mostly on a real, wider edge: a detail
            mask[y : y + h, x : x + w][component] = 255
    return cv2.dilate(mask, np.ones((3, 3), np.uint8))


def remove_scratches(image):
    mask = scratch_mask(image)
    if not mask.any():
        return image
    return cv2.inpaint(image, mask, 3, cv2.INPAINT_NS)


# ---------------------------------------------------------------------------
# 3. Faded colour and casts (colour photos)
# ---------------------------------------------------------------------------


def levels(image, low=0.5, high=99.5):
    """Stretch each channel between its percentiles («auto colour» of photo editors)."""
    result = np.empty_like(image)
    for channel in range(image.shape[2]):
        values = image[..., channel]
        lo, hi = np.percentile(values, [low, high])
        if hi - lo < 1:
            result[..., channel] = values
            continue
        stretched = (values.astype(np.float32) - lo) * (255.0 / (hi - lo))
        result[..., channel] = np.clip(stretched, 0, 255).astype(np.uint8)
    return result


def neutral_offset(lab):
    """Mean (a, b) of the tones that should be neutral, relative to grey; None if too few.

    With a cast, nothing is neutral any more: the least saturated mid tones (the quarter
    with the lowest chroma, at least those under NEUTRAL_CHROMA) are the ones that were.
    """
    lightness = lab[..., 0].astype(np.float32)
    a = lab[..., 1].astype(np.float32) - 128
    b = lab[..., 2].astype(np.float32) - 128
    chroma = np.hypot(a, b)
    mid = (lightness > 50) & (lightness < 215)
    if mid.sum() < 0.01 * mid.size:
        return None
    threshold = max(NEUTRAL_CHROMA, float(np.percentile(chroma[mid], 25)))
    neutral = mid & (chroma <= threshold)
    if neutral.sum() < 0.01 * neutral.size:
        return None
    return float(a[neutral].mean()), float(b[neutral].mean())


def common_levels(image, low=0.5, high=99.5):
    """The same stretch for every channel: contrast back, the colour balance kept."""
    lo, hi = np.percentile(image, [low, high])
    if hi - lo < 1:
        return image
    return np.clip((image.astype(np.float32) - lo) * (255.0 / (hi - lo)), 0, 255).astype(np.uint8)


def boost_chroma(lab):
    """More colour for the dull tones than for the saturated ones, never above the limit
    (RESTORE_MAX_CHROMA_GAIN). `lab`: float32 Lab."""
    lab = lab.copy()
    a, b = lab[..., 1] - 128, lab[..., 2] - 128
    chroma = np.hypot(a, b)
    peak = max(float(np.percentile(chroma, 99)), 1.0)
    limit = settings.RESTORE_MAX_CHROMA_GAIN
    gain = 1 + (limit - 1) * np.clip(1 - chroma / peak, 0, 1)
    lab[..., 1] = 128 + a * gain
    lab[..., 2] = 128 + b * gain
    return lab


def correct_color(image, faces=()):
    # Levels per channel fix much of a cast, but alone they would also neutralize a scene
    # that is warm for real: half of it, plus the same stretch for all channels.
    stretched = cv2.addWeighted(levels(image), LEVELS_MIX, common_levels(image), 1 - LEVELS_MIX, 0)
    lab = cv2.cvtColor(stretched, cv2.COLOR_BGR2LAB).astype(np.float32)
    offset = neutral_offset(lab.astype(np.uint8))
    if offset is not None:  # white balance, mixed so warm scenes keep some warmth
        lab[..., 1] -= offset[0] * WHITE_BALANCE_MIX
        lab[..., 2] -= offset[1] * WHITE_BALANCE_MIX
    lab = boost_chroma(lab)
    if faces:  # skin: the tone moves at most a little from the levels-only version
        reference = cv2.cvtColor(stretched, cv2.COLOR_BGR2LAB).astype(np.float32)
        weight = _face_mask(image.shape, faces, ellipse=True, feather=6).astype(np.float32) / 255
        for channel in (1, 2):
            limited = np.clip(
                lab[..., channel],
                reference[..., channel] - SKIN_TONE_LIMIT,
                reference[..., channel] + SKIN_TONE_LIMIT,
            )
            lab[..., channel] = lab[..., channel] * (1 - weight) + limited * weight
    lab = np.clip(lab, 0, 255).astype(np.uint8)
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


# ---------------------------------------------------------------------------
# 4–6. Contrast, grain, sharpness
# ---------------------------------------------------------------------------


def improve_contrast(image, monochrome=False):
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    lightness = lab[..., 0]
    if monochrome:
        lo, hi = np.percentile(lightness, [0.5, 99.5])
        if hi - lo >= 1:
            lightness = np.clip((lightness.astype(np.float32) - lo) * 255 / (hi - lo), 0, 255)
            lightness = lightness.astype(np.uint8)
    clahe = cv2.createCLAHE(clipLimit=1.5, tileGridSize=(8, 8)).apply(lightness)
    lab[..., 0] = cv2.addWeighted(lightness, 0.5, clahe, 0.5, 0)
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


def reduce_grain(image):
    return cv2.fastNlMeansDenoisingColored(image, None, 4, 4, 7, 21)


def sharpen(image):
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    lightness = lab[..., 0]
    blurred = cv2.GaussianBlur(lightness, (0, 0), 1.2)
    lab[..., 0] = cv2.addWeighted(lightness, 1.5, blurred, -0.5, 0)
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


# ---------------------------------------------------------------------------
# Restoring
# ---------------------------------------------------------------------------


def restore(image, options=None, faces=(), color_photo=True):
    """The restored version of a BGR image (same size), with the steps in `options`."""
    options = options_from(options or {})
    result = image.copy()
    if options["dust"]:
        result = remove_dust(result, faces, options["dust_strength"])
    if options["scratches"]:
        result = remove_scratches(result)
    if options["color"] and color_photo:
        result = correct_color(result, faces)
    if options["contrast"]:
        result = improve_contrast(result, monochrome=not color_photo)
    if options["grain"]:
        result = reduce_grain(result)
    if options["sharpen"]:
        result = sharpen(result)
    return result


def _scaled(image, faces, side):
    scale = min(1.0, side / max(image.shape[:2]))
    if scale >= 1:
        return image, list(faces)
    small = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    boxes = [
        Box(int(f.x * scale), int(f.y * scale), max(1, int(f.w * scale)), max(1, int(f.h * scale)))
        for f in faces
    ]
    return small, boxes


def preview(image, options=None, faces=(), color_photo=True):
    """(original, restored), both at PREVIEW_SIDE: the comparator of the restore sheet."""
    small, boxes = _scaled(image, faces, PREVIEW_SIDE)
    return small, restore(small, options, boxes, color_photo)


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------


def analyse(image):
    """Metrics of a scanned photo for «Para restaurar»: colour cast of the neutral tones,
    mean chroma and specks per megapixel (of the analysis copy)."""
    small, _boxes = _scaled(image, (), ANALYSIS_SIDE)
    lab = cv2.cvtColor(small, cv2.COLOR_BGR2LAB)
    offset = neutral_offset(lab)
    a = lab[..., 1].astype(np.float32) - 128
    b = lab[..., 2].astype(np.float32) - 128
    mask = dust_mask(small)
    count = cv2.connectedComponents((mask > 0).astype(np.uint8))[0] - 1
    megapixels = small.shape[0] * small.shape[1] / 1e6
    return {
        "cast": round(float(np.hypot(*offset)), 2) if offset else 0.0,
        "chroma": round(float(np.hypot(a, b).mean()), 2),
        "dust_per_mp": round(count / megapixels, 1),
    }


def needs_restore(metrics, color_photo):
    """A colour photo with a cast or too little colour, or any photo with many specks."""
    if not metrics:
        return False
    if metrics.get("dust_per_mp", 0) > DUST_MANY:
        return True
    return color_photo and (
        metrics.get("cast", 0) > CAST_MAX or metrics.get("chroma", 99) < LOW_CHROMA
    )
