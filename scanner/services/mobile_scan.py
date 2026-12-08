"""Scanning a paper print with the phone (docs/spec/mobile-scan.md, «Procesado»).

3 to 5 shots of the same print (the first one centred, the others tilting the phone
towards each corner): the glare moves from shot to shot, so it can be taken out. Each shot
is aligned with the centre one, the print is straightened from its quadrilateral into a
rectangle, the exposures are matched and every pixel is a weighted mean of the shots
without glare there (sharper ones weigh more). Only OpenCV and numpy.
"""

import logging
import time
from dataclasses import dataclass, field

import cv2
import numpy as np
from django.conf import settings

from scanner.services import external_fit, perspective

logger = logging.getLogger("scanner")

SINGLE, PAGE = "mobile_single", "mobile_page"
ANALYSIS_SIDE = 1600
WORK_SIDE = 1000  # glare masks and weights
BLUR_SHARE = 0.5  # a shot sharper than half the best stays
MIN_MATCHES = 25
MIN_INLIER_SHARE = 0.25  # of the good matches
GLARE_MARGIN = 0.04  # lighter than the others' median by this much
EDGE_REACH = 0.08  # the soft edge of a glare spot reaches this share of the side
EDGE_MARGIN = 0.025  # … where it is still this much lighter than the others
WARN_GLARE = 2.0  # % of the photo with glare left: warn
REVIEW_GLARE = 10.0  # % : to review
STRIP = 512  # rows blended at a time (memory)
MEMORY_SHARE = 0.8  # of what is left of MOBILE_SCAN_MAX_MEMORY_MB after the shots
REFINE_REACH = 0.012  # how far (share of the side) a side of the print may move
REFINE_MIN_GRADIENT = 40.0
CLIPPED = 0.96  # V of glare that is in every shot (nearly burnt)
# Finding the print when the editor's detection does not (find_print).
FIND_SIDE = 640
TABLE_BAND = 0.04  # border strip whose median is the table's colour
TABLE_DISTANCE = 16.0  # Lab distance from it that is already the print
GRABCUT_MARGIN = 0.06  # the guide frame, roughly, inside the picture
FIND_MIN_AREA = 0.12
FIND_MAX_AREA = 0.97
FIND_RECT_FILL = 0.9
FIND_MIN_SUPPORT = 20.0  # contrast across the sides below which nothing was found

# Error and warning codes (translated where they are shown).
NO_EDGES = "no_edges"
BLURRY = "blurry"
GLARE_LEFT = "glare_left"


class MobileScanError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass
class Result:
    image: np.ndarray
    shots_used: int
    glare_percent: float = 0.0
    warnings: list = field(default_factory=list)
    seconds: float = 0.0


def read(data):
    """BGR pixels of a shot (EXIF orientation applied, no metadata)."""
    return external_fit.read(data, 200_000_000)


def _small(image, side=ANALYSIS_SIDE):
    scale = min(1.0, side / max(image.shape[:2]))
    if scale >= 1:
        return image, 1.0
    return cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA), scale


def sharpness(image):
    grey = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(grey, cv2.CV_64F).var())


def _scale_matrix(scale):
    return np.diag([scale, scale, 1.0])


def _align(reference, moving, mask):
    """Homography (3×3, reduced coordinates) taking `moving` onto `reference`, or None."""
    orb = cv2.ORB_create(5000)
    ref_grey = cv2.cvtColor(reference, cv2.COLOR_BGR2GRAY)
    mov_grey = cv2.cvtColor(moving, cv2.COLOR_BGR2GRAY)
    ref_points, ref_desc = orb.detectAndCompute(ref_grey, mask)
    mov_points, mov_desc = orb.detectAndCompute(mov_grey, None)
    if ref_desc is None or mov_desc is None:
        return None
    pairs = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(mov_desc, ref_desc, k=2)
    good = [m for m, *rest in pairs if rest and m.distance < 0.75 * rest[0].distance]
    if len(good) < MIN_MATCHES:
        return None
    source = np.float32([mov_points[m.queryIdx].pt for m in good])
    target = np.float32([ref_points[m.trainIdx].pt for m in good])
    matrix, inliers = cv2.findHomography(source, target, cv2.RANSAC, 4.0)
    if matrix is None or inliers is None:
        return None
    count = int(inliers.sum())
    if count < MIN_MATCHES or count < MIN_INLIER_SHARE * len(good):
        return None  # another print, or too different
    # Refine with ECC on the lightness when it fits better (the glare moves between shots,
    # so the correlation is never perfect; it only has to beat the features' estimate).
    target_l, small_scale = _lightness(reference)
    moving_l, _scale = _lightness(moving)
    shrink = _scale_matrix(small_scale)
    small_mask = cv2.resize(mask, target_l.shape[::-1], interpolation=cv2.INTER_NEAREST)
    start = (shrink @ np.linalg.inv(matrix) @ np.linalg.inv(shrink)).astype(np.float32)
    start /= start[2, 2]
    before = _masked_correlation(target_l, moving_l, start, small_mask)
    criteria = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 60, 1e-5)
    try:
        correlation, warp = cv2.findTransformECC(
            target_l, moving_l, start.copy(), cv2.MOTION_HOMOGRAPHY, criteria, small_mask, 5
        )
    except cv2.error:
        correlation, warp = -1.0, start
    if correlation <= before:
        warp = start
    refined = np.linalg.inv(np.linalg.inv(shrink) @ warp @ shrink)
    return refined / refined[2, 2]


def _masked_correlation(target, moving, warp, mask):
    """Correlation of `moving` brought onto `target` by `warp` (target → moving)."""
    height, width = target.shape
    brought = cv2.warpPerspective(
        moving, warp, (width, height), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP
    )
    inside = mask > 0
    a, b = target[inside] - target[inside].mean(), brought[inside] - brought[inside].mean()
    norm = float(np.sqrt((a * a).sum() * (b * b).sum()))
    return float((a * b).sum() / norm) if norm else -1.0


def _lightness(image, side=600):
    grey = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)[..., 0].astype(np.float32) / 255
    scale = min(1.0, side / max(grey.shape))
    if scale < 1:
        grey = cv2.resize(grey, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    return cv2.GaussianBlur(grey, (0, 0), 1.0), scale


def _quad(reference, kind):
    """Corners (TL, TR, BR, BL) of the print in the reference shot (full resolution)."""
    found = find_print(reference)
    if found is not None:
        small, scale = _small(reference)
        return _refine_quad(small, np.float32(found) * scale) / scale
    if kind == PAGE:  # the guide frame: the whole picture
        height, width = reference.shape[:2]
        return np.float32([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]])
    raise MobileScanError(NO_EDGES)


def find_print(image):
    """Corners of the print in a shot, or None. Candidates from the editor's detection
    (edges, Otsu), from the table's colour estimated on the picture's border and from GrabCut
    started at the guide frame; the one whose sides lie on the strongest edges wins (any of
    them alone fails or picks something else on some real tables)."""
    small, scale = _small(image, FIND_SIDE)
    candidates = []
    found = perspective.detect_quad(image)
    if found is not None:
        candidates.append(np.float32(found) * scale)
    for make in (_table_mask, _grabcut_mask):
        quad = _quad_from_mask(make(small))
        if quad is not None:
            candidates.append(quad)
    if not candidates:
        return None
    grey = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32), (0, 0), 1)
    gradients = cv2.Sobel(grey, cv2.CV_32F, 1, 0), cv2.Sobel(grey, cv2.CV_32F, 0, 1)
    scored = [(_edge_support(gradients, quad), index) for index, quad in enumerate(candidates)]
    score, best = max(scored)
    if score < FIND_MIN_SUPPORT:
        return None
    return candidates[best] / scale


def _edge_support(gradients, quad):
    """Mean contrast across the sides of `quad` (its weakest side counts double: a print
    has four edges, a shadow or a wrong blob rarely does)."""
    gx, gy = gradients
    height, width = gx.shape
    sides = []
    for index in range(4):
        start, end = quad[index], quad[(index + 1) % 4]
        along = end - start
        length = float(np.linalg.norm(along))
        if length < 10:
            return 0.0
        normal = np.float32([-along[1], along[0]]) / length
        values = []
        for t in np.linspace(0.05, 0.95, 60):
            x, y = start + along * t
            xi, yi = int(round(x)), int(round(y))
            if 0 <= xi < width and 0 <= yi < height:
                best = 0.0
                for step in (-2, -1, 0, 1, 2):  # the side may be a pixel or two off
                    xs = min(width - 1, max(0, int(round(x + normal[0] * step))))
                    ys = min(height - 1, max(0, int(round(y + normal[1] * step))))
                    best = max(best, abs(gx[ys, xs] * normal[0] + gy[ys, xs] * normal[1]))
                values.append(best)
        sides.append(float(np.median(values)) if values else 0.0)
    return (sum(sides) + min(sides)) / 5


def _table_mask(image):
    """What differs from the table's colour (the median of a strip along the border)."""
    height, width = image.shape[:2]
    lab = cv2.cvtColor(cv2.GaussianBlur(image, (0, 0), 2), cv2.COLOR_BGR2LAB).astype(np.float32)
    band = max(2, int(min(height, width) * TABLE_BAND))
    strip = np.concatenate(
        [
            lab[:band].reshape(-1, 3),
            lab[-band:].reshape(-1, 3),
            lab[:, :band].reshape(-1, 3),
            lab[:, -band:].reshape(-1, 3),
        ]
    )
    table = np.median(strip, axis=0)
    spread = float(np.percentile(np.linalg.norm(strip - table, axis=1), 90))
    distance = np.linalg.norm(lab - table, axis=2)
    mask = (distance > max(TABLE_DISTANCE, spread * 1.5)).astype(np.uint8) * 255
    return _clean(mask)


def _grabcut_mask(image):
    """GrabCut from the guide frame: the print is inside it, the table around."""
    height, width = image.shape[:2]
    rect = (
        int(width * GRABCUT_MARGIN),
        int(height * GRABCUT_MARGIN),
        int(width * (1 - 2 * GRABCUT_MARGIN)),
        int(height * (1 - 2 * GRABCUT_MARGIN)),
    )
    mask = np.zeros((height, width), np.uint8)
    models = np.zeros((1, 65), np.float64), np.zeros((1, 65), np.float64)
    try:
        cv2.grabCut(image, mask, rect, *models, 4, cv2.GC_INIT_WITH_RECT)
    except cv2.error:
        return np.zeros((height, width), np.uint8)
    found = ((mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD)).astype(np.uint8) * 255
    return _clean(found)


def _clean(mask):
    side = max(3, int(min(mask.shape) * 0.015) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (side, side))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel, iterations=2)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    filled = np.zeros_like(mask)
    if contours:
        cv2.drawContours(filled, [max(contours, key=cv2.contourArea)], -1, 255, cv2.FILLED)
    return filled


def _quad_from_mask(mask):
    """The 4 corners of the largest blob if it is a print-like quadrilateral."""
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    contour = max(contours, key=cv2.contourArea)
    area = cv2.contourArea(contour)
    total = mask.shape[0] * mask.shape[1]
    if not FIND_MIN_AREA * total <= area <= FIND_MAX_AREA * total:
        return None
    hull = cv2.convexHull(contour)
    for epsilon in (0.01, 0.02, 0.03, 0.05):
        approx = cv2.approxPolyDP(hull, epsilon * cv2.arcLength(hull, True), True)
        if len(approx) == 4 and cv2.isContourConvex(approx):
            return _order(approx.reshape(4, 2).astype(np.float32))
    # Rounded corners or a ragged edge: the smallest rotated rectangle, if it fits well.
    box = cv2.boxPoints(cv2.minAreaRect(hull)).astype(np.float32)
    if cv2.contourArea(hull) >= FIND_RECT_FILL * cv2.contourArea(box):
        return _order(box)
    return None


def _order(points):
    from scanner.services.cropping import _order_points

    return np.float32(_order_points(points))


def _refine_quad(image, quad):
    """Each side moved onto the strongest edge near it: the detection works on a blurred,
    dilated mask, so its quadrilateral is a few pixels larger than the print (it would
    leave a thin strip of table around the photo)."""
    grey = cv2.GaussianBlur(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32), (0, 0), 1)
    gx, gy = cv2.Sobel(grey, cv2.CV_32F, 1, 0), cv2.Sobel(grey, cv2.CV_32F, 0, 1)
    height, width = grey.shape
    reach = max(3, int(min(height, width) * REFINE_REACH))
    centre = quad.mean(axis=0)
    lines = []
    for index in range(4):
        start, end = quad[index], quad[(index + 1) % 4]
        along = end - start
        length = float(np.linalg.norm(along))
        if length < 10:
            return quad
        normal = np.float32([-along[1], along[0]]) / length
        if np.dot(normal, centre - start) > 0:
            normal = -normal  # pointing out of the print
        found = []
        for t in np.linspace(0.1, 0.9, 40):
            best, best_value = None, 0.0
            for step in range(-reach, reach + 1):
                x, y = start + along * t + normal * step
                xi, yi = int(round(x)), int(round(y))
                if not (0 <= xi < width and 0 <= yi < height):
                    continue
                value = abs(gx[yi, xi] * normal[0] + gy[yi, xi] * normal[1])
                if value > best_value:
                    best, best_value = (x, y), value
            if best is not None and best_value > REFINE_MIN_GRADIENT:
                found.append(best)
        if len(found) < 10:
            lines.append(None)
            continue
        vx, vy, x0, y0 = cv2.fitLine(np.float32(found), cv2.DIST_HUBER, 0, 0.01, 0.01).ravel()
        lines.append((np.float32([x0, y0]), np.float32([vx, vy])))
    if any(line is None for line in lines):
        return quad
    corners = []
    for index in range(4):
        (p1, d1), (p2, d2) = lines[index - 1], lines[index]
        matrix = np.float32([[d1[0], -d2[0]], [d1[1], -d2[1]]])
        if abs(np.linalg.det(matrix)) < 1e-6:
            return quad
        t = np.linalg.solve(matrix, p2 - p1)[0]
        corners.append(p1 + d1 * t)
    corners = np.float32(corners)
    # Only a small correction: anything else means the edges were not found.
    if np.abs(corners - quad).max() > reach * 1.5:
        return quad
    return corners


def _target_size(quad, max_side, shots, count):
    """Size of the straightened print: its sides in the centre shot, at most `max_side`,
    and smaller if the batch would not fit in MOBILE_SCAN_MAX_MEMORY_MB."""
    (tl, tr, br, bl) = quad
    width = max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl)) + 1  # pixels, not distance
    height = max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr)) + 1
    scale = min(1.0, max_side / max(width, height))
    budget = settings.MOBILE_SCAN_MAX_MEMORY_MB * 1024 * 1024 - sum(s.nbytes for s in shots)
    per_pixel = count * 3 + 3 + 4  # the warped shots, the result, a warp's scratch
    pixels = width * height * scale * scale
    if pixels * per_pixel > budget * MEMORY_SHARE:
        scale *= max(0.25, float(np.sqrt(max(budget * MEMORY_SHARE, 1) / (pixels * per_pixel))))
    return max(2, int(round(width * scale))), max(2, int(round(height * scale)))


def _glare(work, others_median):
    """Mask (0–1) of the glare of one shot: its core is very light, nearly colourless and
    lighter than the other shots there (MOBILE_SCAN_GLARE_V / _S); around it, its soft edge
    is whatever is still clearly lighter than the others."""
    hsv = cv2.cvtColor(work, cv2.COLOR_BGR2HSV).astype(np.float32) / 255
    value, saturation = hsv[..., 2], hsv[..., 1]
    core = (
        (value > settings.MOBILE_SCAN_GLARE_V)
        & (saturation < settings.MOBILE_SCAN_GLARE_S)
        & (value > others_median + GLARE_MARGIN)
    ).astype(np.uint8)
    if not core.any():
        return core.astype(np.float32)
    reach = max(5, int(min(work.shape[:2]) * EDGE_REACH) | 1)
    near = cv2.dilate(core, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (reach, reach)))
    edge = (near > 0) & (value > others_median + EDGE_MARGIN)
    glare = (core > 0) | edge
    side = max(3, int(min(work.shape[:2]) * 0.01) | 1)
    glare = cv2.dilate(
        glare.astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (side, side))
    )
    return glare.astype(np.float32)


def fuse(shots, kind=SINGLE):
    """The print, straightened and without glare, from its shots (the first one centred).
    Raises MobileScanError(NO_EDGES) when a loose print cannot be found."""
    started = time.monotonic()
    warnings = []
    smalls = [_small(shot) for shot in shots]
    sharp = [sharpness(small) for small, _scale in smalls]
    best = max(sharp)
    keep = [i for i, value in enumerate(sharp) if value >= BLUR_SHARE * best]
    if len(keep) < 2:
        keep = [int(np.argmax(sharp))]
        warnings.append(BLURRY)
    reference_index = 0 if 0 in keep else keep[0]
    reference = shots[reference_index]
    quad = _quad(reference, kind)
    width, height = _target_size(quad, settings.MOBILE_SCAN_MAX_SIDE, shots, len(keep))
    to_rect = cv2.getPerspectiveTransform(
        quad, np.float32([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]])
    )
    ref_small, ref_scale = smalls[reference_index]
    mask = np.zeros(ref_small.shape[:2], np.uint8)
    cv2.fillConvexPoly(mask, (quad * ref_scale).astype(np.int32), 255)
    # Each shot onto the reference, then the whole thing into the rectangle.
    homographies = {reference_index: np.eye(3)}
    for index in keep:
        if index == reference_index:
            continue
        small, scale = smalls[index]
        matrix = _align(ref_small, small, mask)
        if matrix is None:
            continue  # another print, or too different: left out
        homographies[index] = (
            np.linalg.inv(_scale_matrix(ref_scale)) @ matrix @ _scale_matrix(scale)
        )
    if len(homographies) < 2 and BLURRY not in warnings:
        warnings.append(BLURRY)
    order = sorted(homographies)
    warped = [
        cv2.warpPerspective(
            shots[i],
            to_rect @ homographies[i],
            (width, height),
            flags=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_REPLICATE,
        )
        for i in order
    ]
    del smalls
    image, glare_percent = _blend(warped)
    if glare_percent > WARN_GLARE and len(warped) > 1:
        warnings.append(GLARE_LEFT)
    return Result(
        image=image,
        shots_used=len(warped),
        glare_percent=round(glare_percent, 2),
        warnings=warnings,
        seconds=round(time.monotonic() - started, 1),
    )


def _blend(warped):
    """(fused image, % of glare left): exposure matched, glare weighted out, sharper
    shots weighing more; the weights are worked out small and smoothed (no seams)."""
    if len(warped) == 1:
        return warped[0], 0.0
    height, width = warped[0].shape[:2]
    works = [_small(image, WORK_SIDE)[0] for image in warped]
    values = np.stack(
        [cv2.cvtColor(w, cv2.COLOR_BGR2HSV)[..., 2].astype(np.float32) / 255 for w in works]
    )
    glares = []
    for index, work in enumerate(works):
        others = np.delete(values, index, axis=0)
        glares.append(_glare(work, np.median(others, axis=0)))
    glares = np.stack(glares)
    # Exposure: a gain per channel against the first shot, where neither has glare.
    reference = works[0].astype(np.float32)
    gains = []
    for index, work in enumerate(works):
        clean = (glares[index] == 0) & (glares[0] == 0)
        if index == 0 or clean.sum() < 100:
            gains.append(np.ones(3, np.float32))
            continue
        mine = work.astype(np.float32)[clean].mean(axis=0) + 1e-3
        theirs = reference[clean].mean(axis=0)
        gains.append(np.clip(theirs / mine, 0.7, 1.4).astype(np.float32))
    # Weights: no glare, and local sharpness.
    weights = []
    for index, work in enumerate(works):
        grey = cv2.cvtColor(work, cv2.COLOR_BGR2GRAY).astype(np.float32)
        detail = cv2.GaussianBlur(np.abs(cv2.Laplacian(grey, cv2.CV_32F)), (0, 0), 8)
        weight = (1 - glares[index]) * (0.2 + detail / (detail.mean() + 1e-3))
        weights.append(weight)
    weights = np.stack(weights)
    # Glare in every shot (also where it is burnt in all of them alike, which the
    # comparison between shots cannot see): the darkest one, and it is counted as left.
    hsv = [cv2.cvtColor(w, cv2.COLOR_BGR2HSV).astype(np.float32) / 255 for w in works]
    burnt = np.stack(
        [
            (h[..., 2] > max(CLIPPED, settings.MOBILE_SCAN_GLARE_V))
            & (h[..., 1] < settings.MOBILE_SCAN_GLARE_S)
            for h in hsv
        ]
    ).all(axis=0)
    del hsv
    everywhere = (glares.min(axis=0) > 0) | burnt
    if everywhere.any():
        darkest = np.argmin(values, axis=0)
        for index in range(len(works)):
            weights[index][everywhere] = (darkest[everywhere] == index).astype(np.float32)
    glare_percent = 100 * float(everywhere.mean())
    sigma = max(2.0, WORK_SIDE / 150)
    weights = np.stack([cv2.GaussianBlur(w, (0, 0), sigma) for w in weights])
    weights /= weights.sum(axis=0, keepdims=True) + 1e-6
    out = np.zeros((height, width, 3), np.uint8)
    small_height, small_width = weights.shape[1:]
    fx, fy = small_width / width, small_height / height
    for top in range(0, height, STRIP):
        rows = slice(top, min(height, top + STRIP))
        count = rows.stop - rows.start
        # The weights of these rows only, scaled up from the small map (memory).
        to_small = np.float32([[fx, 0, 0.5 * fx - 0.5], [0, fy, (top + 0.5) * fy - 0.5]])
        total = np.zeros((count, width, 3), np.float32)
        for image, weight, gain in zip(warped, weights, gains, strict=True):
            strip = cv2.warpAffine(
                weight,
                to_small,
                (width, count),
                flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                borderMode=cv2.BORDER_REPLICATE,
            )
            total += image[rows].astype(np.float32) * gain * strip[..., np.newaxis]
        out[rows] = np.clip(total, 0, 255).round().astype(np.uint8)
    return out, glare_percent


def encode(image, quality=95):
    ok, data = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise ValueError("cannot encode")
    return data.tobytes()


def fuse_files(paths, kind):
    """fuse() of shot files, in order."""
    shots = [read(path.read_bytes()) for path in paths]
    return fuse(shots, kind)


def warning_text(code):
    """What a warning or error code means for the collaborator (docs/spec/mobile-scan.md,
    «Errores y avisos»)."""
    from django.utils.translation import gettext

    texts = {
        NO_EDGES: gettext(
            "No encuentro los bordes de la foto. Ponla sobre una superficie oscura y vuelve "
            "a intentarlo."
        ),
        BLURRY: gettext(
            "Casi todas las tomas han salido movidas: se ha usado la mejor, sin quitar brillos."
        ),
        GLARE_LEFT: gettext(
            "Queda algo de brillo que no se ha podido quitar. Prueba con la luz de lado."
        ),
    }
    return texts.get(code, gettext("No se han podido unir las tomas. Vuelve a intentarlo."))
