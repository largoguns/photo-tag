"""Thumbnails that are missing (fix-image-cache, point 5).

A gallery must never download whole originals because a thumbnail is missing: the views
serve the other size first (400 → 1600 → original, and the other way round), with a
short cache, and queue the thumbnail so the worker makes it again.
"""

import logging

from django.conf import settings
from django.db import IntegrityError

from catalog.models import MissingThumbnail, Photo, PhotoVariant
from catalog.services import image_cache, variant_storage
from scanner.services import images

logger = logging.getLogger("catalog")

BATCH = 20


def pick(original, thumb, size, *, photo=None, variant=None):
    """(path, stand_in) to serve for `size` ("400", "1600" or "full").

    original: Path of the full image; thumb(size) → Path of a thumbnail. stand_in is True
    when another size is served because the requested one is missing.
    """
    if size == "full":
        return original, False
    wanted = int(size)
    path = thumb(wanted)
    if path.exists():
        return path, False
    logger.warning(
        "event=thumbnail_missing photo=%s variant=%s size=%s",
        photo.pk if photo else None,
        variant.pk if variant else None,
        size,
    )
    queue(photo=photo, variant=variant)
    others = sorted(
        (s for s in settings.THUMBNAIL_SIZES if s != wanted), key=lambda s: abs(s - wanted)
    )
    for candidate in [thumb(s) for s in others]:
        if candidate.exists():
            return candidate, True
    return original, True


def queue(photo=None, variant=None):
    if photo is None and variant is None:
        return
    lookup = {"photo": photo} if variant is None else {"variant": variant}
    try:
        MissingThumbnail.objects.get_or_create(**lookup)
    except IntegrityError:  # queued at the same time by another request
        pass


def _key(row):
    return row.photo.file_name if row.photo_id else row.variant.image_key


def _make(key):
    if images.photo_path(key).exists():
        images.make_thumbnails(key)
        return True
    return False


def regenerate_pending(limit=BATCH):
    """Worker: make the queued thumbnails again. Returns how many it made."""
    made = 0
    rows = MissingThumbnail.objects.select_related("photo", "variant")[:limit]
    for row in rows:
        try:
            if _make(_key(row)):
                made += 1
                if row.photo_id:
                    image_cache.warm_faces(row.photo)
            else:
                logger.warning("event=thumbnail_no_original row=%s", row.pk)
        except Exception:
            logger.exception("event=thumbnail_regenerate_failed row=%s", row.pk)
        row.delete()
    if made:
        logger.info("event=thumbnails_regenerated count=%d", made)
    return made


def _missing(key, thumb):
    return any(not thumb(key, size).exists() for size in settings.THUMBNAIL_SIZES)


def check(fix=False):
    """Photos and variants with a thumbnail missing: queued, or made now with `fix`.

    Returns (photos, variants) counts.
    """
    photos = [
        photo
        for photo in Photo.objects.only("pk", "file_name").order_by("pk")
        if images.photo_path(photo.file_name).exists()
        and _missing(photo.file_name, images.thumb_path)
    ]
    variants = [
        variant
        for variant in PhotoVariant.objects.only("pk", "image_key").order_by("pk")
        if images.photo_path(variant.image_key).exists()
        and _missing(variant.image_key, variant_storage.thumb_path)
    ]
    for photo in photos:
        if fix:
            _make(photo.file_name)
        else:
            queue(photo=photo)
    for variant in variants:
        if fix:
            _make(variant.image_key)
        else:
            queue(variant=variant)
    return len(photos), len(variants)


def pending_count():
    return MissingThumbnail.objects.count()
