"""The lid left inside a crop: rounded corners and edge strips (docs/spec/rounded-corners.md).

The crop of a print is its smallest enclosing rectangle, so the corners of a print with
rounded corners leave background inside it: the white of the lid, or the grey or black
shadow where the print does not touch the glass, and the print's own edge (its shadow and
its white border) along the curve. A rounded corner is a quarter circle tangent to both
sides of the crop, so `fit_corner` finds its radius by the edge along that arc, whatever
the colour behind; everything outside the arc, plus a band inwards that takes the edge,
is a gap. Strips along the sides and broken corners are still found by the lid's colour.
`fill` paints the gaps with the local AI (LaMa); without it the photo is kept as it is,
«pending», and filled at night. In «Recortar» mode the crop shrinks instead, side by side,
just enough to leave the gaps out; «Dejar» leaves them. Only photos with rounded corners
are treated: square ones are cut exactly as the box (fix-recrop-corner-shrink.md).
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

VERSION = 2
DELTA_E = 6.0  # a region touching the edge is lid only if its colour is this close to it
ROUNDED_TOLERANCE = 0.35  # the run along each edge of a rounded corner, around its radius
STRIP_RATIO = 0.01  # an edge strip is at most this share of its side thick (on average)
FACE_MARGIN = 0.10  # a face box grown by this on each side, for «corners_face»

# Corners by their arc (fix-rounded-corners-quality.md, 1).
WINDOW_RATIO = 0.15  # the corner's square window, of this share of the short side
ARC_POINTS = 64
ARC_CONTRAST = 2.5  # the arc's edge strength against the window's median gradient
RADIUS_RANGE = (0.01, 0.12)  # an accepted radius, as a share of the short side
MIN_RADIUS = 4
COHERENCE = 0.35  # a corner this far from the others' median radius is fitted again
ARC_SIDE_STEP = 0.2  # px out of and into the arc, per px of radius, to compare colours
ARC_SIDE_DELTA = 8.0  # ΔE between both sides of a real arc (background | photo)
ARC_STRIP_MARGIN = 2  # px the arc goes deeper on the diagonal than the side strips
# The band inwards from the arc (and along a side) that takes the print's edge.
BAND_MIN, BAND_RATIO = 6, 0.006
EDGE_DIFF = 18.0  # grey levels between a side's outer band and the next: an edge or shadow
EDGE_SEGMENT = 48  # sides are compared in pieces of this length
STRIP_GROW = 3  # px around a straight strip also filled: no light line at its edge
SHADOW_L, SHADOW_SATURATION = 35, 60  # dark, colourless shadow joined to a broken corner

FILL, CROP, KEEP = "fill", "crop", "keep"
NOTICE_TOO_MUCH = "crop_too_much"  # in Photo.corners["notice"]: «Recortar» fell back to keep
ROUNDED, STRIP, OTHER, EDGE = "rounded", "strip", "other", "edge"
CORNER_NAMES = ("tl", "tr", "br", "bl")
LAMA, PENDING = "lama", "pending"


def band_width(shape):
    """b: the band inwards that takes the print's edge, its shadow and its white border."""
    return max(BAND_MIN, int(round(BAND_RATIO * min(shape[:2]))))


@dataclass
class Gaps:
    """The background inside a crop: `mask` (uint8 0/255), the mean radius of the rounded
    corners (None without any), how many (0–4), the gaps' share of the crop, each region
    and the band `b` used."""

    mask: np.ndarray
    radius: float | None = None
    rounded: int = 0
    area: float = 0.0
    regions: list = field(default_factory=list)
    band: int = BAND_MIN

    @property
    def large(self):
        """Too much background to fill: the crop itself is likely wrong (the bands along
        the sides count in the total, not as a region)."""
        return self.area > settings.CORNERS_MAX_AREA or any(
            region["area"] > settings.CORNERS_MAX_REGION
            for region in self.regions
            if region["kind"] != EDGE
        )

    def any(self):
        return bool(self.mask.any())

    def corner_radius(self, corner):
        for region in self.regions:
            if region.get("corner") == corner and region.get("radius"):
                return region["radius"]
        return None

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
        return Gaps(mask, self.radius, self.rounded, self.area, self.regions, self.band)

    def info(self, filled_with=None):
        """What `Photo.corners` keeps; empty without gaps."""
        if not self.regions:
            return {}
        info = {
            "radius": round(self.radius) if self.radius else None,
            "rounded": self.rounded,
            "area": round(self.area, 4),
            "filled_with": filled_with,
            "version": VERSION,
        }
        if filled_with == PENDING:
            info["pending"] = True
        return info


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
    the corner it is in."""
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
            return ROUNDED, touched[0]
    horizontal = w >= h
    on_side = (y == 0 or y + h == height) if horizontal else (x == 0 or x + w == width)
    length, side = (w, width) if horizontal else (h, height)
    if on_side and area / max(length, 1) <= STRIP_RATIO * side:
        return STRIP, None
    return OTHER, touched[0] if len(touched) == 1 else None


# ---------------------------------------------------------------------------
# Corners by their arc
# ---------------------------------------------------------------------------


def _to_top_left(array, corner):
    """`array` flipped so that `corner` is its top left (the same call flips it back)."""
    if corner == "tr":
        return array[:, ::-1]
    if corner == "br":
        return array[::-1, ::-1]
    if corner == "bl":
        return array[::-1, :]
    return array


def _window(image, corner, side):
    height, width = image.shape[:2]
    ys = slice(0, side) if corner in ("tl", "tr") else slice(height - side, height)
    xs = slice(0, side) if corner in ("tl", "bl") else slice(width - side, width)
    return ys, xs


_ANGLES = np.linspace(0, math.pi / 2, ARC_POINTS)
_COS, _SIN = np.cos(_ANGLES), np.sin(_ANGLES)


def _gradient(window):
    gray = cv2.cvtColor(window, cv2.COLOR_BGR2GRAY) if window.ndim == 3 else window
    gray = cv2.GaussianBlur(gray.astype(np.float32), (5, 5), 0)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    return cv2.magnitude(gx, gy)


def _arc_strength(gradient, radius):
    """Median edge strength along the quarter circle of `radius` tangent to the top and
    left sides (centre at radius, radius)."""
    side = gradient.shape[0]
    xs = np.clip(np.rint(radius - radius * _COS).astype(int), 0, side - 1)
    ys = np.clip(np.rint(radius - radius * _SIN).astype(int), 0, side - 1)
    return float(np.median(gradient[ys, xs]))


_MID = np.radians(np.linspace(30, 60, 16))  # the middle of the arc, far from both sides


def _sides_differ(lab, radius):
    """Is this a real arc? What lies just outside it (towards the corner) is of another
    colour than what lies just inside, along its middle, and it goes deeper than the
    straight strips along the sides. A square corner with a thin line of lid along its
    sides has a strong gradient where a small arc would run."""
    side = lab.shape[0]
    step = max(2.0, ARC_SIDE_STEP * radius)

    def sample(distance):
        """Median colour at `distance` from the arc's centre, only where that is inside the
        crop (never pulled onto its edge), or None where hardly any point is."""
        xs = np.rint(radius - distance * np.cos(_MID)).astype(int)
        ys = np.rint(radius - distance * np.sin(_MID)).astype(int)
        inside = (xs >= 0) & (ys >= 0) & (xs < side) & (ys < side)
        if inside.sum() < len(_MID) // 2:
            return None
        return np.median(lab[ys[inside], xs[inside]], axis=0)

    outer, inner = sample(radius + step), sample(radius - step)
    if outer is None or inner is None:
        return False
    if float(np.linalg.norm(outer - inner)) <= ARC_SIDE_DELTA:
        return False
    # The arc must reach deeper along the diagonal than the straight strips of background
    # along both sides (a slightly loose crop), measured away from the corner.
    corner = lab[0, 0]

    def strip(line):
        alike = np.linalg.norm(line - corner, axis=1) <= ARC_SIDE_DELTA
        return int(np.argmin(alike)) if not alike.all() else len(line)

    widest = max(strip(lab[:, side - 1]), strip(lab[side - 1, :]))
    return radius * (1 - math.cos(math.pi / 4)) >= widest + ARC_STRIP_MARGIN


def fit_corner(crop, corner, low=None, high=None):
    """(radius, score) of the rounded `corner` of a crop, or None for a square corner:
    the radius whose arc has the strongest edge, if it stands out (ARC_CONTRAST times the
    window's median gradient) and is within RADIUS_RANGE of the short side. `low`/`high`
    narrow the search (the coherence pass)."""
    height, width = crop.shape[:2]
    short = min(height, width)
    side = max(8, int(round(WINDOW_RATIO * short)))
    ys, xs = _window(crop, corner, side)
    gradient = np.ascontiguousarray(_to_top_left(_gradient(crop[ys, xs]), corner))
    lowest = max(MIN_RADIUS, RADIUS_RANGE[0] * short, low or 0)
    highest = min(side - 1, RADIUS_RANGE[1] * short, high or side)
    if highest < lowest:
        return None
    best, strength = None, -1.0
    for radius in range(int(math.floor(lowest)), int(math.ceil(highest)) + 1):
        value = _arc_strength(gradient, radius)
        if value > strength:
            best, strength = radius, value
    baseline = max(float(np.median(gradient)), 1.0)
    score = strength / baseline
    if best is None or score < ARC_CONTRAST or not lowest <= best <= highest:
        return None
    lab = np.ascontiguousarray(_to_top_left(_lab(cv2.medianBlur(crop[ys, xs], 3)), corner))
    if not _sides_differ(lab, best):
        return None
    return float(best), round(score, 2)


def fit_corners(crop):
    """{corner: (radius, score)} of the rounded corners, coherent with each other: with 3
    or 4, one more than COHERENCE away from the others' median is fitted again within that
    range, and left out if it still does not fit (a broken corner)."""
    fits = {}
    for corner in CORNER_NAMES:
        found = fit_corner(crop, corner)
        if found:
            fits[corner] = found
    if len(fits) >= 3:
        for corner in list(fits):
            others = [r for name, (r, _s) in fits.items() if name != corner]
            median = float(np.median(others))
            if abs(fits[corner][0] - median) <= COHERENCE * median:
                continue
            again = fit_corner(
                crop, corner, low=median * (1 - COHERENCE), high=median * (1 + COHERENCE)
            )
            if again:
                fits[corner] = again
            else:
                del fits[corner]
    return fits


def corner_mask(shape, corner, radius, band):
    """The gap of a rounded corner: outside its arc within the r × r square of the corner,
    plus the band of `band` px inwards from the arc (the print's edge and its shadow)."""
    height, width = shape[:2]
    mask = np.zeros((height, width), np.uint8)
    size = min(int(math.ceil(radius)) + 1, height, width)
    yy, xx = np.mgrid[0:size, 0:size]
    distance = np.hypot(xx - radius, yy - radius)
    quarter = ((distance > radius - band) & (xx <= radius) & (yy <= radius)).astype(np.uint8)
    ys, xs = _window(mask, corner, size)
    mask[ys, xs] = _to_top_left(quarter * 255, corner)
    return mask


def _edge_bands(crop, known, band):
    """Bands of `band` px along the sides where the outer band differs clearly from the one
    just inside it (the print's edge or its shadow), compared in EDGE_SEGMENT pieces and
    without the pixels already `known` as gaps."""
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY).astype(np.float32)
    height, width = gray.shape
    mask = np.zeros((height, width), np.uint8)
    if min(height, width) < 4 * band:
        return mask
    photo = known == 0
    sides = (
        (gray, photo, lambda m: m),  # top
        (gray[::-1], photo[::-1], lambda m: m[::-1]),  # bottom
        (gray.T, photo.T, lambda m: m.T),  # left
        (gray.T[::-1], photo.T[::-1], lambda m: m.T[::-1]),  # right
    )
    for values, keep, view in sides:
        out = view(mask)
        length = values.shape[1]
        for start in range(0, length, EDGE_SEGMENT):
            stop = min(length, start + EDGE_SEGMENT)
            outer, inner = values[:band, start:stop], values[band : 2 * band, start:stop]
            outer_keep, inner_keep = keep[:band, start:stop], keep[band : 2 * band, start:stop]
            if outer_keep.sum() < 4 or inner_keep.sum() < 4:
                continue
            # Medians: a single blended row at the very edge (the lid's rim) is no edge.
            outer_value = float(np.median(outer[outer_keep]))
            if abs(outer_value - float(np.median(inner[inner_keep]))) > EDGE_DIFF:
                out[:band, start:stop] = 255
    return mask


def _shadows(crop, holes):
    """Dark, colourless areas that touch both a gap and the crop's edge (the shadow where
    a broken corner does not touch the glass)."""
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    lightness = cv2.cvtColor(crop, cv2.COLOR_BGR2LAB)[..., 0].astype(np.float32) * 100 / 255
    dark = ((lightness < SHADOW_L) & (hsv[..., 1] < SHADOW_SATURATION)).astype(np.uint8)
    count, labels = cv2.connectedComponents(dark, connectivity=8)
    if count <= 1:
        return np.zeros(holes.shape, np.uint8)
    edge = np.zeros(count, bool)
    for line in (labels[0, :], labels[-1, :], labels[:, 0], labels[:, -1]):
        edge[np.unique(line)] = True
    near = cv2.dilate(holes, np.ones((3, 3), np.uint8)) > 0
    touching = np.zeros(count, bool)
    touching[np.unique(labels[near])] = True
    chosen = edge & touching
    chosen[0] = False
    return np.where(chosen[labels], 255, 0).astype(np.uint8)


def find_gaps(crop, lid):
    """Gaps of a crop before its inset (BGR, unturned).

    - Rounded corners by their arc (`fit_corners`), whatever the colour behind, with the
      band of the print's edge inwards.
    - Strips and broken corners by the lid's colour: the lid-like background connected with
      the edges whose colour is within DELTA_E of the lid's (a white inside the photo never
      touches the edge; a white wall that does is not the lid's colour). Broken corners
      and other gaps are widened by the band, with the dark shadow joined to them; straight
      strips only by STRIP_GROW (their edge band comes from the next step).
    - The band along a side whose outer pixels differ clearly from the ones inside.
    """
    height, width = crop.shape[:2]
    empty = Gaps(np.zeros((height, width), np.uint8))
    if lid is None or crop.ndim != 3 or min(height, width) < 8:
        return empty
    band = band_width(crop.shape)
    total = float(height * width)
    mask = np.zeros((height, width), np.uint8)
    regions = []

    fits = fit_corners(crop)
    for corner, (radius, score) in fits.items():
        region = corner_mask(crop.shape, corner, radius, band)
        mask |= region
        regions.append(
            {
                "kind": ROUNDED,
                "corner": corner,
                "radius": radius,
                "score": score,
                "area": round(float((region > 0).sum()) / total, 5),
            }
        )

    lid_mask = np.zeros((height, width), np.uint8)
    candidate = cropping.lid_like(crop, lid).astype(np.uint8)
    count, labels, stats, _centroids = cv2.connectedComponentsWithStats(candidate, connectivity=8)
    if count > 1:
        edge = np.zeros(count, bool)
        for line in (labels[0, :], labels[-1, :], labels[:, 0], labels[:, -1]):
            edge[np.unique(line)] = True
        edge[0] = False
        lab = _lab(crop)
        reference = np.array(lid.lab, np.float32)
        grow = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * band + 1, 2 * band + 1))
        rim = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * STRIP_GROW + 1,) * 2)
        for label in np.flatnonzero(edge):
            region = labels == label
            mean = lab[region].mean(axis=0)
            if float(np.linalg.norm(mean - reference)) >= DELTA_E:
                continue  # a white wall reaching the edge, not the lid
            lid_mask[region] = 255
            kind, corner = _classify(region, stats[label], (height, width))
            if corner in fits:
                continue  # that corner is already taken by its arc
            holes = cv2.dilate(region.astype(np.uint8) * 255, rim if kind == STRIP else grow)
            if kind != STRIP:
                holes |= _shadows(crop, holes)
            mask |= holes
            entry = {
                "kind": OTHER if kind == ROUNDED else kind,
                "area": round(float((holes > 0).sum()) / total, 5),
            }
            if corner:
                entry["corner"] = corner
            regions.append(entry)

    # Away from what is already a gap (and its blurred rim), so the lid does not count.
    known = cv2.dilate(lid_mask | mask, np.ones((7, 7), np.uint8))
    bands = _edge_bands(crop, known, band) & ~mask
    if bands.any():
        mask |= bands
        regions.append({"kind": EDGE, "area": round(float((bands > 0).sum()) / total, 5)})

    radii = [radius for radius, _score in fits.values()]
    return Gaps(
        mask=mask,
        radius=float(np.mean(radii)) if radii else None,
        rounded=len(radii),
        area=float((mask > 0).mean()),
        regions=regions,
        band=band,
    )


# ---------------------------------------------------------------------------
# Filling
# ---------------------------------------------------------------------------


def lama_available():
    from scanner.services import restore_ai

    return restore_ai.LAMA.available()


def _load_lama(stack):
    """LaMa's inpaint function, loaded in `stack` (released when it closes)."""
    from scanner.services import restore_ai

    runner = stack.enter_context(restore_ai.loaded(restore_ai.LAMA))
    return restore_ai.lama_inpaint(runner)


class Filler:
    """What fills the gaps of a batch of crops: LaMa, loaded the first time it is needed
    and released at the end. Without LaMa nothing is filled (`PENDING`): the photo keeps
    its corners until the nightly job fills them."""

    def __init__(self, inpaint=None, name=LAMA):
        self._name = name if inpaint else None
        self._inpaint = inpaint
        self._stack = ExitStack()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._stack.close()
        return False

    def get(self):
        """(inpaint function or None without LaMa, its name: LAMA or PENDING)."""
        if self._inpaint is None and self._name is None:
            if lama_available():
                self._inpaint, self._name = _load_lama(self._stack), LAMA
            else:
                self._name = PENDING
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


TILE = 256  # each corner goes into a quarter of LaMa's 512 px input
CONTEXT_RADII = 3  # a corner's window is at least this many radii (and TILE) wide
HOLE_SHARE = 0.35  # the gap never takes more of its quarter than this
FEATHER = 3  # the filled pixels fade into the original over this, inside the mask


def corner_side(mask, corner, radius, limit):
    """Side of the window around a corner that goes into the mosaic: max(TILE, 3 · r),
    grown until the gap is at most HOLE_SHARE of it, never more than `limit`."""
    side = min(limit, max(TILE, int(math.ceil(CONTEXT_RADII * (radius or 0)))))
    while side < limit:
        ys, xs = _window(mask, corner, side)
        if float((mask[ys, xs] > 0).mean()) <= HOLE_SHARE:
            break
        side = min(limit, int(side * 1.25) + 1)
    return side


def _neutral(tile, holes, band):
    """The tile with its gap set to the mean colour of the photo just around it: nothing
    of the shadow or the edge leaks into LaMa's context through its soft border."""
    out = tile.copy()
    if not holes.any():
        return out
    size = 2 * max(band, 2) + 1
    ring = (cv2.dilate(holes, np.ones((size, size), np.uint8)) > 0) & (holes == 0)
    source = tile[ring] if ring.any() else tile[holes == 0]
    if source.size:
        out[holes > 0] = source.reshape(-1, 3).mean(axis=0).astype(np.uint8)
    return out


def _inside_soft(holes):
    """0–1 weight: 1 deep in the mask, fading over FEATHER px towards its border, 0 out."""
    distance = cv2.distanceTransform((holes > 0).astype(np.uint8), cv2.DIST_L2, 3)
    return np.clip(distance / FEATHER, 0, 1)[..., np.newaxis]


def _fill_with_lama(image, gaps_mask, inpaint, radii=None, band=BAND_MIN):
    """The four corners in one LaMa run: a 512 px mosaic with each corner of the photo in
    the same corner of the mosaic, each window wide enough for context (corner_side) and
    reduced to its 256 px quarter. Gaps elsewhere (strips along the middle of a side) are
    filled as damage."""
    from scanner.services import restore_ai

    height, width = image.shape[:2]
    limit = min(height // 2, width // 2)
    result = image.copy()
    rest = gaps_mask.copy()
    radii = radii or {}
    if limit >= 16:
        quarters = {"tl": (0, 0), "tr": (0, TILE), "bl": (TILE, 0), "br": (TILE, TILE)}
        mosaic = np.zeros((2 * TILE, 2 * TILE, 3), np.uint8)
        holes = np.zeros((2 * TILE, 2 * TILE), np.uint8)
        windows = {}
        for corner, (my, mx) in quarters.items():
            side = corner_side(gaps_mask, corner, radii.get(corner), limit)
            ys, xs = _window(image, corner, side)
            tile_holes = gaps_mask[ys, xs]
            rest[ys, xs] = 0
            if not tile_holes.any():
                continue
            windows[corner] = (ys, xs, side)
            tile = _neutral(image[ys, xs], tile_holes, band)
            mosaic[my : my + TILE, mx : mx + TILE] = cv2.resize(
                tile, (TILE, TILE), interpolation=cv2.INTER_AREA
            )
            small = cv2.resize(tile_holes, (TILE, TILE), interpolation=cv2.INTER_AREA)
            holes[my : my + TILE, mx : mx + TILE] = np.where(small > 0, 255, 0)
        if windows:
            size = (restore_ai.LAMA_SIDE, restore_ai.LAMA_SIDE)
            filled = inpaint(
                cv2.resize(mosaic, size, interpolation=cv2.INTER_AREA),
                cv2.resize(holes, size, interpolation=cv2.INTER_NEAREST),
            )
            filled = cv2.resize(filled, (2 * TILE, 2 * TILE), interpolation=cv2.INTER_CUBIC)
            for corner, (ys, xs, side) in windows.items():
                my, mx = quarters[corner]
                new = cv2.resize(
                    filled[my : my + TILE, mx : mx + TILE],
                    (side, side),
                    interpolation=cv2.INTER_CUBIC,
                )
                alpha = _inside_soft(gaps_mask[ys, xs])
                tile = result[ys, xs]
                result[ys, xs] = (new * alpha + tile * (1 - alpha)).round().astype(np.uint8)
    if rest.any():
        neutral = _neutral(result, rest, band)
        result, _info = restore_ai.fill_damage(neutral, rest, inpaint)
    return result


def touches_face(mask, faces):
    """Does the mask reach a face box (x, y, w, h) grown by FACE_MARGIN?"""
    height, width = mask.shape[:2]
    for x, y, w, h in faces:
        dx, dy = w * FACE_MARGIN, h * FACE_MARGIN
        x0, y0 = max(0, int(x - dx)), max(0, int(y - dy))
        x1, y1 = min(width, int(math.ceil(x + w + dx))), min(height, int(math.ceil(y + h + dy)))
        if x1 > x0 and y1 > y0 and mask[y0:y1, x0:x1].any():
            return True
    return False


def fill(crop, gaps, faces=(), filler=None, monochrome=False):
    """(image, info): the gaps filled with LaMa; `info` has `filled_with` (LAMA, or PENDING
    when LaMa is not there and nothing changed) and `face` (the fill reaches a face).
    Nothing outside the mask changes."""
    mask = gaps.mask
    if not mask.any():
        return crop, {"filled_with": None, "face": False}
    own = filler is None
    filler = filler or Filler()
    try:
        inpaint, name = filler.get()
        if inpaint is None:
            return crop, {"filled_with": PENDING, "face": False}
        radii = {name_: gaps.corner_radius(name_) for name_ in CORNER_NAMES}
        result = _fill_with_lama(crop, mask, inpaint, radii, gaps.band)
    finally:
        if own:
            filler.__exit__(None, None, None)
    keep = mask == 0
    result[keep] = crop[keep]
    if monochrome:
        result = _keep_tone(crop, result, mask)
        result[keep] = crop[keep]
    return result, {"filled_with": name, "face": touches_face(mask, faces)}


# ---------------------------------------------------------------------------
# «Recortar» mode
# ---------------------------------------------------------------------------

SIDES = ("left", "right", "top", "bottom")
CROP_CAP = 0.04  # «Recortar» never takes more than this share off a side's length


def clear_inset(mask):
    """The smallest inset (px, the same on every side) that leaves every gap out."""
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


def _corner_insets(quadrant):
    """(a, b) for one corner, its quadrant of the mask turned so the corner is at (0, 0):
    `a` px off the vertical side and `b` off the horizontal one leave every gap of the
    quadrant out (each gap pixel has x < a or y < b). Of the pairs that do, the one that
    takes the least (a + b), the most even on a tie: a quarter circle of radius r is left
    out at its diagonal, ≈ 0.29·r on each side; a strip along one side only moves that
    side."""
    gap = quadrant > 0
    if not gap.any():
        return 0, 0
    height, width = gap.shape
    rows = np.arange(height)[:, None]
    deepest = np.where(gap, rows, -1).max(axis=0)  # per column x, the deepest gap's y
    # For a ≥ x, the horizontal side must clear the deepest gap from column a on.
    suffix = np.maximum.accumulate(deepest[::-1])[::-1]
    b = np.append(suffix + 1, 0)  # b(a) for a = 0 … width
    a = np.arange(width + 1)
    cost = a + b
    best = np.flatnonzero(cost == cost.min())
    pick = best[np.argmin(np.abs(a[best] - b[best]))]
    return int(a[pick]), int(b[pick])


def clear_insets(mask):
    """{left, right, top, bottom}: the smallest band on each side that leaves the gaps out
    (fix-recrop-corner-shrink.md, 2). Each corner's quarter of the crop is solved on its
    own (`_corner_insets`) and each side takes the larger of its two corners: a side
    without gaps is not touched, and a rounded corner costs ≈ 0.29·r on each of its two
    sides, not r on one."""
    insets = dict.fromkeys(SIDES, 0)
    if not mask.any():
        return insets
    height, width = mask.shape[:2]
    mid_y, mid_x = height // 2, width // 2
    quadrants = {
        ("left", "top"): mask[:mid_y, :mid_x],
        ("right", "top"): mask[:mid_y, mid_x:][:, ::-1],
        ("right", "bottom"): mask[mid_y:, mid_x:][::-1, ::-1],
        ("left", "bottom"): mask[mid_y:, :mid_x][::-1, :],
    }
    for (vertical, horizontal), quadrant in quadrants.items():
        a, b = _corner_insets(quadrant)
        insets[vertical] = max(insets[vertical], a)
        insets[horizontal] = max(insets[horizontal], b)
    return insets


def too_much(shrink, size):
    """Would «Recortar» take more than CROP_CAP off a side's length? `size`: (w, h)."""
    width, height = size
    return any(
        shrink[side] > CROP_CAP * (width if side in ("left", "right") else height) for side in SIDES
    )


def bed_strip(gaps):
    """Does the box take in a strip of the scan bed (the lid's colour) along a side?"""
    return any(region["kind"] in (STRIP, OTHER) for region in gaps.regions)


# ---------------------------------------------------------------------------
# A crop, from its rectangle to the photo
# ---------------------------------------------------------------------------


@dataclass
class Treated:
    """A photo's image with its gaps dealt with: `image` (unturned, inset trimmed),
    `shrink` ({left, right, top, bottom}: px less on each side, «Recortar» mode),
    `corners` (for Photo.corners), the review `reasons` it adds and the `mode` actually
    used (KEEP when «Recortar» would take too much)."""

    image: np.ndarray
    corners: dict
    reasons: list = field(default_factory=list)
    shrink: dict = field(default_factory=lambda: dict.fromkeys(SIDES, 0))
    gaps: Gaps | None = None
    mode: str | None = None

    @property
    def shrunk(self):
        return any(self.shrink.values())


def crop_shrink(raw, margin, lid):
    """«Recortar» without cutting: (gaps, {left, right, top, bottom} past the inset) of a
    crop before its inset, for the editor's preview."""
    gaps = find_gaps(raw, lid)
    if gaps.rounded == 0:
        return gaps, dict.fromkeys(SIDES, 0)
    m = int(round(margin))
    return gaps, {side: max(0, value - m) for side, value in clear_insets(gaps.mask).items()}


def treat(raw, margin, lid, mode=FILL, filler=None, detect=None, image=None):
    """Deal with the lid inside a crop. `raw`: the crop before the inset; `image`: the crop
    after it (`raw` trimmed by `margin` when not given); `detect(image)` → face boxes.

    Only photos with rounded corners are treated (fix-recrop-corner-shrink.md, 0): with
    square corners the cut is exactly the box, whatever the mode, and edge strips on their
    own never set it off. Fill mode fills the gaps; crop mode shrinks each side just enough
    to leave them out (`shrink`, which the caller takes off the crop's rectangle), unless
    it would take more than CROP_CAP of a side; keep mode leaves them as they are."""
    from scanner.services import color

    if image is None:
        m = int(round(margin))
        height, width = raw.shape[:2]
        image = raw[m : height - m, m : width - m] if m else raw
    gaps = find_gaps(raw, lid)
    trimmed = gaps.trimmed(margin, (image.shape[1], image.shape[0]))
    if gaps.rounded == 0:  # square corners: nothing by itself
        return Treated(image=image, corners={"rounded": 0}, mode=KEEP)
    if not trimmed.any():  # only the pixel steps of the edges the inset trims
        return Treated(image=image, corners={}, gaps=trimmed, mode=mode)
    if gaps.large:
        return Treated(
            image,
            {**gaps.info(), "large": True},
            [{"code": "corners_large"}],
            gaps=trimmed,
            mode=mode,
        )
    if mode == KEEP:
        return Treated(image, gaps.info(), gaps=trimmed, mode=KEEP)
    if mode == CROP:
        m = int(round(margin))
        shrink = {side: max(0, value - m) for side, value in clear_insets(gaps.mask).items()}
        height, width = image.shape[:2]
        if too_much(shrink, (width, height)):
            info = {**gaps.info(), "notice": NOTICE_TOO_MUCH}
            return Treated(image, info, gaps=trimmed, mode=KEEP)
        image = image[
            shrink["top"] : height - shrink["bottom"], shrink["left"] : width - shrink["right"]
        ]
        return Treated(
            image, {**gaps.info(), "shrink": shrink}, shrink=shrink, gaps=trimmed, mode=CROP
        )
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
    return Treated(filled, gaps.info(info["filled_with"]), reasons, gaps=trimmed, mode=FILL)


def face_boxes(detected):
    return [(f.x, f.y, f.w, f.h) for f in detected]
