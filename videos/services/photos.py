"""Scoring, duplicates and variety for the photo sources (docs/spec/videos.md, 4.5)."""

from django.conf import settings

from catalog.models import Photo
from scanner.services.dedupe import hamming
from videos.services import engine

SHARPNESS_WEIGHT, FACES_WEIGHT, RESOLUTION_WEIGHT = 0.4, 0.4, 0.2


def _normalized(values):
    top = max(values, default=0) or 1
    return [value / top for value in values]


def score(photos):
    """{pk: score} of `photos` (annotated with `identified_faces`), normalized among them."""
    photos = list(photos)
    sharpness = _normalized([photo.sharpness or 0.0 for photo in photos])
    faces = _normalized([getattr(photo, "identified_faces", 0) for photo in photos])
    resolution = _normalized([photo.width * photo.height for photo in photos])
    return {
        photo.pk: SHARPNESS_WEIGHT * s + FACES_WEIGHT * f + RESOLUTION_WEIGHT * r
        for photo, s, f, r in zip(photos, sharpness, faces, resolution, strict=True)
    }


def without_duplicates(photos, scores):
    """(kept, dropped): near-identical photos (pHash) keep only their best-scored copy.

    Order of `kept` is that of `photos`. Photos without a hash are never duplicates.
    """
    limit = settings.VIDEO_DUPLICATE_HAMMING
    kept_pks, dropped = set(), []
    hashes = []
    for photo in sorted(photos, key=lambda p: (-scores.get(p.pk, 0), p.pk)):
        if photo.phash and any(hamming(photo.phash, other) <= limit for other in hashes):
            dropped.append(photo)
            continue
        kept_pks.add(photo.pk)
        if photo.phash:
            hashes.append(photo.phash)
    return [photo for photo in photos if photo.pk in kept_pks], dropped


def best_in_order(ordered, scores, count):
    """The `count` best photos, in their original order."""
    best = sorted(ordered, key=lambda p: (-scores.get(p.pk, 0), p.pk))[:count]
    chosen = {photo.pk for photo in best}
    return [photo for photo in ordered if photo.pk in chosen]


def pick_varied(ordered, scores, count):
    """Like best_in_order, but avoiding two consecutive photos of the same scan.

    A photo whose chosen neighbours (in the final order) come from its scan waits; it is
    only taken if there are not enough other photos.
    """
    position = {photo.pk: index for index, photo in enumerate(ordered)}
    chosen, waiting = [], []

    def clashes(photo):
        before = [p for p in chosen if position[p.pk] < position[photo.pk]]
        after = [p for p in chosen if position[p.pk] > position[photo.pk]]
        neighbours = []
        if before:
            neighbours.append(max(before, key=lambda p: position[p.pk]))
        if after:
            neighbours.append(min(after, key=lambda p: position[p.pk]))
        return any(n.scan_id == photo.scan_id for n in neighbours)

    for photo in sorted(ordered, key=lambda p: (-scores.get(p.pk, 0), p.pk)):
        if len(chosen) >= count:
            break
        (waiting if clashes(photo) else chosen).append(photo)
    chosen += waiting[: max(0, count - len(chosen))]
    return sorted(chosen, key=lambda p: position[p.pk])


def photo_item(photo, **extra):
    """Item of a photo, dated by its accepted date (a decade sits in its middle year)."""
    year = decade = None
    if photo.date_value and photo.date_precision:
        if photo.date_precision == Photo.DatePrecision.DECADE:
            decade = photo.decade
            year = decade + 5
        else:
            year = photo.date_value.year
    return engine.Item(engine.PHOTO, photo.pk, year, decade=decade, **extra)
