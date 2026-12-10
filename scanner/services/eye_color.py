"""The real eye colour in coloured versions (docs/spec/eye-color.md).

Colorizing invents the colour of the eyes. Each person's colour is measured on their
colour photos (`measure_face`, `reference`) and, after any engine colours a photo, `fix`
puts it back: the iris takes the reference's a and b, and a light iris is darkened
towards the reference's L (scaled, so its texture stays; never lightened). Only the iris
changes; its highlights and the pupil keep their light.

Colours are OpenCV's 8-bit Lab: L 0–255, a and b centred on 128. Distances (ΔE) use
L in CIE units (L·100/255) and a, b as they are.

Pure image work: no database here (catalog/services/eye_colors.py brings the faces,
persons and references).
"""

import datetime
import math
from dataclasses import dataclass, field

import cv2
import numpy as np
from django.conf import settings
from django.utils.translation import gettext_lazy as _

from scanner.services import face_mesh

# ---------------------------------------------------------------------------
# Names and presets
# ---------------------------------------------------------------------------

DARK_BROWN, BROWN, HAZEL, GREEN, BLUE, GRAY = (
    "dark_brown",
    "brown",
    "hazel",
    "green",
    "blue",
    "gray",
)

# Every threshold of the names in one place (hue in degrees of a*/b*, L in CIE units). The
# name is only shown: the correction always uses the measured colour.
EYE_LABELS = {
    "gray_max_chroma": 6.0,  # below: grey (light) or dark brown (dark)
    "gray_min_l": 45.0,
    "blue_hue": (180.0, 330.0),
    "green_hue": (92.0, 180.0),
    "hazel_hue": (70.0, 92.0),
    "dark_brown_max_l": 32.0,
}

# One colour per name for «Cambiar» / «Elegir color» (OpenCV Lab).
EYE_PRESETS = {
    DARK_BROWN: (71.0, 137.0, 142.0),
    BROWN: (97.0, 140.0, 150.0),
    HAZEL: (115.0, 134.0, 152.0),
    GREEN: (122.0, 118.0, 144.0),
    BLUE: (140.0, 124.0, 110.0),
    GRAY: (140.0, 127.0, 125.0),
}

LABEL_NAMES = {
    DARK_BROWN: _("Marrón oscuro"),
    BROWN: _("Marrón"),
    HAZEL: _("Avellana"),
    GREEN: _("Verde"),
    BLUE: _("Azul"),
    GRAY: _("Gris"),
}

# ---------------------------------------------------------------------------
# Thresholds of the spec
# ---------------------------------------------------------------------------

MIN_OPENING = 0.25  # eye opening / iris diameter
MIN_VISIBLE = 0.40  # visible iris / circle
PUPIL = 0.30  # pupil radius / iris radius
RED_PUPIL = 0.45  # with red eyes
RED_PUPIL_A = 165
RED_IRIS_A = 160
HIGHLIGHT_PERCENTILE = 95
SCLERA_DARKEST = 20  # percent dropped (eyelid shadow)
MIN_SCLERA_PIXELS = 15
EYES_DIFFER = 15.0  # ΔE between both eyes of a sample
ALREADY_CLOSE = 6.0  # ΔE: the engine's colour is good enough
OUTLIER_SIGMAS = 2.5
OUTLIER_FLOOR = 6.0  # never discard what is this close
CONFIDENT_SPREAD = 8.0
CONFIDENT_SAMPLES = 3
CONFIDENT_BIG_IRIS = 10.0
RECENT_YEARS = 15
OLD_YEARS = 50
OLDEST_WEIGHT = 0.3
UNDATED_WEIGHT = 0.5
SHARPNESS_REF = 300.0  # Face.sharpness at which a face counts as fully sharp
BABY_SAMPLE_YEARS = 3
BABY_FIX_YEARS = 2
CHROMA_SCALE = (0.4, 1.2)
# A light iris is darkened towards the reference's L (what makes eyes look light or dark),
# at most down to 35 % of its light: never flat black, still apart from the pupil.
LIGHT_MIN_GAIN = 0.35
# What changes in the iris: pixels this much lighter than its median (8-bit L) are
# highlights or the white of the eye and keep their light and colour; the edge is
# feathered over this fraction of the iris radius.
BRIGHT_DELTA = 35.0
HIGHLIGHT_MIN_L = 140.0  # a light spot inside the iris is a real highlight from here
EDGE_SOFTNESS = 0.12
PICKED_L = (30.0, 70.0)  # CIE L of a picked colour, so the iris is never grey
REFERENCE_CHANGED = 5.0  # ΔE: versions corrected with the old one are corrected again

# Reasons of the report (docs/spec/eye-color.md, 3).
NO_REFERENCE = "no_reference"
NOT_CONFIDENT = "not_confident"
DISABLED = "disabled"
BABY = "baby"
TOO_SMALL = "too_small"
CLOSED = "closed"
NO_MESH = "no_mesh"
ALREADY_CLOSE_REASON = "already_close"
SKIPPED = "skipped"
RED_EYE = "red_eye"
ERROR = "error"

REASON_NAMES = {
    NO_REFERENCE: _("sin referencia"),
    NOT_CONFIDENT: _("poco fiable"),
    DISABLED: _("desactivada"),
    BABY: _("bebé"),
    TOO_SMALL: _("ojo pequeño"),
    CLOSED: _("ojo cerrado"),
    NO_MESH: _("no se localizan los ojos"),
    ALREADY_CLOSE_REASON: _("ya tenía buen color"),
    SKIPPED: _("sin tocar"),
    RED_EYE: _("ojos rojos"),
    ERROR: _("error"),
}


# ---------------------------------------------------------------------------
# Colour helpers
# ---------------------------------------------------------------------------


def delta_e(first, second):
    """ΔE between two OpenCV Lab colours."""
    dl = (float(first[0]) - float(second[0])) * 100.0 / 255.0
    da = float(first[1]) - float(second[1])
    db = float(first[2]) - float(second[2])
    return math.sqrt(dl * dl + da * da + db * db)


def cie_l(value):
    return float(value) * 100.0 / 255.0


def label_for(lab):
    l_value, a_value, b_value = cie_l(lab[0]), float(lab[1]) - 128, float(lab[2]) - 128
    chroma = math.hypot(a_value, b_value)
    if chroma < EYE_LABELS["gray_max_chroma"]:
        return GRAY if l_value >= EYE_LABELS["gray_min_l"] else DARK_BROWN
    hue = math.degrees(math.atan2(b_value, a_value)) % 360
    low, high = EYE_LABELS["blue_hue"]
    if low <= hue < high:
        return BLUE
    low, high = EYE_LABELS["green_hue"]
    if low <= hue < high:
        return GREEN
    low, high = EYE_LABELS["hazel_hue"]
    if low <= hue < high:
        return HAZEL
    return DARK_BROWN if l_value < EYE_LABELS["dark_brown_max_l"] else BROWN


def lab_to_hex(lab):
    pixel = np.array([[[round(v) for v in lab]]], np.uint8)
    blue, green, red = cv2.cvtColor(pixel, cv2.COLOR_LAB2BGR)[0, 0]
    return f"#{int(red):02x}{int(green):02x}{int(blue):02x}"


def hex_to_lab(value):
    """OpenCV Lab of «#rrggbb», or None."""
    value = (value or "").strip().lstrip("#")
    if len(value) != 6:
        return None
    try:
        red, green, blue = (int(value[i : i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return None
    pixel = np.array([[[blue, green, red]]], np.uint8)
    return tuple(float(v) for v in cv2.cvtColor(pixel, cv2.COLOR_BGR2LAB)[0, 0])


def picked_reference(lab):
    """A colour from the picker as a reference: its L limited to 30–70 (CIE)."""
    low, high = (v * 255.0 / 100.0 for v in PICKED_L)
    return (min(max(float(lab[0]), low), high), float(lab[1]), float(lab[2]))


# ---------------------------------------------------------------------------
# 1. Finding the iris
# ---------------------------------------------------------------------------


@dataclass
class FaceBox:
    """Where a face is in the image being worked on (photo pixels, maybe scaled)."""

    x: float
    y: float
    w: float
    h: float
    landmarks: list = field(default_factory=list)

    @classmethod
    def of(cls, face, scale=(1.0, 1.0)):
        sx, sy = scale
        return cls(
            face.x * sx,
            face.y * sy,
            face.w * sx,
            face.h * sy,
            [[p[0] * sx, p[1] * sy] for p in (face.landmarks or [])],
        )


@dataclass
class Eye:
    center: tuple
    radius: float
    roi: tuple  # x0, y0, x1, y1 in image pixels
    soft: np.ndarray  # float32 0–1: where the colour goes (feathered)
    hard: np.ndarray  # bool: iris pixels without pupil and highlights
    circle: np.ndarray  # bool: the whole iris circle (inside the opening)
    pupil: np.ndarray  # bool
    sclera: np.ndarray  # bool: white of the eye
    manual: bool = False


@dataclass
class EyeResult:
    eye: Eye | None
    reason: str = ""


def _disk(shape, center, radius):
    height, width = shape
    yy, xx = np.mgrid[0:height, 0:width]
    return (xx - center[0]) ** 2 + (yy - center[1]) ** 2 <= radius * radius


def _finish_mask(lab_roi, circle, center_local, radius, pupil_ratio):
    pupil = _disk(circle.shape, center_local, radius * pupil_ratio) & circle
    iris = circle & ~pupil
    if iris.any():
        lightness = lab_roi[..., 0]
        limit = np.percentile(lightness[iris], HIGHLIGHT_PERCENTILE)
        hard = iris & (lightness <= limit)
    else:
        hard = iris
    soft = cv2.GaussianBlur(hard.astype(np.float32), (3, 3), 1.0)
    soft = np.where(pupil, 0.0, soft).astype(np.float32)
    return hard, soft, pupil


def _roi(center, radius, extra_points, shape):
    height, width = shape[:2]
    xs = [center[0] - 2 * radius, center[0] + 2 * radius]
    ys = [center[1] - 2 * radius, center[1] + 2 * radius]
    if extra_points is not None and len(extra_points):
        xs += [float(extra_points[:, 0].min()) - 2, float(extra_points[:, 0].max()) + 2]
        ys += [float(extra_points[:, 1].min()) - 2, float(extra_points[:, 1].max()) + 2]
    x0, x1 = max(0, int(math.floor(min(xs)))), min(width, int(math.ceil(max(xs))) + 1)
    y0, y1 = max(0, int(math.floor(min(ys)))), min(height, int(math.ceil(max(ys))) + 1)
    return x0, y0, x1, y1


def _opening(contour):
    """Height of the eye opening, across the line between its corners."""
    corner_a, corner_b = contour[0], contour[8]
    along = corner_b - corner_a
    length = float(np.hypot(*along))
    if length < 1e-6:
        return 0.0
    normal = np.array([-along[1], along[0]]) / length
    projected = (contour - corner_a) @ normal
    return float(projected.max() - projected.min())


def locate_eyes(lab, box, points, min_radius):
    """[EyeResult] of both eyes from the mesh points, with the reason of each discard."""
    height, width = lab.shape[:2]
    margin_x, margin_y = box.w * 0.15, box.h * 0.15
    contours = [points[list(indices)] for indices in face_mesh.EYE_CONTOURS]
    results = []
    for center_index, border in face_mesh.IRISES:
        center = points[center_index]
        radius = float(np.linalg.norm(points[list(border)] - center, axis=1).mean())
        inside = (
            box.x - margin_x <= center[0] <= box.x + box.w + margin_x
            and box.y - margin_y <= center[1] <= box.y + box.h + margin_y
            and 0 <= center[0] < width
            and 0 <= center[1] < height
        )
        if not inside or not np.isfinite(radius) or radius <= 0:
            results.append(EyeResult(None, NO_MESH))
            continue
        contour = min(contours, key=lambda c: float(np.linalg.norm(c.mean(axis=0) - center)))
        if radius < min_radius:
            results.append(EyeResult(None, TOO_SMALL))
            continue
        if _opening(contour) < MIN_OPENING * 2 * radius:
            results.append(EyeResult(None, CLOSED))
            continue
        x0, y0, x1, y1 = _roi(center, radius, contour, lab.shape)
        lab_roi = lab[y0:y1, x0:x1]
        local = (center[0] - x0, center[1] - y0)
        circle = _disk(lab_roi.shape[:2], local, radius)
        opening = np.zeros(lab_roi.shape[:2], np.uint8)
        polygon = np.round((contour - (x0, y0)) * 8).astype(np.int32)
        cv2.fillPoly(opening, [polygon], 1, lineType=cv2.LINE_8, shift=3)
        opening = opening.astype(bool)
        inside_circle = circle & opening
        if inside_circle.sum() < MIN_VISIBLE * math.pi * radius * radius:
            results.append(EyeResult(None, CLOSED))
            continue
        hard, soft, pupil = _finish_mask(lab_roi, inside_circle, local, radius, PUPIL)
        sclera = opening & ~_disk(lab_roi.shape[:2], local, radius * 1.1)
        results.append(
            EyeResult(
                Eye(
                    (float(center[0]), float(center[1])),
                    radius,
                    (x0, y0, x1, y1),
                    soft,
                    hard,
                    inside_circle,
                    pupil,
                    sclera,
                )
            )
        )
    return results


def manual_eye(lab, circle):
    """An iris marked by hand ({x, y, r} in image pixels): the circle without the pupil
    and the highlights, not cut by the eyelids (there is no mesh)."""
    center, radius = (float(circle["x"]), float(circle["y"])), float(circle["r"])
    if radius <= 0:
        return EyeResult(None, TOO_SMALL)
    x0, y0, x1, y1 = _roi(center, radius, None, lab.shape)
    if x1 <= x0 or y1 <= y0:
        return EyeResult(None, NO_MESH)
    lab_roi = lab[y0:y1, x0:x1]
    local = (center[0] - x0, center[1] - y0)
    disk = _disk(lab_roi.shape[:2], local, radius)
    hard, soft, pupil = _finish_mask(lab_roi, disk, local, radius, PUPIL)
    empty = np.zeros_like(disk)
    return EyeResult(Eye(center, radius, (x0, y0, x1, y1), soft, hard, disk, pupil, empty, True))


# ---------------------------------------------------------------------------
# 2. Measuring a face and the reference of a person
# ---------------------------------------------------------------------------


@dataclass
class Measure:
    lab: tuple | None
    radius: float = 0.0
    cast_weight: float = 1.0  # half when the cast comes from the whole photo
    reason: str = ""
    note: str = ""
    eyes_box: list | None = None


def photo_cast(image):
    """Grey-world gains of the whole photo (BGR), used when the white of the eye is not
    enough: the channel means made equal."""
    small = image if image.shape[0] * image.shape[1] < 400_000 else image[::4, ::4]
    means = small.reshape(-1, 3).astype(np.float64).mean(axis=0)
    return _gains(means)


def _gains(means):
    means = np.maximum(np.asarray(means, np.float64), 1.0)
    return Balance(np.clip(means.mean() / means, 0.5, 2.0))


@dataclass
class Balance:
    """Per channel (BGR): value · scale + offset makes the white of the eye (and, when it
    can be trusted, the pupil) neutral."""

    scale: np.ndarray
    offset: np.ndarray = field(default_factory=lambda: np.zeros(3))


def _black_point(image, eyes):
    """Mean BGR of the darkest half of the pupils, or None (red eyes, too few pixels)."""
    colours = []
    for eye in eyes:
        x0, y0, x1, y1 = eye.roi
        colours.append(image[y0:y1, x0:x1][eye.pupil])
    pixels = np.concatenate(colours) if colours else np.empty((0, 3))
    if len(pixels) < 4:
        return None
    total = pixels.astype(np.float64).sum(axis=1)
    darkest = pixels[total <= np.median(total)].astype(np.float64).mean(axis=0)
    if darkest.max() - darkest.min() > 60:  # a red (or reflecting) pupil
        return None
    return darkest


def _sclera_cast(image, lab, eyes):
    """The Balance that takes out the film's cast, measured where the photo should have no
    colour: the white of the eyes (and the pupils). None with too few pixels."""
    values, colours = [], []
    for eye in eyes:
        x0, y0, x1, y1 = eye.roi
        values.append(lab[y0:y1, x0:x1][eye.sclera])
        colours.append(image[y0:y1, x0:x1][eye.sclera])
    if not values:
        return None
    pixels, bgr = np.concatenate(values), np.concatenate(colours)
    if len(pixels) == 0:
        return None
    lightness = pixels[:, 0].astype(np.float32)
    low = np.percentile(lightness, SCLERA_DARKEST)
    high = np.percentile(lightness, HIGHLIGHT_PERCENTILE)
    kept = bgr[(lightness >= low) & (lightness <= high)]
    if len(kept) < MIN_SCLERA_PIXELS:
        return None
    white = kept.astype(np.float64).mean(axis=0)
    black = _black_point(image, eyes)
    if black is None or (white - black).min() < 40:
        return _gains(white)
    # Two points: the white of the eye and the pupil, both made neutral.
    white_target, black_target = white.mean(), black.mean()
    scale = np.clip((white_target - black_target) / (white - black), 0.5, 2.0)
    return Balance(scale, black_target - black * scale)


def _balanced_lab(bgr_pixels, balance):
    """OpenCV 8-bit Lab of BGR pixels once the cast is taken out."""
    balanced = bgr_pixels.astype(np.float32) * balance.scale.astype(np.float32)
    balanced = np.clip(balanced + balance.offset.astype(np.float32), 0, 255)
    lab = cv2.cvtColor((balanced / 255.0)[None].astype(np.float32), cv2.COLOR_BGR2LAB)[0]
    return np.column_stack([lab[:, 0] * 255.0 / 100.0, lab[:, 1] + 128.0, lab[:, 2] + 128.0])


def _eyes_box(eyes):
    x0 = min(e.center[0] - 2.5 * e.radius for e in eyes)
    x1 = max(e.center[0] + 2.5 * e.radius for e in eyes)
    y0 = min(e.center[1] - 1.8 * e.radius for e in eyes)
    y1 = max(e.center[1] + 1.8 * e.radius for e in eyes)
    return [round(x0), round(y0), round(x1 - x0), round(y1 - y0)]


def measure_face(image, box, points, min_radius=None, lab=None):
    """The iris colour of a face on an original colour photo, without the film's cast."""
    min_radius = settings.EYE_SAMPLE_MIN_IRIS_PX if min_radius is None else min_radius
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB) if lab is None else lab
    if points is None:
        return Measure(None, reason=NO_MESH)
    found = locate_eyes(lab, box, points, min_radius)
    eyes = [r.eye for r in found if r.eye is not None]
    if not eyes:
        return Measure(None, reason=found[0].reason if found else NO_MESH)
    gains = _sclera_cast(image, lab, eyes)
    cast_weight = 1.0
    if gains is None:
        gains, cast_weight = photo_cast(image), 0.5
    colours = []
    for eye in eyes:
        x0, y0, x1, y1 = eye.roi
        lab_roi = lab[y0:y1, x0:x1]
        pupil_pixels = lab_roi[eye.pupil]
        mask = eye.hard
        if len(pupil_pixels) and np.median(pupil_pixels[:, 1]) > RED_PUPIL_A:
            local = (eye.center[0] - x0, eye.center[1] - y0)
            mask, _soft, _pupil = _finish_mask(lab_roi, eye.circle, local, eye.radius, RED_PUPIL)
            pixels = lab_roi[mask].astype(np.float32)
            if not len(pixels) or np.median(pixels[:, 1]) > RED_IRIS_A:
                continue
        bgr = image[y0:y1, x0:x1][mask]
        if len(bgr):
            colours.append((eye, _balanced_lab(bgr, gains)))
    if not colours:
        return Measure(None, reason=RED_EYE)
    note = ""
    if len(colours) == 2:
        medians = [np.median(p, axis=0) for _e, p in colours]
        if delta_e(medians[0], medians[1]) > EYES_DIFFER:
            colours = [max(colours, key=lambda item: item[0].radius)]
            note = "eyes_differ"
    pixels = np.concatenate([p for _e, p in colours])
    median = np.median(pixels, axis=0)
    colour = (float(median[0]), float(median[1]), float(median[2]))
    return Measure(
        colour,
        radius=max(e.radius for e, _p in colours),
        cast_weight=cast_weight,
        note=note,
        eyes_box=_eyes_box([e for e, _p in colours]),
    )


def recency(taken_on, today=None):
    """1 for the last 15 years, down to 0.3 at 50 or more; 0.5 without a date."""
    if taken_on is None:
        return UNDATED_WEIGHT
    today = today or datetime.date.today()
    years = (today - taken_on).days / 365.25
    if years <= RECENT_YEARS:
        return 1.0
    if years >= OLD_YEARS:
        return OLDEST_WEIGHT
    share = (years - RECENT_YEARS) / (OLD_YEARS - RECENT_YEARS)
    return 1.0 - share * (1.0 - OLDEST_WEIGHT)


def sharpness_factor(sharpness):
    if sharpness is None:
        return 0.5
    return min(1.0, max(0.2, float(sharpness) / SHARPNESS_REF))


def sample_weight(radius, sharpness, taken_on, cast_weight=1.0, today=None):
    return radius * sharpness_factor(sharpness) * recency(taken_on, today) * cast_weight


@dataclass
class Sample:
    lab: tuple
    weight: float
    radius: float
    taken_on: datetime.date | None = None
    key: object = None


@dataclass
class Reference:
    lab: tuple | None
    label: str = ""
    samples: int = 0
    spread: float | None = None
    confident: bool = False
    kept: list = field(default_factory=list)


def _weighted_median(values, weights):
    order = np.argsort(values)
    values, weights = np.asarray(values)[order], np.asarray(weights)[order]
    cumulative = np.cumsum(weights)
    return float(values[np.searchsorted(cumulative, cumulative[-1] / 2.0)])


def _median_lab(samples):
    weights = [max(s.weight, 1e-6) for s in samples]
    return tuple(_weighted_median([s.lab[i] for s in samples], weights) for i in range(3))


def reference(samples, today=None):
    """The reference of a person from their valid samples (docs/spec/eye-color.md, 2)."""
    samples = [s for s in samples if s.lab is not None]
    if not samples:
        return Reference(None)
    median = _median_lab(samples)
    distances = np.array([delta_e(s.lab, median) for s in samples])
    sigma = 1.4826 * float(np.median(distances))  # robust: one wild sample cannot hide
    limit = max(OUTLIER_SIGMAS * sigma, OUTLIER_FLOOR)
    kept = [s for s, d in zip(samples, distances, strict=True) if d <= limit] or samples
    lab = _median_lab(kept)
    spread = float(np.mean([delta_e(s.lab, lab) for s in kept]))
    today = today or datetime.date.today()
    recent = [
        s.taken_on is not None and (today - s.taken_on).days / 365.25 <= RECENT_YEARS for s in kept
    ]
    confident = (len(kept) >= CONFIDENT_SAMPLES and spread <= CONFIDENT_SPREAD) or (
        1 <= len(kept) < CONFIDENT_SAMPLES
        and all(s.radius >= CONFIDENT_BIG_IRIS for s in kept)
        and all(recent)
    )
    return Reference(lab, label_for(lab), len(kept), spread, confident, kept)


def age_at(birth, when):
    """Whole years between two dates, or None if one is unknown."""
    if birth is None or when is None:
        return None
    years = when.year - birth.year - ((when.month, when.day) < (birth.month, birth.day))
    return years


# ---------------------------------------------------------------------------
# 3. Correcting the eyes of a coloured version
# ---------------------------------------------------------------------------


@dataclass
class Target:
    """What to do with one face of the version (from the references or from the tool)."""

    face_id: int
    person_id: int | None
    box: FaceBox
    mode: str = "reference"  # reference, color or skip
    lab: tuple | None = None  # the colour to put
    reason: str = ""  # set: the face is left as it is, for this reason
    intensity: float = 1.0
    circles: list | None = None  # [{x, y, r}] marked by hand, image pixels
    manual: bool = False


def light_gain(current_l, reference_l, intensity=1.0):
    """The factor for the iris's L: towards the reference's, never lighter, at most down to
    LIGHT_MIN_GAIN, and only part of the way with a lower intensity."""
    if current_l <= reference_l or current_l <= 0:
        return 1.0
    gain = max(reference_l / current_l, LIGHT_MIN_GAIN)
    return 1.0 - min(1.0, float(intensity)) * (1.0 - gain)


def _light_to_keep(lightness, eye, iris_l):
    """The light pixels that keep their light (see change_mask)."""
    bright = (lightness > iris_l + BRIGHT_DELTA).astype(np.uint8)
    count, labels = cv2.connectedComponents(bright, connectivity=8)
    if count <= 1:
        return np.zeros(lightness.shape, bool)
    index = labels.ravel()
    inside = np.bincount(index, weights=eye.circle.ravel(), minlength=count)
    sizes = np.bincount(index, minlength=count)
    peak = np.zeros(count)
    np.maximum.at(peak, index, lightness.ravel())
    # Reaching outside the circle: the white of the eye (or the skin) it spills onto.
    keep = (inside < sizes) | (peak >= HIGHLIGHT_MIN_L)
    keep[0] = False
    return keep[labels]


def change_mask(lightness, eye, iris_l):
    """Where the iris changes (0–1): the iris circle without what must keep its light,
    full inside, so no lighter ring nor specks, and feathered outwards in proportion to
    the iris's size, so the edge has no steps. What keeps its light:
    - the white of the eye where the circle spills onto it: what is much lighter than the
      iris and touches the circle's edge;
    - real highlights: a light spot inside that reaches HIGHLIGHT_MIN_L (a lighter fleck
      of the iris is darkened with the rest, keeping its texture);
    - the pupil, only where it is darker than the iris: it is the black that measuring
      the eyes relies on, and a pupil placed a little off must not leave iris untouched.
    """
    keep = _light_to_keep(lightness, eye, iris_l) | (eye.pupil & (lightness < iris_l))
    region = eye.circle & ~keep
    if not region.any():
        return np.zeros(lightness.shape, np.float32)
    sigma = max(0.8, EDGE_SOFTNESS * float(eye.radius))
    feathered = cv2.GaussianBlur(region.astype(np.float32), (0, 0), sigma)
    mask = np.maximum(feathered, region.astype(np.float32))  # full up to the iris's edge
    # Not blurred: a soft protection would leave a lighter ring on the iris pixels next to
    # the white of the eye and to the highlights; their own edge is already there.
    mask[keep] = 0.0
    return np.clip(mask, 0.0, 1.0).astype(np.float32)


def recolor(lab, eye, colour, intensity=1.0, check_close=True):
    """Put `colour` in the iris: its L scaled towards the reference's (the texture stays,
    it is never lightened) and its a and b, scaled by each pixel's new light. Returns the
    ΔE corrected, or None if the engine's colour was already close."""
    x0, y0, x1, y1 = eye.roi
    roi = lab[y0:y1, x0:x1].astype(np.float32)
    hard = eye.hard
    if not hard.any():
        return None
    l_ref = max(float(colour[0]), 1.0)
    current = np.median(roi[hard], axis=0)
    gain = light_gain(float(current[0]), l_ref, intensity)
    new_l = roi[..., 0] * gain
    factor = np.clip(new_l / l_ref, *CHROMA_SCALE) * float(intensity)
    new_a = 128.0 + (float(colour[1]) - 128.0) * factor
    new_b = 128.0 + (float(colour[2]) - 128.0) * factor
    wanted = (np.median(new_l[hard]), np.median(new_a[hard]), np.median(new_b[hard]))
    corrected = delta_e(current, wanted)
    if check_close and corrected < ALREADY_CLOSE:
        return None
    mask = change_mask(roi[..., 0], eye, float(current[0]))
    roi[..., 0] = roi[..., 0] * (1 - mask) + new_l * mask
    roi[..., 1] = roi[..., 1] * (1 - mask) + new_a * mask
    roi[..., 2] = roi[..., 2] * (1 - mask) + new_b * mask
    lab[y0:y1, x0:x1] = np.clip(np.round(roi), 0, 255).astype(np.uint8)
    return corrected


def _entry(target, applied, reason="", corrected=None):
    entry = {
        "face_id": target.face_id,
        "person_id": target.person_id,
        "applied": applied,
        "reason": "" if applied else reason,
        "delta_e": round(corrected, 1) if corrected is not None else None,
        "mode": target.mode,
        "manual": target.manual,
    }
    if target.lab is not None:
        entry["lab"] = [round(float(v), 1) for v in target.lab]
    if target.intensity != 1.0:
        entry["intensity"] = target.intensity
    if target.circles:
        entry["circles"] = target.circles
    return entry


def fix(image, targets, min_radius=None, mesh=None):
    """Correct the eyes of a coloured image (BGR). Returns (image, report): a new image
    only changed inside the irises, and one entry per face."""
    min_radius = settings.EYE_MIN_IRIS_PX if min_radius is None else min_radius
    mesh = mesh or _mesh_points
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    report = []
    changed = False
    for target in targets:
        if target.reason or target.mode == "skip" or target.lab is None:
            reason = target.reason or (SKIPPED if target.mode == "skip" else NO_REFERENCE)
            report.append(_entry(target, False, reason))
            continue
        colour = target.lab
        if target.circles:
            found = [manual_eye(lab, circle) for circle in target.circles]
        else:
            points = mesh(image, target.box)
            if points is None:
                report.append(_entry(target, False, NO_MESH))
                continue
            found = locate_eyes(lab, target.box, points, min_radius)
        corrections, reasons = [], []
        for result in found:
            if result.eye is None:
                reasons.append(result.reason)
                continue
            corrected = recolor(
                lab, result.eye, colour, target.intensity, check_close=not target.manual
            )
            if corrected is None:
                reasons.append(ALREADY_CLOSE_REASON)
            else:
                corrections.append(corrected)
        if corrections:
            changed = True
            report.append(_entry(target, True, corrected=max(corrections)))
        else:
            report.append(_entry(target, False, reasons[0] if reasons else NO_MESH))
    if not changed:
        return image, report
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR), report


def _mesh_points(image, box):
    return face_mesh.points_for_face(image, box)


def eyes_crop(image, boxes, scale=3, min_width=240):
    """Enlarged crop of the eyes of a face (the «Antes» / «Después» of the tool)."""
    x, y, w, h = boxes
    height, width = image.shape[:2]
    x0, y0 = max(0, int(x)), max(0, int(y))
    x1, y1 = min(width, int(x + w)), min(height, int(y + h))
    if x1 <= x0 or y1 <= y0:
        return None
    crop = image[y0:y1, x0:x1]
    factor = max(scale, min_width / max(1, crop.shape[1]))
    return cv2.resize(crop, None, fx=factor, fy=factor, interpolation=cv2.INTER_CUBIC)


def face_eyes_box(box, points=None):
    """[x, y, w, h] around the eyes of a face: from the mesh if there is one, else from
    YuNet's eyes, else the upper half of the box."""
    if points is not None:
        eyes = np.concatenate([points[list(c)] for c in face_mesh.EYE_CONTOURS])
        x0, y0 = eyes.min(axis=0)
        x1, y1 = eyes.max(axis=0)
        pad_x, pad_y = (x1 - x0) * 0.12, max((y1 - y0) * 0.6, (x1 - x0) * 0.08)
        return [x0 - pad_x, y0 - pad_y, x1 - x0 + 2 * pad_x, y1 - y0 + 2 * pad_y]
    if len(box.landmarks) >= 2:
        (ax, ay), (bx, by) = box.landmarks[0], box.landmarks[1]
        distance = math.hypot(bx - ax, by - ay)
        return [
            min(ax, bx) - 0.5 * distance,
            min(ay, by) - 0.35 * distance,
            abs(bx - ax) + distance,
            abs(by - ay) + 0.7 * distance,
        ]
    return [box.x, box.y + box.h * 0.15, box.w, box.h * 0.4]
