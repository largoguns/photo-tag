"""Apparent age of the faces, to date photos by who is in them (docs/spec/life-dates.md).

Optional: only with an age model (`AGE_MODEL_PATH`, ONNX run with OpenCV) and
`LIFE_DATES_AGE_MODEL`. The model classifies a face into age buckets (like Levi and
Hassner's, 8 buckets); each face is analysed once (FaceAge), unless the model changes.
Without a model nothing is estimated and the date panel uses the birth and death dates
alone.
"""

import logging
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from django.conf import settings
from django.db.models import Q

from catalog.models import Face, FaceAge

logger = logging.getLogger("catalog")

# Age buckets of the classifier (years), and the input it expects.
BUCKETS = [(0, 2), (4, 6), (8, 12), (15, 20), (25, 32), (38, 43), (48, 53), (60, 75)]
INPUT = 227
MEAN = (78.4263377603, 87.7689143744, 114.895847746)
FACE_MARGIN = 0.4  # around the face box, as the model was trained


class BucketModel:
    """An age classifier over BUCKETS: the most likely bucket and its probability."""

    def __init__(self, path):
        self.path = Path(path)
        self.version = f"{self.path.name}:{self.path.stat().st_size}"

    @property
    def network(self):
        return _network(str(self.path))

    def estimate(self, face_image):
        blob = cv2.dnn.blobFromImage(
            cv2.resize(face_image, (INPUT, INPUT)), 1.0, (INPUT, INPUT), MEAN, swapRB=False
        )
        net = self.network
        net.setInput(blob)
        scores = net.forward().flatten()
        scores = np.exp(scores - scores.max()) if scores.min() < 0 else scores
        probabilities = scores / scores.sum()
        best = int(np.argmax(probabilities))
        low, high = BUCKETS[best]
        return low, high, float(probabilities[best])


@lru_cache(maxsize=1)
def _network(path):
    return cv2.dnn.readNetFromONNX(path)


def model():
    """The age model, or None when it is off or not installed."""
    if not settings.LIFE_DATES_AGE_MODEL:
        return None
    path = Path(settings.AGE_MODEL_PATH)
    return BucketModel(path) if path.is_file() else None


def _face_crop(face):
    from scanner.services import images

    # original on purpose (best-version-everywhere.md)
    image = cv2.imread(str(images.photo_path(face.photo.file_name)))
    if image is None:
        return None
    height, width = image.shape[:2]
    margin_x, margin_y = face.w * FACE_MARGIN, face.h * FACE_MARGIN
    x0, y0 = max(0, int(face.x - margin_x)), max(0, int(face.y - margin_y))
    x1 = min(width, int(face.x + face.w + margin_x))
    y1 = min(height, int(face.y + face.h + margin_y))
    return image[y0:y1, x0:x1] if x1 > x0 and y1 > y0 else None


def estimate_faces(limit=50):
    """Worker job: estimate the faces with an accepted person whose birth is known (once
    per face and model). Returns how many were estimated."""
    estimator = model()
    if estimator is None:
        return 0
    faces = (
        Face.objects.filter(
            status=Face.Status.ACTIVE, person__isnull=False, person__birth_date__isnull=False
        )
        .filter(Q(apparent_age__isnull=True) | ~Q(apparent_age__model_version=estimator.version))
        .select_related("photo")[:limit]
    )
    done = 0
    for face in faces:
        crop = _face_crop(face)
        if crop is None:
            continue
        try:
            low, high, confidence = estimator.estimate(crop)
        except Exception:
            logger.exception("event=age_estimate_failed face=%s", face.pk)
            continue
        FaceAge.objects.update_or_create(
            face=face,
            defaults={
                "low": low,
                "high": high,
                "confidence": confidence,
                "model_version": estimator.version,
            },
        )
        done += 1
    return done


def estimate_photo_years(photo, persons=None):
    """{"years": (first, last), "persons": [(person, low, high)]} from the apparent ages of
    the people in `photo` whose birth is known, or None.

    Each face gives birth + apparent age as a range of years; the ranges are intersected
    or, if they do not overlap, the median weighted by confidence and face size is taken.
    """
    from catalog.services import life_dates

    rows = []
    for face in Face.objects.filter(
        photo=photo, status=Face.Status.ACTIVE, person__isnull=False, apparent_age__isnull=False
    ).select_related("person", "apparent_age"):
        birth = life_dates.birth_period(face.person)
        if birth is None:
            continue
        age = face.apparent_age
        first, last = birth[0].year + age.low, birth[1].year + age.high
        weight = age.confidence * max(1, face.w * face.h)
        rows.append((face.person, age.low, age.high, first, last, weight))
    if not rows:
        return None
    first = max(row[3] for row in rows)
    last = min(row[4] for row in rows)
    if first > last:  # no common range: the weighted median of the middles
        middles = sorted(((row[3] + row[4]) / 2, row[5]) for row in rows)
        total = sum(weight for _middle, weight in middles)
        running = 0
        for middle, weight in middles:
            running += weight
            if running >= total / 2:
                first = last = round(middle)
                break
    return {"years": (first, last), "persons": [(row[0], row[1], row[2]) for row in rows]}
