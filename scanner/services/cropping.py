"""Split an A4 scan into individual photos (spec section 3.2, steps 2-6, and 3.3)."""

from dataclasses import dataclass, field

import cv2
import numpy as np

MAX_ASPECT_RATIO = 4.0
MIN_PHOTOS = 1
MAX_PHOTOS = 6
MAX_OTSU_THRESHOLD = 235
LID_MARGIN = 12  # grey levels below the lid that already count as photo
MIN_TINT = 15  # saturation (0-255) that a colourless lid never reaches
TINT_MARGIN = 10
EDGE_STRIP_RATIO = 0.01  # strips thinner than 1% of the page are not photos


@dataclass
class Crop:
    image: np.ndarray
    center: tuple[float, float]
    size: tuple[float, float]  # (width, height) of the rotated rectangle, before inset
    angle: float  # degrees in (-45, 45], OpenCV rotated-rect convention
    # The warped rectangle before the inset (`image` is a view of it): where the lid left
    # inside the crop is looked for (docs/spec/rounded-corners.md).
    raw: np.ndarray | None = None

    @property
    def rect(self):
        return {
            "cx": round(self.center[0], 1),
            "cy": round(self.center[1], 1),
            "w": round(self.size[0], 1),
            "h": round(self.size[1], 1),
            "angle": round(self.angle, 2),
        }


@dataclass(frozen=True)
class Lid:
    """The scanner lid as measured on one scan: grey level and saturation of its white (what
    `_foreground_mask` takes for background) and its colour in CIELAB (L 0–100)."""

    gray: float
    saturation: float
    lab: tuple[float, float, float] = (100.0, 0.0, 0.0)


@dataclass
class CropResult:
    crops: list[Crop] = field(default_factory=list)
    review_reasons: list[str] = field(default_factory=list)
    lid: Lid | None = None  # scans with the lid (background="lid")

    @property
    def needs_review(self):
        return bool(self.review_reasons)


def normalize_rect(rect):
    """Return ((cx, cy), (w, h), angle) with the angle folded into (-45, 45]."""
    (cx, cy), (w, h), angle = rect
    while angle > 45:
        angle -= 90
        w, h = h, w
    while angle <= -45:
        angle += 90
        w, h = h, w
    return (cx, cy), (w, h), angle


def _foreground_mask(image):
    """Binary mask of everything that does not look like the scanner lid.

    The lid is bright and colourless. Old prints often have cream borders and light areas
    (white clothes, sky) brighter than an Otsu cut, but they are slightly coloured, so the
    background is "as bright as the lid and unsaturated", not just "bright".
    """
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    blurred = cv2.GaussianBlur(gray, (5, 5), 0)
    otsu, mask = cv2.threshold(blurred, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    if otsu > MAX_OTSU_THRESHOLD:
        # Almost empty page: Otsu would split the lid's noise; use a conservative cut.
        _, mask = cv2.threshold(blurred, MAX_OTSU_THRESHOLD, 255, cv2.THRESH_BINARY_INV)

    lid, lid_saturation = _lid_levels(image, blurred)
    cut = min(MAX_OTSU_THRESHOLD, max(otsu, lid - LID_MARGIN))
    mask |= ((blurred < cut) * 255).astype(np.uint8)
    if image.ndim == 3:
        tinted = _saturation(image) > _tint_cut(lid_saturation)
        mask |= (tinted * 255).astype(np.uint8)

    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    k = max(3, int(min(gray.shape) * 0.006) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (k, k))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    # Thin strips (the dark band outside the glass, lid edges) would glue photos that touch
    # the border together: an opening wider than those strips removes them.
    k = max(5, int(min(gray.shape) * EDGE_STRIP_RATIO) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (k, k))
    # Outside the page counts as background, or strips along the edge would survive.
    return cv2.morphologyEx(
        mask, cv2.MORPH_OPEN, kernel, borderType=cv2.BORDER_CONSTANT, borderValue=0
    )


def _saturation(image):
    return cv2.GaussianBlur(cv2.cvtColor(image, cv2.COLOR_BGR2HSV)[:, :, 1], (5, 5), 0)


def _tint_cut(lid_saturation):
    """Saturation above which a pixel is no longer the colourless lid."""
    return max(MIN_TINT, lid_saturation + TINT_MARGIN)


def _lid_levels(image, blurred):
    """(grey level, saturation) of the lid's white: the brightest pixels of the scan."""
    lid = float(np.percentile(blurred, 99))
    if image.ndim != 3:
        return lid, 0.0
    saturation = _saturation(image)
    return lid, float(np.percentile(saturation[blurred >= lid - 2], 50))


LID_SAMPLE = 7  # one background pixel in so many is enough for its median colour


def lid_reference(image, foreground=None):
    """The lid of a scan (Lid): its levels and the colour of the background outside the
    photos (`foreground`: the mask of `_foreground_mask`, worked out if not given)."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    blurred = cv2.GaussianBlur(gray, (5, 5), 0)
    level, saturation = _lid_levels(image, blurred)
    if foreground is None:
        foreground = _foreground_mask(image)
    background = foreground == 0
    lab = (100.0, 0.0, 0.0)
    if image.ndim == 3 and background.any():
        pixels = image[background][::LID_SAMPLE].reshape(-1, 1, 3).astype(np.float32) / 255
        median = np.median(cv2.cvtColor(pixels, cv2.COLOR_BGR2LAB).reshape(-1, 3), axis=0)
        lab = tuple(round(float(v), 2) for v in median)
    return Lid(gray=level, saturation=saturation, lab=lab)


def lid_like(image, lid):
    """Pixels of a crop that look like the lid by the same cut as `_foreground_mask`: as
    bright as the lid and colourless."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    blurred = cv2.GaussianBlur(gray, (5, 5), 0)
    bright = blurred >= min(MAX_OTSU_THRESHOLD, lid.gray - LID_MARGIN)
    if image.ndim != 3:
        return bright
    return bright & (_saturation(image) <= _tint_cut(lid.saturation))


BORDER_SHARE = 0.03  # strip along the page edge whose median is the background colour
BACKGROUND_DISTANCE = 18.0  # Lab distance from it that already counts as photo


def _estimated_background_mask(image):
    """Foreground of an album page photographed with the phone (docs/spec/mobile-scan.md):
    the background (dark, coloured or textured) is not the white scanner lid, so its colour
    is estimated from a strip along the four edges, and whatever is far from it in Lab is a
    photo. The texture is smoothed away first."""
    height, width = image.shape[:2]
    lab = cv2.cvtColor(cv2.GaussianBlur(image, (0, 0), 3), cv2.COLOR_BGR2LAB).astype(np.float32)
    band = max(2, int(round(min(height, width) * BORDER_SHARE)))
    strip = np.concatenate(
        [
            lab[:band].reshape(-1, 3),
            lab[-band:].reshape(-1, 3),
            lab[:, :band].reshape(-1, 3),
            lab[:, -band:].reshape(-1, 3),
        ]
    )
    background = np.median(strip, axis=0)
    distance = np.linalg.norm(lab - background, axis=2)
    # A textured background varies around its colour: never cut below that spread.
    spread = float(np.percentile(np.linalg.norm(strip - background, axis=1), 95))
    mask = ((distance > max(BACKGROUND_DISTANCE, spread * 1.5)) * 255).astype(np.uint8)
    # A thin rim (a sliver of table left by the straightening) would join every photo.
    rim = max(2, int(round(min(height, width) * BORDER_SHARE / 3)))
    mask[:rim], mask[-rim:], mask[:, :rim], mask[:, -rim:] = 0, 0, 0, 0
    k = max(3, int(min(height, width) * 0.006) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (k, k))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    mask = _fill_holes(mask)
    k = max(5, int(min(height, width) * EDGE_STRIP_RATIO * 2) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (k, k))
    return cv2.morphologyEx(
        mask, cv2.MORPH_OPEN, kernel, borderType=cv2.BORDER_CONSTANT, borderValue=0
    )


def _fill_holes(mask):
    """Dark or background-coloured areas inside a photo are still the photo."""
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    filled = np.zeros_like(mask)
    cv2.drawContours(filled, contours, -1, 255, -1)
    return filled


def _order_points(points):
    """Order 4 points as top-left, top-right, bottom-right, bottom-left."""
    points = np.asarray(points, dtype=np.float32)
    s = points.sum(axis=1)
    d = np.diff(points, axis=1).ravel()
    return np.array(
        [points[np.argmin(s)], points[np.argmin(d)], points[np.argmax(s)], points[np.argmax(d)]],
        dtype=np.float32,
    )


def _warp(image, rect):
    (cx, cy), (w, h), angle = rect
    box = cv2.boxPoints(((cx, cy), (w, h), angle))
    src = _order_points(box)
    width, height = int(round(w)), int(round(h))
    dst = np.array([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]], np.float32)
    matrix = cv2.getPerspectiveTransform(src, dst)
    return cv2.warpPerspective(
        image, matrix, (width, height), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE
    )


def _aspect_ratio(rect):
    w, h = rect[1]
    return max(w, h) / min(w, h) if min(w, h) else float("inf")


def _overlaps(rect_a, rect_b):
    kind, _ = cv2.rotatedRectangleIntersection(rect_a, rect_b)
    return kind != cv2.INTERSECT_NONE


# Photos placed edge to edge leave no lid between them and come out as one long blob.
SPLIT_ASPECT = 1.7  # longer than this is unlikely to be a single print
SEAM_MIN_RUN = 0.4  # the seam is a strong edge running unbroken across 40% of the blob
SEAM_CONTRAST = 4.0  # ...and much longer than the typical run of the same blob (texture)
SEAM_GRADIENT = 30  # grey levels per pixel that count as a strong edge
SEAM_WINDOW = 0.06  # a border is at most ~6% of the blob: look that far for its pair
SEAM_SIDE = 1500  # analyse a reduced copy: the seam is a long straight line


def _longest_runs(mask):
    """Longest run of consecutive set pixels in each row, as a share of the row."""
    padded = np.pad(mask, ((0, 0), (1, 1)))
    runs = np.zeros(mask.shape[0])
    for i, row in enumerate(np.diff(padded.astype(np.int8), axis=1)):
        starts, ends = np.flatnonzero(row == 1), np.flatnonzero(row == -1)
        if len(starts):
            runs[i] = (ends - starts).max()
    return runs / mask.shape[1]


def _seam(image, rect):
    """Position (0-1 along the long side) of a straight seam across the blob, or None."""
    warped = _warp(image, rect)
    height, width = warped.shape[:2]
    scale = min(1.0, SEAM_SIDE / max(height, width))
    if scale < 1.0:
        warped = cv2.resize(warped, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(warped, cv2.COLOR_BGR2GRAY) if warped.ndim == 3 else warped
    gray = cv2.GaussianBlur(gray.astype(np.float32), (0, 0), 2)
    if height >= width:  # seam across the rows
        gradient = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    else:  # seam across the columns
        gradient = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3).T
    edges = (np.abs(gradient) > SEAM_GRADIENT).astype(np.uint8)
    edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, np.ones((1, 9), np.uint8))  # tiny gaps
    runs = _longest_runs(edges)
    lo, hi = int(len(runs) * 0.25), int(len(runs) * 0.75)
    if hi <= lo:
        return None
    middle = runs[lo:hi]
    best = int(np.argmax(middle))
    typical = max(float(np.median(middle)), 0.01)
    if middle[best] < SEAM_MIN_RUN or middle[best] < SEAM_CONTRAST * typical:
        return None
    # Bordered prints: the strongest lines are the inner edges of both borders, and the
    # seam lies between them. Take the centre of the strong lines around the best one.
    window = int(len(runs) * SEAM_WINDOW)
    near = np.arange(max(0, best - window), min(len(middle), best + window + 1))
    strong = near[middle[near] >= max(SEAM_MIN_RUN, 0.6 * middle[best])]
    return (lo + (strong.min() + strong.max()) / 2) / len(runs)


def split_at_seams(image, rect, depth=0):
    """Split a too-long blob at straight seams (photos touching each other), recursively."""
    (cx, cy), (w, h), angle = rect
    if depth >= 2 or _aspect_ratio(rect) < SPLIT_ASPECT:
        return [rect]
    t = _seam(image, rect)
    if t is None:
        return [rect]
    vertical = h >= w
    length = h if vertical else w
    gap = 0.004 * length  # skip the seam line itself
    pieces = []
    for start, end in ((0.0, t * length - gap), (t * length + gap, length)):
        offset = (start + end) / 2 - length / 2
        u, v = (0.0, offset) if vertical else (offset, 0.0)
        r = np.radians(angle)
        center = (cx + u * np.cos(r) - v * np.sin(r), cy + u * np.sin(r) + v * np.cos(r))
        size = (w, end - start) if vertical else (end - start, h)
        pieces += split_at_seams(image, (center, size, angle), depth + 1)
    return pieces


def reading_order(rects):
    """Top to bottom, then left to right: photos whose vertical spans mostly overlap share a row."""
    rows = []
    for rect in sorted(rects, key=lambda r: r[0][1]):
        top, bottom = rect[0][1] - rect[1][1] / 2, rect[0][1] + rect[1][1] / 2
        row = rows[-1] if rows else None
        if row and min(bottom, row["bottom"]) - max(top, row["top"]) > 0.5 * min(
            bottom - top, row["bottom"] - row["top"]
        ):
            row["rects"].append(rect)
            row["top"], row["bottom"] = min(top, row["top"]), max(bottom, row["bottom"])
        else:
            rows.append({"top": top, "bottom": bottom, "rects": [rect]})
    return [rect for row in rows for rect in sorted(row["rects"], key=lambda r: r[0][0])]


def split_scan(image, min_area_ratio=0.03, inset=4, background="lid"):
    """Detect the photos in a BGR scan image and return them deskewed and cropped.
    `background="estimate"`: an album page from the phone, whose background colour is
    estimated from its edges instead of being the white lid."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    if background == "estimate" and image.ndim == 3:
        mask = _estimated_background_mask(image)
    else:
        mask = _foreground_mask(image)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    min_area = min_area_ratio * gray.shape[0] * gray.shape[1]
    rects = []
    for contour in contours:
        if cv2.contourArea(contour) < min_area:
            continue
        rects.append(normalize_rect(cv2.minAreaRect(contour)))

    split = [piece for rect in rects for piece in split_at_seams(image, rect)]
    seams_found = len(split) > len(rects)
    rects = reading_order(split)

    result = CropResult()
    if background == "lid":
        result.lid = lid_reference(image, mask)
    if not MIN_PHOTOS <= len(rects) <= MAX_PHOTOS:
        result.review_reasons.append({"code": "photo_count", "count": len(rects)})

    if seams_found:
        result.review_reasons.append({"code": "split"})

    if any(_aspect_ratio(rect) > MAX_ASPECT_RATIO for rect in rects):
        result.review_reasons.append({"code": "aspect_ratio"})

    for i, a in enumerate(rects):
        if any(_overlaps(a, b) for b in rects[i + 1 :]):
            result.review_reasons.append({"code": "overlap"})
            break

    for rect in rects:
        raw = _warp(image, rect)
        warped = raw
        hh, ww = warped.shape[:2]
        if inset and hh > 2 * inset + 1 and ww > 2 * inset + 1:
            warped = warped[inset : hh - inset, inset : ww - inset]
        result.crops.append(
            Crop(image=warped, center=rect[0], size=rect[1], angle=rect[2], raw=raw)
        )
    return result
