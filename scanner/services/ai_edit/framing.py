"""Framing for the image-editing provider (docs/spec/ai-editing-gemini.md, «Encuadre»).

The provider works with fixed aspect ratios and its own resolutions, but a version must
have exactly the dimensions of the original. So the photo is padded to the nearest ratio
with a neutral grey, reduced and sent as a JPEG without metadata; the answer is cut back
to the photo's rectangle, scaled to the original size and aligned with it (ECC on the
reduced lightness), in case the model moved, turned or reframed it.
"""

import math
from dataclasses import dataclass

import cv2
import numpy as np

RATIOS = ("1:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9", "21:9")
SEND_SIDE = 2048
JPEG_QUALITY = 92
PAD_GREY = 128
ALIGN_SIDE = 512


class AlignmentFailed(Exception):
    """The answer cannot be aligned with the original: the model changed the framing."""

    def __init__(self, correlation):
        super().__init__(f"correlation {correlation:.2f}")
        self.correlation = correlation


def _value(ratio):
    width, height = (int(part) for part in ratio.split(":"))
    return width / height


def closest_ratio(width, height):
    """The admitted ratio nearest to width / height (in log scale: 2:1 and 1:2 are as far
    from 1:1)."""
    target = math.log(width / height)
    return min(RATIOS, key=lambda ratio: abs(math.log(_value(ratio)) - target))


@dataclass
class Framed:
    jpeg: bytes  # what is sent
    aspect_ratio: str
    size: tuple  # (width, height) of what is sent
    rect: tuple  # (x, y, w, h) of the photo inside it
    original: tuple  # (width, height) of the original


def pad(image, ratio):
    """(padded image, (x, y, w, h) of the photo in it): centred on neutral grey."""
    height, width = image.shape[:2]
    target = _value(ratio)
    if width / height < target:
        new_w, new_h = max(width, round(height * target)), height
    else:
        new_w, new_h = width, max(height, round(width / target))
    left, top = (new_w - width) // 2, (new_h - height) // 2
    padded = cv2.copyMakeBorder(
        image,
        top,
        new_h - height - top,
        left,
        new_w - width - left,
        cv2.BORDER_CONSTANT,
        value=(PAD_GREY, PAD_GREY, PAD_GREY),
    )
    return padded, (left, top, width, height)


def encode_jpeg(image, quality=JPEG_QUALITY):
    """A plain JPEG: OpenCV writes no EXIF, XMP nor IPTC (only the JFIF header)."""
    ok, data = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise ValueError("cannot encode the image")
    return data.tobytes()


def prepare(image, side=SEND_SIDE):
    """The photo framed for the provider."""
    height, width = image.shape[:2]
    ratio = closest_ratio(width, height)
    padded, (x, y, w, h) = pad(image, ratio)
    scale = min(1.0, side / max(padded.shape[:2]))
    if scale < 1:
        padded = cv2.resize(padded, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    rect = (x * scale, y * scale, w * scale, h * scale)
    size = (padded.shape[1], padded.shape[0])
    return Framed(encode_jpeg(padded), ratio, size, rect, (width, height))


def decode(data):
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("the provider's image cannot be read")
    return image


def back(answer, framed):
    """The answer cut back to the photo and scaled to the original's exact size."""
    sent_w, sent_h = framed.size
    height, width = answer.shape[:2]
    sx, sy = width / sent_w, height / sent_h
    x, y, w, h = framed.rect
    x0, y0 = int(round(x * sx)), int(round(y * sy))
    x1, y1 = int(round((x + w) * sx)), int(round((y + h) * sy))
    crop = answer[max(0, y0) : max(y0 + 1, y1), max(0, x0) : max(x0 + 1, x1)]
    return cv2.resize(crop, framed.original, interpolation=cv2.INTER_AREA)


def _lightness(image, side=ALIGN_SIDE):
    grey = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)[..., 0].astype(np.float32) / 255
    scale = min(1.0, side / max(grey.shape))
    if scale < 1:
        grey = cv2.resize(grey, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    return cv2.GaussianBlur(grey, (0, 0), 1.0), scale


def align(reference, candidate, minimum):
    """(candidate aligned with the reference, correlation). An affine correction found by
    ECC on the reduced lightness; AlignmentFailed when the correlation is under `minimum`
    (the model reframed the photo)."""
    target, scale = _lightness(reference)
    moving, _scale = _lightness(candidate)
    warp = np.eye(2, 3, dtype=np.float32)
    criteria = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 100, 1e-5)
    try:
        correlation, warp = cv2.findTransformECC(
            target, moving, warp, cv2.MOTION_AFFINE, criteria, None, 5
        )
    except cv2.error:
        correlation = _correlation(target, moving)
        warp = np.eye(2, 3, dtype=np.float32)
    if not np.isfinite(correlation) or correlation < minimum:
        raise AlignmentFailed(float(correlation) if np.isfinite(correlation) else -1.0)
    full = warp.copy()
    full[:, 2] /= scale
    height, width = reference.shape[:2]
    aligned = cv2.warpAffine(
        candidate,
        full,
        (width, height),
        flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
        borderMode=cv2.BORDER_REPLICATE,
    )
    return aligned, float(correlation)


def _correlation(a, b):
    a, b = a - a.mean(), b - b.mean()
    norm = float(np.sqrt((a * a).sum() * (b * b).sum()))
    return float((a * b).sum() / norm) if norm else -1.0


def only_color(base, colored):
    """«Solo color»: the lightness of `base` (the original or the restored version) with
    the a and b of the provider's answer. No face nor detail can change, only the colour."""
    lab = cv2.cvtColor(base, cv2.COLOR_BGR2LAB)
    lab[..., 1:] = cv2.cvtColor(colored, cv2.COLOR_BGR2LAB)[..., 1:]
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


def keep_tone(original, restored):
    """A restored monochrome photo stays monochrome: the restored lightness with the tone
    (a and b) of the original, so a sepia keeps its brown."""
    lab = cv2.cvtColor(original, cv2.COLOR_BGR2LAB)
    lab[..., 0] = cv2.cvtColor(restored, cv2.COLOR_BGR2LAB)[..., 0]
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


DAMAGE_GROW_PX = 3  # the damage mask is widened this much…
DAMAGE_SOFT_PX = 2  # …and its edge softened this much, so a patch blends in


def faithful(original, aligned, damage_mask, sigma_percent=1.5):
    """«Fiel» (docs/spec/ai-editing-gemini.md): (result, percent of the photo patched).

    The detail is always the original's: from the answer (aligned, same size) only the
    low frequencies are taken (contrast, fading, colour casts), as the difference of two
    wide Gaussian blurs in Lab (sigma: `sigma_percent` of the longest side). Inside the
    damage mask (dust and scratches of the original), the whole answer, to cover them.
    So the model cannot invent faces, glasses nor objects outside the damage."""
    height, width = original.shape[:2]
    sigma = max(1.0, sigma_percent / 100 * max(height, width))
    source = cv2.cvtColor(original, cv2.COLOR_BGR2LAB).astype(np.float32)
    answer = cv2.cvtColor(aligned, cv2.COLOR_BGR2LAB).astype(np.float32)
    low_source = cv2.GaussianBlur(source, (0, 0), sigma)
    low_answer = cv2.GaussianBlur(answer, (0, 0), sigma)
    result = source + (low_answer - low_source)
    mask = (np.asarray(damage_mask) > 0).astype(np.uint8)
    patched = 0.0
    if mask.any():
        grow = cv2.getStructuringElement(
            cv2.MORPH_ELLIPSE, (2 * DAMAGE_GROW_PX + 1, 2 * DAMAGE_GROW_PX + 1)
        )
        mask = cv2.dilate(mask, grow)
        patched = float(mask.mean() * 100)
        alpha = cv2.GaussianBlur(mask.astype(np.float32), (0, 0), DAMAGE_SOFT_PX)
        alpha = np.maximum(alpha, mask.astype(np.float32))[..., None]  # full inside the mark
        result = result * (1 - alpha) + answer * alpha
    result = np.clip(np.rint(result), 0, 255).astype(np.uint8)
    return cv2.cvtColor(result, cv2.COLOR_LAB2BGR), round(patched, 1)
