"""Whether a detected face is good enough to compare identities with
(fix-face-candidates-quality.md, 2).

Hair, the back of a head, a blur or a pet get embeddings close to each other and to the
weakest real faces. A face that fails here is not hidden nor deleted anywhere: it is only
left out of «Puede que aparezca en», as a candidate and as a reference to compare with.
"""

from django.conf import settings
from django.db.models import Q

EYE_DISTANCE = 0.25  # of the box width, at least: a frontal enough face


def min_sharpness():
    """The setting, else the value `face_candidates_eval --write-sharpness` measured, else
    None (no limit)."""
    if settings.FACE_CANDIDATE_MIN_SHARPNESS is not None:
        return settings.FACE_CANDIDATE_MIN_SHARPNESS
    from catalog.models import CatalogSettings

    return CatalogSettings.load().face_candidate_min_sharpness


def usable_q(sharpness=None):
    """The part of the gate the database can check: detector score (a box drawn by hand
    has none and counts), size of the box and sharpness (when known). `sharpness`: the
    limit, so it is read once for several queries (default: `min_sharpness()`)."""
    limit = min_sharpness() if sharpness is None else sharpness
    q = Q(score__isnull=True) | Q(score__gte=settings.FACE_CANDIDATE_MIN_SCORE)
    q &= Q(w__gte=settings.FACE_CANDIDATE_MIN_PX, h__gte=settings.FACE_CANDIDATE_MIN_PX)
    if limit:
        q &= Q(sharpness__isnull=True) | Q(sharpness__gte=limit)
    return q


def frontal(x, y, w, h, landmarks):
    """Both eyes inside the box and far enough apart (not a profile, not hair); a face
    without its points passes."""
    if not landmarks or len(landmarks) < 2:
        return True
    try:
        (ax, ay), (bx, by) = landmarks[0][:2], landmarks[1][:2]
    except (TypeError, ValueError):
        return True
    inside = all(x <= px <= x + w and y <= py <= y + h for px, py in ((ax, ay), (bx, by)))
    distance = ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5
    return inside and distance >= EYE_DISTANCE * w


def is_usable(face, sharpness=None):
    """The whole gate for one face (score, size, sharpness and landmarks)."""
    limit = min_sharpness() if sharpness is None else sharpness
    if face.score is not None and face.score < settings.FACE_CANDIDATE_MIN_SCORE:
        return False
    if min(face.w, face.h) < settings.FACE_CANDIDATE_MIN_PX:
        return False
    if limit and face.sharpness is not None and face.sharpness < limit:
        return False
    return frontal(face.x, face.y, face.w, face.h, face.landmarks)
