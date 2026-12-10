"""478 points on a real face, for the face morphing (docs/spec/videos.md, 6.2).

MediaPipe Face Mesh V2 converted to ONNX (models/face_landmarks.onnx, see
models/NOTICE.md), run with OpenCV like YuNet and SFace. It only locates points on the
face that is in the photo; the morph itself is plain geometry (videos/services/morph.py).

The model and its inference live in scanner/services/face_mesh.py, shared with the eye
colour of photos (docs/spec/eye-color.md). Here it runs on frames already aligned to the
face template (videos/services/faces.py), so the face is always at the same place and
size and the crop is fixed.
"""

import cv2
import numpy as np

from scanner.services import face_mesh
from videos.services import faces

INPUT = face_mesh.INPUT
POINTS = face_mesh.POINTS
CROP_EYES = face_mesh.CROP_EYES
CROP_DOWN = face_mesh.CROP_DOWN
_net = face_mesh._net  # the same loaded model for videos and photos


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
    points = face_mesh.infer(crop)
    if points is None:
        return None
    return points * (side / INPUT) + (x0, y0)
