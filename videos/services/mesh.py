"""478 points on a real face, for the face morphing (docs/spec/videos.md, 6.2).

MediaPipe Face Mesh V2 converted to ONNX (models/face_landmarks.onnx, see
models/NOTICE.md), run with OpenCV like YuNet and SFace. It only locates points on the
face that is in the photo; the morph itself is plain geometry (videos/services/morph.py).

It runs on frames already aligned to the face template (videos/services/faces.py), so
the face is always at the same place and size and the crop is fixed.
"""

from functools import lru_cache

import cv2
import numpy as np
from django.conf import settings

from videos.services import faces

INPUT = 256
POINTS = 478
# Square crop around the face: CROP_EYES eye distances wide, centred CROP_DOWN eye
# distances below the eyes (measured on real portraits: stable between 2.6 and 4.4).
CROP_EYES = 3.0
CROP_DOWN = 0.45
MIN_PRESENCE = 0.5


@lru_cache(maxsize=1)
def _net(model_path):
    return cv2.dnn.readNetFromONNX(str(model_path))


def _crop_matrix(canvas):
    """Affine canvas → 256×256 crop around the template face, and the crop side."""
    points = faces.template(canvas)
    eye_distance = points[1, 0] - points[0, 0]
    center_x = points[:2, 0].mean()
    center_y = points[:2, 1].mean() + CROP_DOWN * eye_distance
    side = CROP_EYES * eye_distance
    x0, y0 = center_x - side / 2, center_y - side / 2
    scale = INPUT / side
    return np.array([[scale, 0, -x0 * scale], [0, scale, -y0 * scale]]), (x0, y0, side)


def face_points(frame, canvas):
    """(478, 2) points of the face in an aligned frame (canvas pixels), or None."""
    matrix, (x0, y0, side) = _crop_matrix(canvas)
    crop = cv2.warpAffine(
        frame, matrix, (INPUT, INPUT), flags=cv2.INTER_AREA, borderMode=cv2.BORDER_REPLICATE
    )
    blob = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB).astype(np.float32)[None] / 255.0
    net = _net(settings.FACE_MESH_MODEL_PATH)
    net.setInput(blob)
    outputs = net.forward(net.getUnconnectedOutLayersNames())
    landmarks = next(out for out in outputs if out.size == POINTS * 3)
    presence = next(out for out in outputs if out.size == 1 and out.ndim == 4)
    if 1.0 / (1.0 + np.exp(-float(presence.ravel()[0]))) < MIN_PRESENCE:
        return None
    points = landmarks.reshape(POINTS, 3)[:, :2].astype(np.float64)
    return points * (side / INPUT) + (x0, y0)
