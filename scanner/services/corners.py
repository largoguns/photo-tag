"""The lid left inside a crop: rounded corners and edge strips (docs/spec/rounded-corners.md).

The crop of a print is its smallest enclosing rectangle, so the white of the lid stays in
its rounded corners (and in thin strips when the print is slightly turned). `find_gaps`
finds that background, touching the crop's edges, and `fill` paints it with the local AI
(LaMa, as «Restaurar con IA», or OpenCV's TELEA without it): the photo stays rectangular
and whole instead of being cropped inwards. In «Recortar» mode the crop shrinks instead,
just enough to leave the gaps out.
"""

import logging
import math
from contextlib import ExitStack
from dataclasses import dataclass, field

import cv2
import numpy as np
from django.conf import settings

from scanner.services import cropping

logger = logging.getLogger("scanner")

VERSION = 1
DELTA_E = 6.0  # a region touching the edge is lid only if its colour is this close to it
ROUNDED_TOLERANCE = 0.35  # the run along each edge of a rounded corner, around its radius
STRIP_RATIO = 0.01  # an edge strip is at most this share of its side thick (on average)
DILATE = 3  # pixels around the gaps also filled: no white line at their edge
FACE_MARGIN = 0.10  # a face box grown by this on each side, for «corners_face»

FILL, CROP = "fill", "crop"
ROUNDED, STRIP, OTHER = "rounded", "strip", "other"
CORNER_NAMES = ("tl", "tr", "br", "bl")


@dataclass
class Gaps:
    """The lid inside a crop: `mask` (uint8 0/255), the mean radius of the rounded corners
    (None without any), how many (0–4), the gaps' share of the crop and each region."""

    mask: np.ndarray
    radius: float | None = None
    rounded: int = 0
    area: float = 0.0
    regions: list = field(default_factory=list)

    @property
    def large(self):
        """Too much background to fill: the crop itself is likely wrong."""
        return self.area > settings.CORNERS_MAX_AREA or any(
            region["area"] > settings.CORNERS_MAX_REGION for region in self.regions
        )

    def any(self):
        return bool(self.mask.any())

    def trimmed(self, margin, size=None):
        """The same gaps on the crop trimmed by `margin` px each side (the inset), resized
        to `size` (width, height) if the trimmed crop is a pixel off."""
        margin = int(round(margin))
        mask = self.mask
        height, width = mask.shape[:2]
        if margin and height > 2 * margin + 1 and width > 2 * margin + 1:
            mask = mask[margin : height - margin, margin : width - margin]
        if size is not None and (mask.shape[1], mask.shape[0]) != tuple(size):
            mask = cv2.resize(mask, tuple(size), interpolation=cv2.INTER_NEAREST)
        return Gaps(mask, self.radius, self.rounded, self.area, self.regions)

    def info(self, filled_with=None):
        """What `Photo.corners` keeps; empty without gaps."""
        if not self.regions:
            return {}
        return {
            "radius": round(self.radius) if self.radius else None,
            "rounded": self.rounded,
            "area": round(self.area, 4),
            "filled_with": filled_with,
            "version": VERSION,
        }


def _lab(image):
    return cv2.cvtColor(image.astype(np.float32) / 255, cv2.COLOR_BGR2LAB)


def _run(line):
    """Length of the run of True from the start of `line`."""
    off = np.flatnonzero(~line)
    return int(off[0]) if off.size else int(line.size)


def _corner_runs(region, corner):
    """Run of the region along each of the two edges that meet at `corner`."""
    height, width = region.shape
    if corner == "tl":
        return _run(region[0, :]), _run(region[:, 0])
    if corner == "tr":
        return _run(region[0, ::-1]), _run(region[:, width - 1])
    if corner == "br":
        return _run(region[height - 1, ::-1]), _run(region[::-1, width - 1])
    return _run(region[height - 1, :]), _run(region[::-1, 0])


def _classify(region, stats, shape):
    """ROUNDED (a quarter circle in a corner), STRIP (thin, along one side) or OTHER, and
    the radius of a rounded corner."""
    height, width = shape
    x, y, w, h, area = (int(v) for v in stats)
    corners = {
        "tl": region[0, 0],
        "tr": region[0, width - 1],
        "br": region[height - 1, width - 1],
        "bl": region[height - 1, 0],
    }
    touched = [name for name in CORNER_NAMES if corners[name]]
    if len(touched) == 1:
        radius = math.sqrt(area / (1 - math.pi / 4))
        along, down = _corner_runs(region, touched[0])
        low, high = radius * (1 - ROUNDED_TOLERANCE), radius * (1 + ROUNDED_TOLERANCE)
        if low <= along <= high and low <= down <= high:
            return ROUNDED, radius, touched[0]
    horizontal = w >= h
    on_side = (y == 0 or y + h == height) if horizontal else (x == 0 or x + w == width)
    length, side = (w, width) if horizontal else (h, height)
    if on_side and area / max(length, 1) <= STRIP_RATIO * side:
        return STRIP, None, None
    return OTHER, None, None


def find_gaps(crop, lid):
    """Gaps of a crop before its inset (BGR, unturned): the lid-like background connected
    with its edges whose colour is within DELTA_E of the lid's. A white inside the photo
    (a shirt, a burnt sky) never touches the edge; a white wall that does is not the lid's
    colour."""
    height, width = crop.shape[:2]
    empty = Gaps(np.zeros((height, width), np.uint8))
    if lid is None or crop.ndim != 3 or min(height, width) < 8:
        return empty
    candidate = cropping.lid_like(crop, lid).astype(np.uint8)
    count, labels, stats, _centroids = cv2.connectedComponentsWithStats(candidate, connectivity=8)
    if count <= 1:
        return empty
    edge = np.zeros(count, bool)
    for line in (labels[0, :], labels[-1, :], labels[:, 0], labels[:, -1]):
        edge[np.unique(line)] = True
    edge[0] = False
    if not edge.any():
        return empty
    lab = _lab(crop)
    reference = np.array(lid.lab, np.float32)
    mask = np.zeros((height, width), np.uint8)
    regions, radii = [], []
    total = float(height * width)
    for label in np.flatnonzero(edge):
        region = labels == label
        mean = lab[region].mean(axis=0)
        if float(np.linalg.norm(mean - reference)) >= DELTA_E:
            continue  # a white wall reaching the edge, not the lid
        kind, radius, corner = _classify(region, stats[label], (height, width))
        mask[region] = 255
        share = float(stats[label][cv2.CC_STAT_AREA]) / total
        entry = {"kind": kind, "area": round(share, 5)}
        if corner:
            entry["corner"] = corner
        regions.append(entry)
        if radius:
            radii.append(radius)
    return Gaps(
        mask=mask,
        radius=float(np.mean(radii)) if radii else None,
        rounded=len(radii),
        area=float((mask > 0).mean()),
        regions=regions,
    )


# ---------------------------------------------------------------------------
# Filling
# ---------------------------------------------------------------------------


def lama_available():
    from scanner.services import restore_ai

    return restore_ai.LAMA.available()


class Filler:
    """What fills the gaps of a batch of crops: LaMa, loaded the first time it is needed
    and released at the end; OpenCV's TELEA when LaMa is not there (`filled_with` says
    which, and the TELEA ones are filled again at night)."""

    def __init__(self, inpaint=None, name="lama"):
        self._given = inpaint
        self._name = name if inpaint else None
        self._inpaint = inpaint
        self._stack = ExitStack()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._stack.close()
        return False

    def get(self):
        """(inpaint function or None for TELEA, its name)."""
        if self._inpaint is None and self._name is None:
            from scanner.services import restore_ai

            if lama_available():
                runner = self._stack.enter_context(restore_ai.loaded(restore_ai.LAMA))
                self._inpaint, self._name = restore_ai.lama_inpaint(runner), "lama"
            else:
                self._name = "telea"
        return self._inpaint, self._name


def _keep_tone(original, filled, mask):
    """A monochrome photo stays so: the filled lightness with the photo's own tone (its
    median outside the gaps), so a sepia keeps its brown and a black and white no colour."""
    from scanner.services.ai_edit.framing import keep_tone

    outside = original[mask == 0]
    if not outside.size:
        return filled
    toned = original.copy()
    toned[mask > 0] = np.median(outside.reshape(-1, 3), axis=0).astype(np.uint8)
    return keep_tone(toned, filled)


TILE = 256  # each corner goes into a quarter of LaMa's 512 px input, at its own resolution


def _fill_with_lama(image, mask, inpaint):
    """The four corners in one LaMa run: a 512 px mosaic with each corner of the photo in
    the same corner of the mosaic (their gaps far from the seams), at native resolution.
    Gaps elsewhere (strips along the middle of a side) are filled as damage."""
    from scanner.services import restore_ai

    height, width = image.shape[:2]
    side = min(TILE, height // 2, width // 2)
    result = image.copy()
    rest = mask.copy()
    if side >= 16:
        spots = {
            (0, 0): (0, 0),
            (0, width - side): (0, side),
            (height - side, 0): (side, 0),
            (height - side, width - side): (side, side),
        }
        mosaic = np.zeros((2 * side, 2 * side, 3), np.uint8)
        holes = np.zeros((2 * side, 2 * side), np.uint8)
        for (y, x), (my, mx) in spots.items():
            mosaic[my : my + side, mx : mx + side] = image[y : y + side, x : x + side]
            holes[my : my + side, mx : mx + side] = mask[y : y + side, x : x + side]
            rest[y : y + side, x : x + side] = 0
        if holes.any():
            size = (restore_ai.LAMA_SIDE, restore_ai.LAMA_SIDE)
            filled = inpaint(
                cv2.resize(mosaic, size, interpolation=cv2.INTER_AREA),
                cv2.resize(holes, size, interpolation=cv2.INTER_NEAREST),
            )
            filled = cv2.resize(filled, (2 * side, 2 * side), interpolation=cv2.INTER_CUBIC)
            for (y, x), (my, mx) in spots.items():
                tile_mask = holes[my : my + side, mx : mx + side]
                if not tile_mask.any():
                    continue
                alpha = restore_ai._soft(tile_mask)
                tile = result[y : y + side, x : x + side]
                new = filled[my : my + side, mx : mx + side]
                result[y : y + side, x : x + side] = (
                    (new * alpha + tile * (1 - alpha)).round().astype(np.uint8)
                )
    if rest.any():
        result, _info = restore_ai.fill_damage(result, rest, inpaint)
    return result


def touches_face(mask, faces):
    """Does the (dilated) mask reach a face box (x, y, w, h) grown by FACE_MARGIN?"""
    height, width = mask.shape[:2]
    for x, y, w, h in faces:
        dx, dy = w * FACE_MARGIN, h * FACE_MARGIN
        x0, y0 = max(0, int(x - dx)), max(0, int(y - dy))
        x1, y1 = min(width, int(math.ceil(x + w + dx))), min(height, int(math.ceil(y + h + dy)))
        if x1 > x0 and y1 > y0 and mask[y0:y1, x0:x1].any():
            return True
    return False


def fill(crop, gaps, faces=(), filler=None, monochrome=False):
    """(filled image, info): the gaps (dilated DILATE px) filled; `info` has `filled_with`
    («lama» or «telea») and `face` (the fill reaches a face). Nothing outside the dilated
    mask changes."""
    from scanner.services import restore_ai

    mask = gaps.mask
    if not mask.any():
        return crop, {"filled_with": None, "face": False}
    size = 2 * DILATE + 1
    mask = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size)))
    own = filler is None
    filler = filler or Filler()
    try:
        inpaint, name = filler.get()
        if inpaint is not None:
            result = _fill_with_lama(crop, mask, inpaint)
        else:
            result = cv2.inpaint(crop, mask, 5, cv2.INPAINT_TELEA)
    finally:
        if own:
            filler.__exit__(None, None, None)
    # Only the mask changes (LaMa's soft edge is inside the dilation).
    keep = cv2.dilate(mask, np.ones((2 * restore_ai.FEATHER + 1,) * 2, np.uint8)) == 0
    result[keep] = crop[keep]
    if monochrome:
        result = _keep_tone(crop, result, mask)
        result[keep] = crop[keep]
    return result, {"filled_with": name, "face": touches_face(mask, faces)}


# ---------------------------------------------------------------------------
# «Recortar» mode
# ---------------------------------------------------------------------------


def clear_inset(mask):
    """The smallest inset (px, the same on every side: the crop stays centred) that leaves
    every gap out."""
    if not mask.any():
        return 0
    height, width = mask.shape[:2]
    low, high = 0, (min(height, width) - 1) // 2
    while low < high:
        middle = (low + high) // 2
        if mask[middle : height - middle, middle : width - middle].any():
            low = middle + 1
        else:
            high = middle
    return low


# ---------------------------------------------------------------------------
# A crop, from its rectangle to the photo
# ---------------------------------------------------------------------------


@dataclass
class Treated:
    """A photo's image with its gaps dealt with: `image` (unturned, inset trimmed),
    `shrink` (px less on each side, «Recortar» mode), `corners` (for Photo.corners) and
    the review `reasons` it adds."""

    image: np.ndarray
    corners: dict
    reasons: list = field(default_factory=list)
    shrink: int = 0
    gaps: Gaps | None = None


def treat(raw, margin, lid, mode=FILL, filler=None, detect=None, image=None):
    """Deal with the lid inside a crop. `raw`: the crop before the inset; `image`: the crop
    after it (`raw` trimmed by `margin` when not given); `detect(image)` → face boxes.
    Fill mode fills the gaps; crop mode shrinks the crop just enough to leave them out
    (`shrink`, which the caller takes off the crop's rectangle)."""
    from scanner.services import color

    if image is None:
        m = int(round(margin))
        height, width = raw.shape[:2]
        image = raw[m : height - m, m : width - m] if m else raw
    gaps = find_gaps(raw, lid)
    trimmed = gaps.trimmed(margin, (image.shape[1], image.shape[0]))
    if not trimmed.any():  # nothing, or only the pixel steps of the edges the inset trims
        return Treated(image=image, corners={}, gaps=trimmed)
    if gaps.large:
        return Treated(
            image, {**gaps.info(), "large": True}, [{"code": "corners_large"}], gaps=trimmed
        )
    if mode == CROP:
        shrink = max(0, clear_inset(gaps.mask) - int(round(margin)))
        if shrink:
            height, width = image.shape[:2]
            image = image[shrink : height - shrink, shrink : width - shrink]
        return Treated(image, {**gaps.info(), "shrink": shrink}, shrink=shrink, gaps=trimmed)
    faces = list(detect(image)) if detect else []
    monochrome = color.classify(image).mode in ("sepia", "tinted", "grayscale")
    filled, info = fill(image, trimmed, faces, filler, monochrome)
    reasons = [{"code": "corners_face"}] if info["face"] else []
    logger.info(
        "event=corners_filled rounded=%s radius=%s area=%.4f with=%s face=%s",
        gaps.rounded,
        round(gaps.radius) if gaps.radius else "-",
        gaps.area,
        info["filled_with"],
        info["face"],
    )
    return Treated(filled, gaps.info(info["filled_with"]), reasons, gaps=trimmed)


def face_boxes(detected):
    return [(f.x, f.y, f.w, f.h) for f in detected]
