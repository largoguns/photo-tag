"""Face detection with OpenCV YuNet (spec section 3.2, step 7)."""

from dataclasses import dataclass
from functools import lru_cache

import cv2
import numpy as np

# YuNet is fast and accurate around this size; larger photos are downscaled for detection.
DETECTION_MAX_SIDE = 1280


@dataclass
class DetectedFace:
    x: int
    y: int
    w: int
    h: int
    score: float


@lru_cache(maxsize=4)
def _detector(model_path, score_threshold):
    return cv2.FaceDetectorYN.create(str(model_path), "", (320, 320), score_threshold, 0.3, 5000)


def detect_faces(image, model_path, score_threshold=0.7):
    """Return the faces found in a BGR image, in that image's pixel coordinates."""
    height, width = image.shape[:2]
    scale = min(1.0, DETECTION_MAX_SIDE / max(height, width))
    if scale < 1.0:
        image = cv2.resize(image, (round(width * scale), round(height * scale)), cv2.INTER_AREA)

    detector = _detector(str(model_path), float(score_threshold))
    detector.setInputSize((image.shape[1], image.shape[0]))
    _, detections = detector.detect(image)
    if detections is None:
        return []

    faces = []
    for row in detections:
        x, y, w, h = (float(v) / scale for v in row[:4])
        x0, y0 = max(0, round(x)), max(0, round(y))
        x1, y1 = min(width, round(x + w)), min(height, round(y + h))
        if x1 - x0 < 2 or y1 - y0 < 2:
            continue
        faces.append(DetectedFace(x0, y0, x1 - x0, y1 - y0, round(float(row[-1]), 4)))
    return faces


LANDMARK_SIDE = 320
LANDMARK_SCORE = 0.5
LANDMARK_MIN_IOU = 0.2


def landmarks_in(image, box, expand=0.3):
    """The 5 YuNet points (eyes, nose, mouth corners) of the face at `box` (x, y, w, h),
    looked for again inside the box widened by `expand`; None if it is not found.

    Restoring with AI aligns faces with them (docs/spec/restore-ai.md).
    """
    from django.conf import settings

    from scanner.services.embeddings import _iou

    height, width = image.shape[:2]
    x, y, w, h = box
    margin = expand * max(w, h)
    x0, y0 = max(0, int(x - margin)), max(0, int(y - margin))
    x1, y1 = min(width, int(x + w + margin)), min(height, int(y + h + margin))
    crop = image[y0:y1, x0:x1]
    if crop.size == 0:
        return None
    scale = LANDMARK_SIDE / max(crop.shape[:2])
    scaled = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    target = ((x - x0) * scale, (y - y0) * scale, w * scale, h * scale)
    detector = _detector(str(settings.YUNET_MODEL_PATH), LANDMARK_SCORE)
    detector.setInputSize((scaled.shape[1], scaled.shape[0]))
    _, detections = detector.detect(scaled)
    if detections is None:
        return None
    best = max(detections, key=lambda row: _iou(row[:4], target))
    if _iou(best[:4], target) < LANDMARK_MIN_IOU:
        return None
    return np.asarray(best[4:14], np.float64).reshape(5, 2) / scale + (x0, y0)
