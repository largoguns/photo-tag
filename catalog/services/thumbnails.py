"""Thumbnails that are missing (fix-image-cache, point 5).

A gallery must never download whole originals because a thumbnail is missing: the views
serve the nearest other size first (then the original), with a short cache, and queue the
thumbnail so the worker makes it again. A size smaller than 1600 is made from the 1600
thumbnail when it exists, without reading the original (which may be on Drive).
"""

import logging
import shutil
from pathlib import Path

from django.conf import settings
from django.db import IntegrityError

from catalog.models import MissingThumbnail, Photo, PhotoVariant
from catalog.services import display, image_cache, variant_storage
from scanner.services import images

logger = logging.getLogger("catalog")

BATCH = 20
QUIET_SIZE = 800  # added after the others: missing on old photos until the backfill


def pick(original, thumb, size, *, photo=None, variant=None):
    """(path, stand_in) to serve for `size` ("400", "800", "1600" or "full").

    original: Path of the full image; thumb(size) → Path of a thumbnail. stand_in is True
    when another size is served because the requested one is missing.
    """
    if size == "full":
        return original, False
    wanted = int(size)
    path = thumb(wanted)
    if path.exists():
        return path, False
    if queue(photo=photo, variant=variant):
        # Once per photo (the queue de-duplicates). The 800 was added later: every old photo
        # misses it until the backfill ends, which is expected, not a warning.
        logger.log(
            logging.INFO if wanted == QUIET_SIZE else logging.WARNING,
            "event=thumbnail_missing photo=%s variant=%s size=%s",
            photo.pk if photo else None,
            variant.pk if variant else None,
            size,
        )
    others = sorted(
        (s for s in settings.THUMBNAIL_SIZES if s != wanted), key=lambda s: abs(s - wanted)
    )
    for candidate in [thumb(s) for s in others]:
        if candidate.exists():
            return candidate, True
    return original, True


def queue(photo=None, variant=None):
    """Queue the thumbnails of a photo or variant; True when it was not queued yet."""
    if photo is None and variant is None:
        return False
    lookup = {"photo": photo} if variant is None else {"variant": variant}
    try:
        _row, created = MissingThumbnail.objects.get_or_create(**lookup)
    except IntegrityError:  # queued at the same time by another request
        return False
    return created


def _key(row):
    return row.photo.file_name if row.photo_id else row.variant.image_key


def _from_larger(key):
    """Make the missing smaller sizes from the 1600 thumbnail. True when nothing is left
    missing (so the original need not be read)."""
    missing = [s for s in settings.THUMBNAIL_SIZES if not images.thumb_path(key, s).exists()]
    largest = max(settings.THUMBNAIL_SIZES)
    if not missing or largest in missing:
        return not missing
    return all(images.thumbnail_from_larger(key, size, largest) for size in missing)


def _make(key):
    if _from_larger(key):
        return True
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
                if row.variant_id:  # it may not have been readable when it was chosen
                    display.refresh(row.variant.photo)
                else:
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


def add_size(size, missing_only=True, out=None, batch=200):
    """Backfill one thumbnail size (the 800) for every photo and variant, made from the
    1600 thumbnail; the original is read only when the 1600 is missing too. Returns a dict
    of counts. Runs in the worker (`regenerate_thumbs --missing --size 800`)."""
    say = out or (lambda text: None)
    counts = {"made": 0, "from_original": 0, "skipped": 0, "no_source": 0, "failed": 0}
    keys = [
        (key, images.photo_path(key))
        for key in Photo.objects.order_by("pk").values_list("file_name", flat=True)
        if key
    ]
    keys += [
        (key, variant_storage.path(key))
        for key in PhotoVariant.objects.order_by("pk").values_list("image_key", flat=True)
        if key
    ]
    for index, (key, source) in enumerate(keys, 1):
        try:
            if missing_only and images.thumb_path(key, size).exists():
                counts["skipped"] += 1
            elif images.thumbnail_from_larger(key, size):
                counts["made"] += 1
            else:
                if source.exists():
                    images.make_thumbnails(key, sizes=(size,), source=source)
                    counts["from_original"] += 1
                else:
                    counts["no_source"] += 1
        except Exception:
            logger.exception("event=thumbnail_add_size_failed key=%s size=%s", key, size)
            counts["failed"] += 1
        if index % batch == 0 or index == len(keys):
            say(f"{index}/{len(keys)} images")
    logger.info(
        "event=thumbnail_size_added size=%s %s",
        size,
        " ".join(f"{k}={v}" for k, v in counts.items()),
    )
    return counts


# --- Thumbnails and previews on the local SSD (docs/spec/drive-storage.md) ---------------


def legacy_dirs():
    """Where thumbnails and scan previews lived before: inside the photos folder."""
    return Path(settings.PHOTOS_DIR) / "thumbs", Path(settings.PHOTOS_DIR) / "previews"


def _copy_missing(source_dir, target_dir):
    """Copy the files of an old folder that are not in the new one. Returns how many."""
    source_dir, target_dir = Path(source_dir), Path(target_dir)
    if not source_dir.is_dir() or source_dir.resolve() == target_dir.resolve():
        return 0
    target_dir.mkdir(parents=True, exist_ok=True)
    copied = 0
    for source in source_dir.rglob("*"):
        if not source.is_file() or source.suffix in (".tmp", ".partial"):
            continue
        target = target_dir / source.relative_to(source_dir)
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(f".{target.name}.partial")
        shutil.copyfile(source, partial)
        partial.replace(target)
        copied += 1
    return copied


def copy_legacy():
    """Thumbnails and previews of the old place copied to THUMBS_DIR and PREVIEWS_DIR."""
    old_thumbs, old_previews = legacy_dirs()
    return (
        _copy_missing(old_thumbs, settings.THUMBS_DIR),
        _copy_missing(old_previews, settings.PREVIEWS_DIR),
    )


def regenerate(missing_only=False, out=None):
    """`regenerate_thumbs`: thumbnails of every photo and variant, and the scan previews,
    made again from the originals (with `missing_only`, only those that are missing; the
    ones still in the old place are copied, which is faster). Returns a dict of counts."""
    from catalog.models import Scan
    from scanner.services import pipeline

    say = out or (lambda text: None)
    counts = {"copied": 0, "thumbs": 0, "previews": 0, "no_original": 0, "failed": 0}
    if missing_only:
        thumbs, previews = copy_legacy()
        counts["copied"] = thumbs + previews
    items = [
        (p.file_name, images.photo_path(p.file_name), images.thumb_path)
        for p in Photo.objects.only("pk", "file_name").order_by("pk")
    ]
    items += [
        (v.image_key, variant_storage.path(v.image_key), variant_storage.thumb_path)
        for v in PhotoVariant.objects.only("pk", "image_key").order_by("pk")
    ]
    for index, (key, source, thumb) in enumerate(items, 1):
        if missing_only and not _missing(key, thumb):
            continue
        try:
            if missing_only and _from_larger(key):  # no need to read the original
                counts["thumbs"] += 1
                continue
            if not source.exists():
                counts["no_original"] += 1
                continue
            images.make_thumbnails(key, source=source)
            counts["thumbs"] += 1
        except Exception:
            logger.exception("event=thumbnail_regenerate_failed key=%s", key)
            counts["failed"] += 1
        if index % 200 == 0:
            say(f"{index}/{len(items)} images")
    for scan in Scan.objects.only("pk", "sha256", "file_name").order_by("pk"):
        if missing_only and images.preview_path(scan.sha256).exists():
            continue
        try:
            source = pipeline._source_file(scan)
        except pipeline.ScanError:
            counts["no_original"] += 1
            continue
        try:
            images.save_preview(pipeline.decode_image(source.read_bytes()), scan.sha256)
            counts["previews"] += 1
        except Exception:
            logger.exception("event=preview_regenerate_failed scan=%s", scan.pk)
            counts["failed"] += 1
    logger.info(
        "event=thumbnails_regenerated_all %s", " ".join(f"{k}={v}" for k, v in counts.items())
    )
    return counts
