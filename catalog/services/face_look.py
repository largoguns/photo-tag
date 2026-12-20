"""A face's «look» (photo-date-estimate.md, 2): an appearance fingerprint that keeps age,
hairstyle and glasses, to date a face against the same person's dated faces.

The identity embedding (SFace) is made to ignore age, so it cannot date a face. This one is
DINOv2-small's CLS token (the model already fetched for event matching, scene_v2) on the
face box widened by 60 % (hair and neck), 224 px, L2-normalised, stored as 384 float16.

Computed by the worker for new faces and at night for the rest; only for usable faces
(face_quality) that are active, with a person who is not a pet or still unidentified.
"""

import logging

import numpy as np
from django.conf import settings
from django.db.models import Q

from catalog.models import Face
from catalog.services import face_quality

logger = logging.getLogger("catalog")

MARGIN = 0.6  # around the face box, relative to its size: hair, ears and neck
SKIP = "skip:"  # look_version of a face that is not usable (not tried again)
ON_THE_FLY = 6  # the sheet computes at most this many of the photo's own faces


def available():
    from scanner.services import scene_v2

    return scene_v2.available()


def version():
    path = settings.DINO_MODEL_PATH
    size = path.stat().st_size if path.is_file() else 0
    return f"dinov2s-face:{size}"


def crop(image, box, scale=1.0, margin=MARGIN):
    """The face `box` (x, y, w, h in photo pixels) widened by `margin`, out of `image`
    (read at `scale` of the photo), clamped to it; None when nothing is left."""
    x, y, w, h = (value * scale for value in box)
    height, width = image.shape[:2]
    x0, y0 = max(0, round(x - w * margin)), max(0, round(y - h * margin))
    x1, y1 = min(width, round(x + w * (1 + margin))), min(height, round(y + h * (1 + margin)))
    if x1 - x0 < 8 or y1 - y0 < 8:
        return None
    return image[y0:y1, x0:x1]


def _run(crops):
    """DINOv2's tokens for BGR crops (resized to 224 px by scene_v2): [n, 257, 384]."""
    from scanner.services import scene_v2

    return scene_v2.run(crops)


def embed(crops):
    """One L2-normalised float32 vector (384) per crop."""
    if not crops:
        return []
    tokens = _run(crops)
    vectors = []
    for row in tokens:
        vector = np.asarray(row[0], dtype=np.float32)
        norm = float(np.linalg.norm(vector))
        vectors.append(vector / norm if norm else vector)
    return vectors


def to_bytes(vector):
    return np.asarray(vector, dtype=np.float16).tobytes()


def from_bytes(data):
    return np.frombuffer(bytes(data), dtype=np.float16).astype(np.float32)


def candidates():
    """Faces that should have a look and do not yet (or from another model): active, with a
    person who is not a pet or without one, in a photo not waiting for a crop or turn."""
    current = version()
    return (
        Face.objects.filter(status=Face.Status.ACTIVE, ignored=False, photo__discarded=False)
        .filter(Q(person__isnull=True) | Q(person__is_pet=False))
        .filter(photo__pending_crop__isnull=True, photo__pending_rotation=0)
        .exclude(look_version=current)
        .exclude(look_version=SKIP + current)
        .order_by("-id")
    )


def compute(faces):
    """Compute and store the look of `faces` (grouped by photo, each photo read once).
    Unusable faces are marked so they are not tried again. Returns how many were stored."""
    from scanner.services import scene_v2

    current = version()
    sharpness = face_quality.min_sharpness()
    by_photo = {}
    for face in faces:
        if not face_quality.is_usable(face, sharpness):
            Face.objects.filter(pk=face.pk).update(look_embedding=None, look_version=SKIP + current)
            continue
        by_photo.setdefault(face.photo_id, []).append(face)
    done = 0
    for group in by_photo.values():
        image, scale = scene_v2._read(group[0].photo)
        if image is None:
            logger.warning("event=face_look_photo_missing photo=%s", group[0].photo_id)
            continue
        kept, crops = [], []
        for face in group:
            found = crop(image, (face.x, face.y, face.w, face.h), scale)
            if found is not None:
                kept.append(face)
                crops.append(found)
        try:
            vectors = embed(crops)
        except Exception:
            logger.exception("event=face_look_failed photo=%s", group[0].photo_id)
            continue
        for face, vector in zip(kept, vectors, strict=True):
            data = to_bytes(vector)
            Face.objects.filter(pk=face.pk).update(look_embedding=data, look_version=current)
            face.look_embedding, face.look_version = data, current
            done += 1
    return done


def compute_missing(limit=500):
    """Worker job and backfill: up to `limit` faces without their look."""
    if not available():
        return 0
    faces = list(candidates().select_related("photo")[:limit])
    done = compute(faces)
    if done:
        logger.info("event=face_look_computed count=%d", done)
    return done


def compute_new():
    """Every worker pass, after face detection: a few new faces."""
    return compute_missing(limit=20)


def nightly():
    """At night, at the end of the queue: the rest, in a batch."""
    return compute_missing(limit=500)


def ensure(faces):
    """The photo's own faces in the sheet: those without a look get it now (at most
    ON_THE_FLY). Returns the faces, with `look_embedding` filled where it could be."""
    if not available():
        return faces
    current = version()
    missing = [
        face
        for face in faces
        if face.look_embedding is None and face.look_version != SKIP + current
    ][:ON_THE_FLY]
    if missing:
        compute(missing)
    return faces
