"""Face alignment and highlighting for the person styles (docs/videos.md, section 5).

Landmarks are YuNet's 5 points stored in Face.landmarks, in photo pixels and in this
order: eye on the left of the image, eye on the right, nose tip, mouth corner on the
left, mouth corner on the right.
"""

import math
from functools import lru_cache

import cv2
import numpy as np

# Reference 5-point face of ArcFace/SFace (112x112), with both eyes at the same height.
_REFERENCE = np.array(
    [
        (38.2946, 51.5989),
        (73.5318, 51.5989),
        (56.0252, 71.7366),
        (41.5493, 92.3655),
        (70.7299, 92.2041),
    ],
    np.float64,
)
EYE_HEIGHT = 0.38  # eyes at 38 % of the canvas height...
EYE_DISTANCE = 0.28  # ...and 28 % of its width apart (5.1)
MAX_EYE_ROLL_DEGREES = 30.0

# Highlight (5.2): soft ellipse around the face; the rest slightly blurred and darkened.
HIGHLIGHT_DARKEN = 0.25
HIGHLIGHT_BLUR = 0.006  # sigma relative to the canvas width
FILL_BLUR = 0.05  # blur of the area outside the photo, relative to the canvas width


def template(canvas):
    """The 5 points every face is moved to, in canvas pixels."""
    eyes_mid = _REFERENCE[:2].mean(axis=0)
    eye_distance = _REFERENCE[1, 0] - _REFERENCE[0, 0]
    scale = EYE_DISTANCE * canvas.width / eye_distance
    target = np.array([canvas.width / 2, EYE_HEIGHT * canvas.height])
    return (_REFERENCE - eyes_mid) * scale + target


def _points(landmarks):
    points = np.asarray(landmarks, np.float64)
    if points.shape != (5, 2):
        raise ValueError("A face needs 5 landmarks")
    return points


def _eyes_only(points, target):
    """Similarity transform that maps the two eyes exactly (fallback)."""
    src, dst = points[:2], target[:2]
    vs, vd = src[1] - src[0], dst[1] - dst[0]
    scale = np.linalg.norm(vd) / max(np.linalg.norm(vs), 1e-6)
    angle = math.atan2(vd[1], vd[0]) - math.atan2(vs[1], vs[0])
    cos, sin = scale * math.cos(angle), scale * math.sin(angle)
    rotation = np.array([[cos, -sin], [sin, cos]])
    offset = dst[0] - rotation @ src[0]
    return np.hstack([rotation, offset[:, None]])


def alignment(landmarks, canvas):
    """2x3 similarity matrix (rotation, scale, translation) from photo to canvas."""
    points, target = _points(landmarks), template(canvas)
    matrix, _ = cv2.estimateAffinePartial2D(points, target, method=cv2.LMEDS)
    if matrix is None or not np.isfinite(matrix).all():
        matrix = _eyes_only(points, target)
    return matrix


def transform(points, matrix):
    points = np.asarray(points, np.float64)
    return points @ matrix[:, :2].T + matrix[:, 2]


def eye_roll(landmarks, canvas):
    """Angle in degrees of the eye line once aligned (0 = level). Big = odd pose."""
    eyes = transform(_points(landmarks)[:2], alignment(landmarks, canvas))
    dx, dy = eyes[1] - eyes[0]
    return abs(math.degrees(math.atan2(dy, dx)))


def asymmetry(landmarks):
    """|d(left eye, nose) - d(right eye, nose)| / max: 0 frontal, grows when turned."""
    points = _points(landmarks)
    left = np.linalg.norm(points[0] - points[2])
    right = np.linalg.norm(points[1] - points[2])
    longest = max(left, right)
    return abs(left - right) / longest if longest else 1.0


def align(image, landmarks, canvas, matrix=None):
    """The whole photo moved so the face sits on the template.

    Areas outside the photo are filled with a blurred copy of the photo itself (the
    same transform with mirrored borders), never with black.
    """
    if matrix is None:
        matrix = alignment(landmarks, canvas)
    size = canvas.size
    frame = cv2.warpAffine(image, matrix, size, flags=cv2.INTER_LINEAR, borderValue=0)
    coverage = cv2.warpAffine(
        np.full(image.shape[:2], 255, np.uint8), matrix, size, flags=cv2.INTER_LINEAR
    )
    if coverage.min() == 255:
        return frame

    factor = 8
    small_size = (max(16, size[0] // factor), max(16, size[1] // factor))
    small_matrix = matrix * [[small_size[0] / size[0]], [small_size[1] / size[1]]]
    fill = cv2.warpAffine(
        image, small_matrix, small_size, flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT101
    )
    fill = cv2.GaussianBlur(fill, (0, 0), max(1.0, FILL_BLUR * small_size[0]))
    fill = cv2.resize(fill, size, interpolation=cv2.INTER_LINEAR)

    # Shrink the photo's mask a little and feather it, so its edge blends in.
    mask = cv2.erode(coverage, np.ones((5, 5), np.uint8))
    mask = cv2.GaussianBlur(mask, (0, 0), 3).astype(np.float32)[..., None] / 255.0
    return (frame * mask + fill * (1.0 - mask)).astype(np.uint8)


@lru_cache(maxsize=4)
def _highlight_mask(width, height):
    from videos.services.canvas import Canvas

    points = template(Canvas(width, height))
    eye_distance = points[1, 0] - points[0, 0]
    center = (points[:2, 0].mean(), (points[:2, 1].mean() + points[3:, 1].mean()) / 2)
    axes = (1.25 * eye_distance, 1.75 * eye_distance)
    mask = np.zeros((height, width), np.float32)
    cv2.ellipse(
        mask,
        (round(center[0]), round(center[1])),
        (round(axes[0]), round(axes[1])),
        0,
        0,
        360,
        1.0,
        -1,
    )
    mask = cv2.GaussianBlur(mask, (0, 0), 0.35 * eye_distance)
    return mask[..., None]


def highlight(frame, canvas):
    """Keep the face as is and soften the background around it (5.2)."""
    mask = _highlight_mask(canvas.width, canvas.height)
    background = cv2.GaussianBlur(frame, (0, 0), max(1.0, HIGHLIGHT_BLUR * canvas.width))
    background = background.astype(np.float32) * (1.0 - HIGHLIGHT_DARKEN)
    return (frame * mask + background * (1.0 - mask)).astype(np.uint8)
