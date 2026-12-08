"""Fitting an image edited outside PhotoTag onto the original (docs/spec/external-versions.md,
«Procesado»).

AI chats give the photo back at another resolution, with another aspect ratio, with
borders added or slightly cropped. Three starting fits are tried (stretched, with borders,
cropped), each aligned with ECC on the lightness (as framing.align does), and the one with
the best correlation is kept; if ECC converges with none, ORB + RANSAC gives a start that
ECC refines. The result has exactly the original's size; where the edited image does not
reach (a cropped edge), the reference shows through.
"""

from dataclasses import dataclass
from io import BytesIO

import cv2
import numpy as np

from scanner.services.ai_edit import framing

STRETCH, BORDERS, CROPPED, FEATURES = "stretch", "borders", "cropped", "features"
PERFECT = 0.85
FORMATS = ("JPEG", "PNG", "WEBP")
ORB_SIDE = 1024
CRITERIA = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 100, 1e-5)


class NotAnImage(ValueError):
    pass


class TooManyPixels(ValueError):
    pass


def read(data, max_pixels):
    """BGR pixels of an uploaded JPEG, PNG or WebP, turned by its EXIF orientation; nothing
    else of the file (no EXIF, XMP nor GPS) survives."""
    from PIL import Image, ImageOps, UnidentifiedImageError

    try:
        image = Image.open(BytesIO(data))
    except (UnidentifiedImageError, OSError, ValueError):
        raise NotAnImage from None
    if image.format not in FORMATS:
        raise NotAnImage
    if image.width * image.height > max_pixels:
        raise TooManyPixels
    try:
        image = ImageOps.exif_transpose(image).convert("RGB")
        pixels = np.asarray(image)
    except (OSError, ValueError, Image.DecompressionBombError):
        raise NotAnImage from None
    return np.ascontiguousarray(pixels[..., ::-1])


def has_colour(image, chroma=12.0):
    """Does the image have colour of its own (not grey nor a single tone like sepia)?"""
    small = cv2.resize(image, (128, 128), interpolation=cv2.INTER_AREA)
    lab = cv2.cvtColor(small, cv2.COLOR_BGR2LAB).astype(np.float32)
    a, b = lab[..., 1] - 128, lab[..., 2] - 128
    spread = float(np.hypot(a - a.mean(), b - b.mean()).mean())
    return spread > chroma / 2 and float(np.hypot(a, b).mean()) > chroma / 2


@dataclass
class Fit:
    image: np.ndarray  # the upload in the original's frame, exactly its size
    mask: np.ndarray  # 0–1, where the upload reaches
    correlation: float
    fit: str
    correction: float = 0.0  # how far ECC had to move it from the starting fit

    def better_than(self, other):
        """A clearly higher correlation wins; on a tie (ECC can fix the others too), the
        fit that needed the least correction: it is what the AI really did."""
        if other is None:
            return True
        if abs(self.correlation - other.correlation) > 0.01:
            return self.correlation > other.correlation
        return self.correction < other.correction


def _correction(warp, scale):
    """Size of an affine change: of the linear part and of the shift (in reduced pixels,
    over 100, so a few pixels weigh like a 1 % scale)."""
    linear = np.abs(warp[:, :2] - np.eye(2)).sum()
    return float(linear + np.abs(warp[:, 2]).sum() / 100)


def _candidates(upload, size):
    """(name, image of `size`, mask) of each starting fit."""
    width, height = size
    h, w = upload.shape[:2]
    full = np.ones((height, width), np.float32)
    stretched = cv2.resize(upload, (width, height), interpolation=cv2.INTER_AREA)
    yield STRETCH, stretched, full
    target, actual = width / height, w / h
    if abs(target - actual) > 0.005:
        if actual > target:  # wider: borders left and right
            inner = round(h * target)
            left = (w - inner) // 2
            inside = upload[:, left : left + inner]
        else:  # taller: borders above and below
            inner = round(w / target)
            top = (h - inner) // 2
            inside = upload[top : top + inner]
        yield BORDERS, cv2.resize(inside, (width, height), interpolation=cv2.INTER_AREA), full
        # Cropped: the upload is the middle of the photo, at the scale that fits it in.
        scale = min(width / w, height / h)
        new_w, new_h = max(1, round(w * scale)), max(1, round(h * scale))
        inner = cv2.resize(upload, (new_w, new_h), interpolation=cv2.INTER_AREA)
        canvas = np.zeros((height, width, 3), np.uint8)
        mask = np.zeros((height, width), np.float32)
        x, y = (width - new_w) // 2, (height - new_h) // 2
        canvas[y : y + new_h, x : x + new_w] = inner
        mask[y : y + new_h, x : x + new_w] = 1
        yield CROPPED, canvas, mask


def _ecc(reference, candidate, mask, warp=None):
    """(correlation, warp at the reduced scale, scale, converged)."""
    target, scale = framing._lightness(reference)
    moving, _scale = framing._lightness(candidate)
    small_mask = cv2.resize(mask, target.shape[::-1], interpolation=cv2.INTER_NEAREST)
    small_mask = (small_mask > 0.5).astype(np.uint8)
    warp = np.eye(2, 3, dtype=np.float32) if warp is None else warp.astype(np.float32)
    try:
        correlation, warp = cv2.findTransformECC(
            target, moving, warp, cv2.MOTION_AFFINE, CRITERIA, small_mask, 5
        )
        return float(correlation), warp, scale, True
    except cv2.error:
        return framing._correlation(target, moving), warp, scale, False


def _apply(image, warp, scale, size, interpolation=cv2.INTER_LINEAR):
    full = warp.copy()
    full[:, 2] /= scale
    return cv2.warpAffine(
        image,
        full,
        size,
        flags=interpolation | cv2.WARP_INVERSE_MAP,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=0,
    )


def _score(reference, aligned, mask):
    """Correlation of the lightness where the upload reaches."""
    target, _scale = framing._lightness(reference)
    moving, _scale = framing._lightness(aligned)
    small = cv2.resize(mask, target.shape[::-1], interpolation=cv2.INTER_AREA) > 0.95
    if small.sum() < 100:
        return -1.0
    return framing._correlation(target[small], moving[small])


def _features_start(reference, upload):
    """The upload brought into the reference's frame by ORB + RANSAC, or None."""

    def grey(image):
        scale = min(1.0, ORB_SIDE / max(image.shape[:2]))
        small = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        lightness = cv2.cvtColor(small, cv2.COLOR_BGR2LAB)[..., 0]
        return cv2.createCLAHE(2.0, (8, 8)).apply(lightness), scale

    ref_grey, ref_scale = grey(reference)
    up_grey, up_scale = grey(upload)
    orb = cv2.ORB_create(4000)
    ref_points, ref_desc = orb.detectAndCompute(ref_grey, None)
    up_points, up_desc = orb.detectAndCompute(up_grey, None)
    if ref_desc is None or up_desc is None:
        return None
    pairs = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(up_desc, ref_desc, k=2)
    good = [m for m, *rest in pairs if rest and m.distance < 0.75 * rest[0].distance]
    if len(good) < 12:
        return None
    source = np.float32([up_points[m.queryIdx].pt for m in good]) / up_scale
    target = np.float32([ref_points[m.trainIdx].pt for m in good]) / ref_scale
    matrix, inliers = cv2.estimateAffinePartial2D(source, target, method=cv2.RANSAC)
    if matrix is None or inliers is None or int(inliers.sum()) < 10:
        return None
    height, width = reference.shape[:2]
    image = cv2.warpAffine(upload, matrix, (width, height), flags=cv2.INTER_LINEAR)
    mask = cv2.warpAffine(
        np.ones(upload.shape[:2], np.float32), matrix, (width, height), flags=cv2.INTER_NEAREST
    )
    return image, mask


def fit(reference, upload, good=0.6):
    """The upload fitted onto `reference` (same size), with its correlation and the fit
    that won. `good`: below it the features are tried too."""
    height, width = reference.shape[:2]
    size = (width, height)
    best = None
    converged = False
    for name, candidate, mask in _candidates(upload, size):
        _corr, warp, scale, ok = _ecc(reference, candidate, mask)
        converged = converged or ok
        aligned = _apply(candidate, warp, scale, size)
        reach = _apply(mask, warp, scale, size, cv2.INTER_NEAREST)
        candidate_fit = Fit(
            aligned, reach, _score(reference, aligned, reach), name, _correction(warp, scale)
        )
        if candidate_fit.better_than(best):
            best = candidate_fit
    if not converged or best.correlation < good:
        start = _features_start(reference, upload)
        if start is not None:
            candidate, mask = start
            _corr, warp, scale, _ok = _ecc(reference, candidate, mask)
            aligned = _apply(candidate, warp, scale, size)
            reach = _apply(mask, warp, scale, size, cv2.INTER_NEAREST)
            score = _score(reference, aligned, reach)
            if score > best.correlation:
                best = Fit(aligned, reach, score, FEATURES)
    return best


def over(reference, fitted):
    """The fitted upload, with the reference where it does not reach (a cropped edge)."""
    soft = cv2.GaussianBlur(fitted.mask.astype(np.float32), (0, 0), 1.5)[..., np.newaxis]
    soft = np.clip(soft, 0, 1)
    mixed = fitted.image.astype(np.float32) * soft + reference.astype(np.float32) * (1 - soft)
    return mixed.round().astype(np.uint8)
