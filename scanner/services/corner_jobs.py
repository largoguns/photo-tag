"""Worker side of the rounded corners (docs/spec/rounded-corners.md): the corners filled
with TELEA are filled again with LaMa once it is there, and the photos cropped inwards
by hand are proposed to recover their whole print («Recuperar bordes»)."""

import logging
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
# TELEA → LaMa (at night)
# ---------------------------------------------------------------------------


def refill_telea(limit=20):
    """Worker job (nightly): the corners filled with TELEA (LaMa was not there), filled
    again with LaMa. Same crop and faces: only the corners change; the versions stay."""
    if not corners.lama_available():
        return 0
    photos = _rect_photos().filter(
        corners__filled_with="telea", corners_mode=Photo.CornersMode.FILL
    )
    done = 0
    with corners.Filler() as filler:
        for photo in photos.select_related("scan")[:limit]:
            try:
                image = pipeline.decode_image(pipeline._source_file(photo.scan).read_bytes())
                _crop, flat, info = recrop._cut_with_corners(
                    photo, image, photo.crop_rect, recrop.inset(photo), filler=filler
                )
            except Exception:
                logger.exception("event=corners_refill_failed photo=%s", photo.pk)
                continue
            if info.get("filled_with") != "lama":
                continue
            turned = orientation.rotate(flat, photo.rotation)
            if (turned.shape[1], turned.shape[0]) != (photo.width, photo.height):
                continue  # the crop changed meanwhile: left for «Volver a recortar»
            images.save_photo(turned, photo.file_name)
            images.make_thumbnails(photo.file_name)
            Photo.objects.filter(pk=photo.pk).update(
                corners=info, image_version=photo.image_version + 1
            )
            done += 1
            logger.info("event=corners_refilled photo=%s", photo.pk)
    cleanup_previews()
    return done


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
        .filter(corners_mode=Photo.CornersMode.FILL, crop_rect__has_key="w")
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
