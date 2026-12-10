"""478 points on a face: MediaPipe Face Mesh V2 (models/face_landmarks.onnx, see
models/NOTICE.md), shared by the memory videos (videos/services/mesh.py) and the eye
colour of photos (docs/spec/eye-color.md, section 1).

The model looks at a 256×256 crop around the face. In a video frame the face is already
aligned to the template; in a photo the crop is built from YuNet's two eyes
(`Face.landmarks`), turned with the eye line, so the same proportions apply.

Points 468–477 are the two irises (centre and four border points each).
"""

import math
from functools import lru_cache

import cv2
import numpy as np
from django.conf import settings

INPUT = 256
POINTS = 478
# Square crop around the face: CROP_EYES eye distances wide, centred CROP_DOWN eye
# distances below the eyes (measured on real portraits: stable between 2.6 and 4.4).
CROP_EYES = 3.0
CROP_DOWN = 0.45
MIN_PRESENCE = 0.5

# Iris centre then its four border points, and the eye opening (eyelid contour, as a
# closed polygon) of each eye. Which eye is which is decided by distance, not by name.
IRISES = ((468, (469, 470, 471, 472)), (473, (474, 475, 476, 477)))
EYE_CONTOURS = (
    (33, 7, 163, 144, 145, 153, 154, 155, 133, 173, 157, 158, 159, 160, 161, 246),
    (362, 382, 381, 380, 374, 373, 390, 249, 263, 466, 388, 387, 386, 385, 384, 398),
)


@lru_cache(maxsize=1)
def _net(model_path):
    return cv2.dnn.readNetFromONNX(str(model_path))


def infer(crop):
    """(478, 2) points in the pixels of a 256×256 BGR crop, or None if there is no face."""
    blob = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB).astype(np.float32)[None] / 255.0
    net = _net(settings.FACE_MESH_MODEL_PATH)
    net.setInput(blob)
    outputs = net.forward(net.getUnconnectedOutLayersNames())
    landmarks = next(out for out in outputs if out.size == POINTS * 3)
    presence = next(out for out in outputs if out.size == 1 and out.ndim == 4)
    if 1.0 / (1.0 + np.exp(-float(presence.ravel()[0]))) < MIN_PRESENCE:
        return None
    return landmarks.reshape(POINTS, 3)[:, :2].astype(np.float64)


def points_with_matrix(image, matrix):
    """Mesh points in `image` pixels, given the 2×3 affine from `image` to the crop."""
    crop = cv2.warpAffine(
        image, matrix, (INPUT, INPUT), flags=cv2.INTER_AREA, borderMode=cv2.BORDER_REPLICATE
    )
    points = infer(crop)
    if points is None:
        return None
    inverse = cv2.invertAffineTransform(matrix)
    return points @ inverse[:, :2].T + inverse[:, 2]


def crop_matrix_from_eyes(left_eye, right_eye):
    """Affine photo → 256×256 crop around a face, from its two eyes (any roll)."""
    left, right = np.asarray(left_eye, np.float64), np.asarray(right_eye, np.float64)
    if left[0] > right[0]:
        left, right = right, left
    along = right - left
    eye_distance = float(np.hypot(*along))
    if eye_distance < 2:
        return None
    angle = math.atan2(along[1], along[0])
    down = np.array([-math.sin(angle), math.cos(angle)])
    center = (left + right) / 2 + CROP_DOWN * eye_distance * down
    side = CROP_EYES * eye_distance
    scale = INPUT / side
    cos, sin = math.cos(-angle) * scale, math.sin(-angle) * scale
    rotation = np.array([[cos, -sin], [sin, cos]])
    offset = np.array([INPUT / 2, INPUT / 2]) - rotation @ center
    return np.hstack([rotation, offset[:, None]])


def points_for_face(image, face):
    """The 478 points of a catalogue face (YuNet's eyes in `Face.landmarks`) in `image`
    pixels, or None. `image` has the original's size (a version aligned to it is fine)."""
    landmarks = face.landmarks or []
    if len(landmarks) < 2:
        return None
    matrix = crop_matrix_from_eyes(landmarks[0], landmarks[1])
    if matrix is None:
        return None
    points = points_with_matrix(image, matrix)
    if points is None or not np.isfinite(points).all():
        return None
    return points
