"""Worker side of the rounded corners (docs/spec/rounded-corners.md): the corners left
pending (or filled with TELEA by older versions) are filled with LaMa once it is there,
the photos filled by an older detection are filled again (`corners_refill`), and the
photos cropped inwards by hand are proposed to recover their whole print («Recuperar
bordes»)."""

import logging
from dataclasses import dataclass, field
from pathlib import Path

import cv2
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.services import audit
from catalog.models import CornerRecovery, Photo, PhotoVariant, Upload
from scanner.services import corners, cropping, images, orientation, pipeline, recrop

logger = logging.getLogger("scanner")

MIN_GAIN = 0.015  # a side at least this much larger: worth recovering
PREVIEW_SIDE = 800
PAID_ENGINES = ("gemini",)  # versions made with the paid AI (ai-editing-gemini.md)


def _rect_photos():
    """Rectangular crops of scans with the lid, in fill mode."""
    return (
        Photo.objects.active()
        .filter(crop_quad__isnull=True, pending_crop__isnull=True)
        .exclude(scan__source=pipeline.MOBILE_SOURCE)
        .exclude(scan__uploads__kind__in=pipeline.SINGLE_KINDS)
        .exclude(scan__uploads__kind=Upload.Kind.MOBILE_PAGE)
    )


# ---------------------------------------------------------------------------
# Filling again: pending corners (at night) and older detections (corners_refill)
# ---------------------------------------------------------------------------


def _refill(photo, filler):
    """Fill the corners of `photo` again from its scan, same crop: the new Photo.corners,
    or None when nothing was saved (failed, not filled with LaMa, or the crop changed)."""
    try:
        image = pipeline.decode_image(pipeline._source_file(photo.scan).read_bytes())
        _crop, flat, info, _mode = recrop._cut_with_corners(
            photo, image, photo.crop_rect, recrop.inset(photo), filler=filler
        )
    except Exception:
        logger.exception("event=corners_refill_failed photo=%s", photo.pk)
        return None
    if info.get("filled_with") != corners.LAMA:
        return None
    turned = orientation.rotate(flat, photo.rotation)
    if (turned.shape[1], turned.shape[0]) != (photo.width, photo.height):
        return None  # the crop changed meanwhile: left for «Volver a recortar»
    images.save_photo(turned, photo.file_name)
    images.make_thumbnails(photo.file_name)
    Photo.objects.filter(pk=photo.pk).update(corners=info, image_version=photo.image_version + 1)
    from catalog.services import display

    display.refresh(photo)
    logger.info("event=corners_refilled photo=%s version=%s", photo.pk, info.get("version"))
    return info


def refill_pending(limit=20):
    """Worker job (nightly): the corners left unfilled because LaMa was not there (or
    filled with TELEA by an older version), filled with LaMa. Same crop and faces: only the
    corners change; the versions stay."""
    if not corners.lama_available():
        return 0
    photos = _rect_photos().filter(
        corners__filled_with__in=(corners.PENDING, "telea"),
        corners_mode=Photo.CornersMode.FILL,
    )
    done = 0
    with corners.Filler() as filler:
        for photo in photos.select_related("scan")[:limit]:
            if _refill(photo, filler):
                done += 1
    cleanup_previews()
    return done


def request_refill(user, photo):
    """«Volver a rellenar» from the photo (rounded-corners.md 4): marked for the worker
    (`apply_pending_refills`), which counts as pending work: the photo is locked."""
    from catalog.services import photo_work

    info = {**(photo.corners or {}), photo_work.REFILL_KEY: True}
    Photo.objects.filter(pk=photo.pk).update(corners=info)
    photo.corners = info
    audit.log(user, "photo.corners_refill", photo)


def apply_pending_refills(limit=20):
    """Worker job: the photos marked with «Volver a rellenar», filled again with LaMa, same
    crop. A photo that cannot be filled loses the mark (not retried forever)."""
    from catalog.services import photo_work

    pending = list(
        Photo.objects.filter(corners__has_key=photo_work.REFILL_KEY)
        .select_related("scan")
        .order_by("pk")[:limit]
    )
    if not pending:
        return 0
    done = 0
    with corners.Filler() as filler:
        for photo in pending:
            if _refill(photo, filler):  # saves the new corners, without the mark
                done += 1
                continue
            info = dict(photo.corners or {})
            info.pop(photo_work.REFILL_KEY, None)
            Photo.objects.filter(pk=photo.pk).update(corners=info)
    return done


@dataclass
class Refill:
    """What `corners_refill` found and did."""

    candidates: int = 0
    done: int = 0
    skipped: list = field(default_factory=list)  # photo ids not saved
    with_versions: list = field(default_factory=list)  # ids whose versions keep old corners


def old_corners(photo_id=None):
    """Photos whose corners were filled by a detection older than corners.VERSION."""
    photos = (
        _rect_photos()
        .filter(corners_mode=Photo.CornersMode.FILL, corners__version__lt=corners.VERSION)
        .exclude(corners__has_key="large")  # only ever True; NULL-safe on every database
        .order_by("pk")
    )
    return photos.filter(pk=photo_id) if photo_id else photos


def refill_old(dry_run=False, photo_id=None, limit=None):
    """`corners_refill`: the photos of `old_corners` filled again with the current
    detection and LaMa, without changing the crop or discarding versions (those keep
    their old corners: listed in `with_versions`). `dry_run` only counts."""
    photos = old_corners(photo_id).select_related("scan")
    if limit:
        photos = photos[:limit]
    photos = list(photos)
    result = Refill(candidates=len(photos))
    result.with_versions = sorted(
        set(PhotoVariant.objects.filter(photo__in=photos).values_list("photo_id", flat=True))
    )
    if dry_run or not photos:
        return result
    with corners.Filler() as filler:
        for photo in photos:
            if _refill(photo, filler):
                result.done += 1
            else:
                result.skipped.append(photo.pk)
    return result


# ---------------------------------------------------------------------------
# «Recuperar bordes»
# ---------------------------------------------------------------------------


def _rect_dict(rect):
    (cx, cy), (w, h), angle = rect
    return {
        "cx": round(cx, 1),
        "cy": round(cy, 1),
        "w": round(w, 1),
        "h": round(h, 1),
        "angle": round(angle, 2),
    }


def _center(photo):
    return photo.crop_rect["cx"], photo.crop_rect["cy"]


def gain(photo, rect):
    """(gain of area, gain of the largest side) of recropping `photo` to the whole print
    `rect`, keeping its inset."""
    margin = recrop.inset(photo)
    width, height = recrop.unrotated_size(photo)
    new_w, new_h = rect["w"] - 2 * margin, rect["h"] - 2 * margin
    sides = max((new_w - width) / max(width, 1), (new_h - height) / max(height, 1))
    area = (new_w * new_h) / max(width * height, 1) - 1
    return area, sides


def preview_path(key):
    return Path(settings.CORNERS_PREVIEWS_DIR) / key


def _save_preview(image, key):
    height, width = image.shape[:2]
    scale = min(1.0, PREVIEW_SIDE / max(height, width))
    if scale < 1.0:
        image = cv2.resize(
            image, (round(width * scale), round(height * scale)), interpolation=cv2.INTER_AREA
        )
    path = preview_path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), image, [cv2.IMWRITE_JPEG_QUALITY, 88])


def find_candidates(limit=None):
    """`corners_recover --scan`: for each scan with the lid, its photos are detected again
    without the inset; a photo whose whole print is more than 1.5 % larger on a side and
    has rounded corners gets a proposal, with a preview of the whole print filled.
    → (scans looked at, proposals made)."""
    open_or_refused = (CornerRecovery.Status.PENDING, CornerRecovery.Status.DISCARDED)
    photos = (
        _rect_photos()
        # Square crops are stored as «Dejar» (fix-recrop-corner-shrink.md): a crop inside a
        # rounded print is one of them.
        .filter(
            corners_mode__in=(Photo.CornersMode.FILL, Photo.CornersMode.KEEP),
            crop_rect__has_key="w",
        )
        .exclude(corner_recoveries__status__in=open_or_refused)
    )
    scan_ids = list(photos.values_list("scan_id", flat=True).distinct().order_by("scan_id"))
    if limit:
        scan_ids = scan_ids[:limit]
    looked, made = 0, 0
    with corners.Filler() as filler:
        for scan_id in scan_ids:
            scan_photos = list(photos.filter(scan_id=scan_id).select_related("scan"))
            try:
                image = pipeline.decode_image(
                    pipeline._source_file(scan_photos[0].scan).read_bytes()
                )
            except Exception:
                logger.warning("event=corners_recover_skipped scan=%s", scan_id)
                continue
            looked += 1
            result = cropping.split_scan(
                image, min_area_ratio=settings.MIN_PHOTO_AREA_RATIO, inset=0
            )
            for photo in scan_photos:
                made += _propose(photo, image, result, filler)
    return looked, made


def _propose(photo, image, result, filler):
    for crop in result.crops:
        rect = _rect_dict((crop.center, crop.size, crop.angle))
        if not pipeline._inside(_center(photo), rect):
            continue
        area, sides = gain(photo, rect)
        if sides <= MIN_GAIN:
            return 0
        gaps = corners.find_gaps(crop.raw, result.lid)
        if not gaps.rounded or gaps.large:
            return 0
        treated = corners.treat(
            crop.raw, recrop.inset(photo), result.lid, filler=filler, detect=pipeline._face_boxes
        )
        recovery = CornerRecovery.objects.create(
            photo=photo, rect=rect, gaps=gaps.info(), gain=round(area, 4)
        )
        key = f"{photo.pk}-{recovery.pk}.jpg"
        _save_preview(orientation.rotate(treated.image, photo.rotation), key)
        CornerRecovery.objects.filter(pk=recovery.pk).update(preview_key=key)
        logger.info("event=corners_recovery photo=%s gain=%.3f", photo.pk, area)
        return 1
    return 0


def versions(photo):
    """(versions, of them made with the paid AI) that recropping would discard."""
    engines = list(PhotoVariant.objects.filter(photo_id=photo.pk).values_list("engine", flat=True))
    return len(engines), sum(engine in PAID_ENGINES for engine in engines)


def pending():
    return CornerRecovery.objects.filter(
        status=CornerRecovery.Status.PENDING, photo__discarded=False
    ).select_related("photo")


@transaction.atomic
def apply(user, recovery):
    """«Aplicar»: the whole print by the same path as «Volver a recortar» (faces moved,
    thumbnails, image_version; its versions discarded), with the corners filled."""
    photo = Photo.objects.select_for_update().get(pk=recovery.photo_id)
    recrop.set_corners_mode(photo, Photo.CornersMode.FILL)
    recrop._queue(user, photo, dict(recovery.rect))
    CornerRecovery.objects.filter(pk=recovery.pk).update(
        status=CornerRecovery.Status.APPLIED, decided_at=timezone.now()
    )
    audit.log(user, "photo.corners_recover", photo, gain=recovery.gain)


def discard(user, recovery):
    """«Descartar»: nothing changes; the proposal is not made again."""
    CornerRecovery.objects.filter(pk=recovery.pk).update(
        status=CornerRecovery.Status.DISCARDED, decided_at=timezone.now()
    )


def cleanup_previews():
    """The previews of decided proposals (the web cannot delete them)."""
    decided = CornerRecovery.objects.filter(~Q(status=CornerRecovery.Status.PENDING)).exclude(
        preview_key=""
    )
    for recovery in decided:
        preview_path(recovery.preview_key).unlink(missing_ok=True)
    decided.update(preview_key="")


def unshrink(since=None, dry_run=False):
    """Photos cropped inwards by the old «Recortar» (fix-recrop-corner-shrink.md, 5): those
    in crop mode with the rectangle they had before shrinking are queued again with it, in
    «Dejar» mode. `since`: a date, only photos changed from then. Returns
    [(photo id, full_rect)]."""
    from scanner.services import recrop

    photos = Photo.objects.filter(
        corners_mode=Photo.CornersMode.CROP, corners__has_key="full_rect", pending_crop__isnull=True
    ).order_by("pk")
    if since:
        photos = photos.filter(catalog_changed_at__date__gte=since)
    done = []
    for photo in photos:
        rect = (photo.corners or {}).get("full_rect")
        if not rect or not rect.get("w"):
            continue
        done.append((photo.pk, rect))
        if dry_run:
            continue
        recrop.set_corners_mode(photo, Photo.CornersMode.KEEP)
        Photo.objects.filter(pk=photo.pk).update(pending_crop=dict(rect))
        logger.info("event=corners_unshrink photo=%s", photo.pk)
    return done
