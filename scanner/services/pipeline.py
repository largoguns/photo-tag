"""End-to-end processing of the scans inbox (spec sections 3.2-3.4)."""

import hashlib
import logging
import math
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from catalog.models import Face, Photo, Scan, Upload
from catalog.services import archive, photo_origin
from catalog.services.voting import refresh_photo_status
from scanner.services import (
    color,
    corners,
    cropping,
    dedupe,
    embeddings,
    faces,
    images,
    orientation,
    scene,
    uploads,
)
from scanner.services.color import ColorResult

logger = logging.getLogger("scanner")

SUPPORTED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}
# Files modified more recently than this may still be being copied to the inbox.
SETTLE_SECONDS = 5
# Overlap above which a newly detected face duplicates a kept one on reprocessing.
FACE_DUPLICATE_IOU = 0.3
# A face detected again over one that was quitted («Limpiar caras», «No sugerir esta cara»)
# inherits it, so the faces cleaned up do not come back after reprocessing or recropping.
FACE_IGNORED_IOU = 0.5


class ScanError(Exception):
    pass


@dataclass
class ProcessedPhoto:
    crop: cropping.Crop
    faces: list[faces.DetectedFace]
    rotation: int = 0  # clockwise degrees applied to fix a sideways/upside-down photo
    color: ColorResult | None = None
    corners: dict = field(default_factory=dict)  # Photo.corners (rounded-corners.md)


def sha256_of(data):
    return hashlib.sha256(data).hexdigest()


def decode_image(data):
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ScanError("Unreadable image")
    return image


def photo_file_name(sha, index):
    return f"{sha[:12]}_{index:02d}.jpg"


def inbox_files():
    inbox = Path(settings.SCANS_INBOX_DIR)
    if not inbox.is_dir():
        return []
    now = time.time()
    return sorted(
        p
        for p in inbox.iterdir()
        if p.is_file()
        and p.suffix.lower() in SUPPORTED_EXTENSIONS
        and now - p.stat().st_mtime >= SETTLE_SECONDS
    )


def _unique_destination(directory, name, sha):
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / name
    if target.exists():
        target = directory / f"{Path(name).stem}_{sha[:8]}{Path(name).suffix}"
    counter = 1
    while target.exists():
        target = directory / f"{Path(name).stem}_{sha[:8]}_{counter}{Path(name).suffix}"
        counter += 1
    return target


def _move_to_processed(path, sha):
    target = _unique_destination(Path(settings.SCANS_PROCESSED_DIR), path.name, sha)
    shutil.move(str(path), target)
    return target


SINGLE_KINDS = (Upload.Kind.SINGLE, Upload.Kind.MOBILE_SINGLE)
MOBILE_SOURCE = "mobile"
A4_RATIO, A4_TOLERANCE = 1.41, 0.1  # an A4 page, long side over short side
CAMERA_SINGLE = "camera_single"  # Upload.notice: uploaded as a scan, treated as single
SMALL_SINGLE = "small_single"  # … too small to be a scanned page (rule 4b)


def a4_page(image):
    """Does the image have the shape of an A4 page (either way round)?"""
    height, width = image.shape[:2]
    ratio = max(width, height) / max(1, min(width, height))
    return abs(ratio - A4_RATIO) <= A4_TOLERANCE


def _mobile_reasons(batch):
    """A phone scan with much glare left goes to review (docs/spec/mobile-scan.md)."""
    from scanner.services.mobile_scan import REVIEW_GLARE

    if batch is not None and batch.glare_percent > REVIEW_GLARE:
        return [{"code": "mobile_glare", "percent": round(batch.glare_percent)}]
    return []


def whole_image(image):
    """A single uploaded photo: no cropping, the whole image is the photo."""
    height, width = image.shape[:2]
    crop = cropping.Crop(image=image, center=(width / 2, height / 2), size=(width, height), angle=0)
    return cropping.CropResult(crops=[crop])


def analyse(image, single=False, mobile_page=False):
    """Crop the photos of a scan (or take a single photo whole) and detect faces.
    `mobile_page`: an album page from the phone (docs/spec/mobile-scan.md), whose background
    is estimated; if no photo is found on it, the whole page is kept and sent to review."""
    if single:
        result = whole_image(image)
    else:
        result = cropping.split_scan(
            image,
            min_area_ratio=settings.MIN_PHOTO_AREA_RATIO,
            inset=settings.CROP_INSET_PX,
            background="estimate" if mobile_page else "lid",
        )
        if mobile_page and not result.crops:
            reasons = [r for r in result.review_reasons if r.get("code") != "photo_count"]
            result = whole_image(image)
            result.review_reasons = [*reasons, {"code": "mobile_unsplit"}]
    reasons = list(result.review_reasons)
    # Rounded corners are only looked for, as information: never filled nor cropped on
    # their own (fix-corners-on-demand-checkbox.md, 3). Not for single photos nor phone
    # pages, whose background is not the lid.
    lid = None if single or mobile_page else result.lid
    processed = []
    for crop in result.crops:
        corners_info = {}
        if lid is not None and crop.raw is not None:
            treated = corners.treat(
                crop.raw, settings.CROP_INSET_PX, lid, mode=corners.KEEP, image=crop.image
            )
            corners_info = treated.corners
            reasons += [r for r in treated.reasons if r not in reasons]
        processed.append(_oriented(crop, reasons, corners_info))
    return processed, reasons


def _fill_item(item, lid, filler):
    """Fill the rounded corners of an automatic crop whose photo was filled on demand
    (its crop was turned by `item.rotation` after cutting)."""
    raw = item.crop.raw
    if raw is None or not item.corners.get("rounded"):
        return
    treated = corners.treat(raw, settings.CROP_INSET_PX, lid, filler=filler, detect=_face_boxes)
    if not treated.corners.get("filled_with"):
        return
    image = treated.image
    if item.rotation:
        image = orientation.rotate(image, item.rotation)
    item.crop.image = image
    item.corners = treated.corners
    item.faces = _detect(image)


def _face_boxes(image):
    return corners.face_boxes(_detect(image))


def _oriented(crop, reasons, corners_info):
    """The processed photo of a crop: turned upright, with its faces and colour."""
    found = orientation.detect_rotation(crop.image)
    if found.degrees:
        crop.image = orientation.rotate(crop.image, found.degrees)
    if found.uncertain and {"code": "orientation"} not in reasons:
        reasons.append({"code": "orientation"})
    return ProcessedPhoto(
        crop=crop,
        faces=_detect(crop.image),
        rotation=found.degrees,
        color=color.classify(crop.image),
        corners=corners_info,
    )


def _detect(image):
    return faces.detect_faces(image, settings.YUNET_MODEL_PATH, settings.FACE_SCORE_THRESHOLD)


def _reorient(item, degrees):
    """Rotate a processed photo to an absolute orientation (e.g. a manual one to keep)."""
    delta = (degrees - item.rotation) % 360
    if delta:
        item.crop.image = orientation.rotate(item.crop.image, delta)
        item.faces = _detect(item.crop.image)
        item.rotation = degrees % 360


def _fingerprint(photo, image):
    """Store the perceptual hash; return the id of an earlier near-identical photo, if any."""
    photo.phash = dedupe.dhash(image)
    duplicate = dedupe.find_duplicate(dedupe.hash_variants(image), exclude_pk=photo.pk)
    if duplicate and not photo.duplicate_of_id:
        photo.duplicate_of_id = duplicate
    Photo.objects.filter(pk=photo.pk).update(phash=photo.phash, duplicate_of=photo.duplicate_of_id)
    return duplicate


def _flag_duplicates(scan, duplicates):
    reasons = [
        r for r in scan.review_reasons if not (isinstance(r, dict) and r.get("code") == "duplicate")
    ]
    reasons += [{"code": "duplicate", "photo": pk} for pk in duplicates]
    if duplicates:
        Scan.objects.filter(pk=scan.pk).update(
            needs_review=True, reviewed=False, review_reasons=reasons
        )
        scan.needs_review, scan.review_reasons = True, reasons


def _warm_avatars(photos):
    """Face avatars ready before the first visit (catalog/services/image_cache.py)."""
    from catalog.services import image_cache

    for photo in photos:
        image_cache.warm_faces(photo)


def _write_files(sha, processed):
    names = []
    for index, item in enumerate(processed):
        name = photo_file_name(sha, index)
        images.save_photo(item.crop.image, name)
        images.make_thumbnails(name)
        names.append(name)
    return names


def create_photo(scan, item, index, name, **extra):
    """A new photo of `scan` from a processed crop (its files already written), with its
    automatically detected faces."""
    photo = Photo.objects.create(
        scan=scan,
        file_name=name,
        index=index,
        width=item.crop.image.shape[1],
        height=item.crop.image.shape[0],
        angle=round(item.crop.angle, 2),
        crop_rect=item.crop.rect,
        rotation=item.rotation,
        color_mode=item.color.mode,
        color_metrics=item.color.metrics,
        needs_restore=color.needs_restore(item.color.mode, item.color.metrics),
        corners=item.corners,
        **extra,
    )
    _create_faces(photo, item.faces)
    return photo


def _create_faces(photo, detected, ignored=()):
    """New automatic faces. `ignored`: [(box, ignored_by_id, ignored_at)] of the faces that
    were ignored before, in the new photo's coordinates: one detected over any of them
    (IoU ≥ FACE_IGNORED_IOU) comes back ignored, by the same admin and at the same time."""
    faces = []
    for f in detected:
        face = Face(photo=photo, x=f.x, y=f.y, w=f.w, h=f.h, score=f.score, source=Face.Source.AUTO)
        box = (f.x, f.y, f.w, f.h)
        best = max(ignored, key=lambda old: _iou(box, old[0]), default=None)
        if best is not None and _iou(box, best[0]) >= FACE_IGNORED_IOU:
            face.ignored, face.ignored_by_id, face.ignored_at = True, best[1], best[2]
        faces.append(face)
    Face.objects.bulk_create(faces)


def _embed_photos(pairs):
    """Compute face embeddings and the scene fingerprint with the crops still in memory.

    Runs after commit; whatever fails here is filled later by the worker's periodic jobs.
    """
    for image, photo in pairs:
        scene.fingerprint(image, photo)
        missing = photo.faces.filter(
            embedding__isnull=True, status__in=[Face.Status.ACTIVE, Face.Status.PROPOSED]
        )
        embeddings.embed_faces(image, list(missing))


def process_file(path):
    """Process one scan from the inbox. Returns the new Scan, or None if already known."""
    archive.ensure_writable()  # without the archive the scan waits in the inbox
    path = Path(path)
    data = path.read_bytes()
    sha = sha256_of(data)
    upload = uploads.pending_upload_for(sha)
    try:
        scan = _process(path, data, sha, upload)
    except Exception:
        if upload is not None:
            Upload.objects.filter(pk=upload.pk).update(status=Upload.Status.FAILED)
            _notify_upload(upload)
        raise
    if upload is not None:
        _notify_upload(upload)
    return scan


def _notify_upload(upload):
    """Tell whoever scanned it from the web that the result is ready (never fails)."""
    from notifications.services.scans import notify_upload_finished

    try:
        notify_upload_finished(upload)
    except Exception:
        logger.exception("event=upload_notification_failed upload=%s", upload.pk)


def _score_photos(photos):
    from gamification.services import scoring

    for photo in photos:
        scoring.photo_added(photo)


def _process(path, data, sha, upload):
    if Scan.objects.filter(sha256=sha).exists():
        if upload is not None:
            Upload.objects.filter(pk=upload.pk).update(status=Upload.Status.DUPLICATE)
        target = _move_to_processed(path, sha)
        logger.info(
            "event=scan_skipped reason=duplicate file=%s sha=%s moved_to=%s",
            path.name,
            sha[:12],
            target.name,
        )
        return None

    started = time.monotonic()
    kind = upload.kind if upload is not None else Upload.Kind.SCAN
    batch = getattr(upload, "mobile_batch", None) if upload is not None else None
    image = decode_image(data)
    # How it came in (fix-photo-origin-detection.md), from the original before re-encoding.
    camera = ""
    if upload is not None and batch is None and kind not in photo_origin.MOBILE_KINDS:
        camera = photo_origin.camera(data)
    size = (image.shape[1], image.shape[0])
    asked = kind  # the origin's reason says why, not the kind it ends up with
    notice = ""
    if upload is not None and kind == Upload.Kind.SCAN and batch is None:
        # A digital file uploaded as a scan: a single photo, not cropped.
        if camera and not a4_page(image):
            kind, notice = Upload.Kind.SINGLE, CAMERA_SINGLE
        elif not camera and photo_origin.small(size):
            kind, notice = Upload.Kind.SINGLE, SMALL_SINGLE
    origin, origin_reason = photo_origin.detect(
        MOBILE_SOURCE if batch else "", asked if upload is not None else None, camera, size
    )
    processed, reasons = analyse(
        image, single=kind in SINGLE_KINDS, mobile_page=kind == Upload.Kind.MOBILE_PAGE
    )
    reasons += _mobile_reasons(batch)
    images.save_preview(image, sha)  # context around each photo in the crop editor
    names = _write_files(sha, processed)
    target = _unique_destination(Path(settings.SCANS_PROCESSED_DIR), path.name, sha)
    created = []
    try:
        with transaction.atomic():
            scan = Scan.objects.create(
                sha256=sha,
                file_name=target.name,
                needs_review=bool(reasons),
                review_reasons=reasons,
                uploaded_by=upload.user if upload else None,
                width=image.shape[1],
                height=image.shape[0],
                source=MOBILE_SOURCE if batch else "",
                shots=batch.shots_used if batch else None,
                origin=origin,
                origin_reason=origin_reason,
            )
            if upload is not None:
                changed = {"kind": kind, "notice": notice} if notice else {}
                Upload.objects.filter(pk=upload.pk).update(
                    status=Upload.Status.PROCESSED, scan=scan, **changed
                )
            for index, (item, name) in enumerate(zip(processed, names, strict=True)):
                created.append((item.crop.image, create_photo(scan, item, index, name)))
            duplicates = [d for image, photo in created if (d := _fingerprint(photo, image))]
            _flag_duplicates(scan, duplicates)
    except Exception:
        for name in names:
            images.delete_photo_files(name)
        raise
    shutil.move(str(path), target)
    _embed_photos(created)
    _score_photos(photo for _image, photo in created)
    _warm_avatars(photo for _image, photo in created)
    logger.info(
        "event=scan_processed file=%s sha=%s photos=%d faces=%d needs_review=%s seconds=%.1f",
        path.name,
        sha[:12],
        len(processed),
        sum(len(p.faces) for p in processed),
        scan.needs_review,
        time.monotonic() - started,
    )
    return scan


def process_inbox(skip=None):
    """Process every settled scan in the inbox. `skip` collects files that failed."""
    results = []
    if not archive.available():  # paused: the scans wait in the inbox until it is back
        return results
    for path in inbox_files():
        key = (path.name, path.stat().st_mtime, path.stat().st_size)
        if skip is not None and key in skip:
            continue
        try:
            results.append(process_file(path))
        except archive.ArchiveUnavailable:
            logger.warning("event=scans_paused reason=archive_unavailable")
            break
        except Exception as exc:
            logger.exception("event=scan_failed file=%s error=%s", path.name, exc)
            if skip is not None:
                skip.add(key)
    return [scan for scan in results if scan]


# ---------------------------------------------------------------------------
# Reprocessing (--force)
# ---------------------------------------------------------------------------


def find_scan(identifier):
    """Locate a scan by hash (or hash prefix) or by file name."""
    identifier = str(identifier).strip()
    name = Path(identifier).name
    scan = Scan.objects.filter(file_name=name).first()
    if scan:
        return scan
    if len(identifier) >= 6:
        matches = list(Scan.objects.filter(sha256__startswith=identifier.lower())[:2])
        if len(matches) == 1:
            return matches[0]
    for directory in (settings.SCANS_INBOX_DIR, settings.SCANS_PROCESSED_DIR):
        candidate = Path(directory) / name
        if candidate.is_file():
            return Scan.objects.filter(sha256=sha256_of(candidate.read_bytes())).first()
    return None


def _source_file(scan):
    for directory in (settings.SCANS_PROCESSED_DIR, settings.SCANS_INBOX_DIR):
        candidate = Path(directory) / scan.file_name
        if candidate.is_file():
            return candidate
    raise ScanError(f"Original file for scan {scan.sha256[:12]} not found")


def _match_photos(old_photos, processed):
    """Pair each new crop with the old photo at the same place on the scan (or None)."""
    remaining = list(old_photos)
    matches = []
    for item in processed:
        (cx, cy), (w, h) = item.crop.center, item.crop.size
        tolerance = 0.25 * min(w, h)
        best, best_distance = None, tolerance
        for old in remaining:
            rect = old.crop_rect or {}
            if "cx" not in rect:
                continue
            distance = math.hypot(rect["cx"] - cx, rect["cy"] - cy)
            if distance <= best_distance:
                best, best_distance = old, distance
        if best is not None:
            remaining.remove(best)
        matches.append(best)
    return matches, remaining


def _iou(a, b):
    ax1, ay1, bx1, by1 = a[0] + a[2], a[1] + a[3], b[0] + b[2], b[1] + b[3]
    iw = max(0, min(ax1, bx1) - max(a[0], b[0]))
    ih = max(0, min(ay1, by1) - max(a[1], b[1]))
    inter = iw * ih
    union = a[2] * a[3] + b[2] * b[3] - inter
    return inter / union if union else 0.0


def _refresh_faces(photo, old_size, detected):
    """Keep faces with human input (rescaled), replace untouched automatic ones."""
    sx, sy = photo.width / old_size[0], photo.height / old_size[1]
    kept, ignored = [], []
    for face in photo.faces.all():
        touched = face.person_id or face.source == Face.Source.MANUAL or face.proposals.exists()
        face.x = min(round(face.x * sx), photo.width - 1)
        face.y = min(round(face.y * sy), photo.height - 1)
        face.w = max(1, min(round(face.w * sx), photo.width - face.x))
        face.h = max(1, min(round(face.h * sy), photo.height - face.y))
        if not touched:
            if face.ignored:  # detected again here, it stays ignored
                ignored.append(
                    ((face.x, face.y, face.w, face.h), face.ignored_by_id, face.ignored_at)
                )
            face.delete()
            continue
        face.embedding = None  # the crop changed: recompute
        face.landmarks = face.sharpness = None
        face.save(update_fields=["x", "y", "w", "h", "embedding", "landmarks", "sharpness"])
        kept.append((face.x, face.y, face.w, face.h))
    fresh = [
        f for f in detected if all(_iou((f.x, f.y, f.w, f.h), k) < FACE_DUPLICATE_IOU for k in kept)
    ]
    _create_faces(photo, fresh, ignored)


def _discard_variants(photo):
    """A reprocessed photo is a new image: its colorized versions no longer match it."""
    from catalog.services.colorize_jobs import discard_variants

    discard_variants(photo)


def _inside(point, rect):
    """Is `point` inside the rotated rectangle `rect` (crop_rect dict)?"""
    r = math.radians(-rect["angle"])
    dx, dy = point[0] - rect["cx"], point[1] - rect["cy"]
    u = dx * math.cos(r) - dy * math.sin(r)
    v = dx * math.sin(r) + dy * math.cos(r)
    return abs(u) <= rect["w"] / 2 and abs(v) <= rect["h"] / 2


def _manual_item(image, photo, lid=None, filler=None):
    """Processed photo rebuilt from a crop fixed by hand (turned later, like the others),
    with the lid in its corners filled if it is in fill mode (rounded-corners.md)."""
    from scanner.services.recrop import cut, inset

    rect = photo.crop_rect
    corners_info = {}
    if photo.crop_quad:
        crop_image = cut(image, {"quad": photo.crop_quad}, 0, 0)
    else:
        crop_image = cut(image, rect, inset(photo), 0)
        if lid is not None and photo.corners_mode == Photo.CornersMode.FILL:
            treated = corners.treat(
                cut(image, rect, 0, 0),
                inset(photo),
                lid,
                filler=filler,
                detect=_face_boxes,
                image=crop_image,
            )
            crop_image, corners_info = treated.image, treated.corners
        elif photo.corners_mode in (Photo.CornersMode.CROP, Photo.CornersMode.KEEP):
            # Its rectangle already leaves the gaps out, or they are left as they are.
            corners_info = photo.corners
    crop = cropping.Crop(
        image=crop_image,
        center=(rect["cx"], rect["cy"]),
        size=(rect["w"], rect["h"]),
        angle=rect["angle"],
    )
    return ProcessedPhoto(
        crop=crop,
        faces=_detect(crop_image),
        rotation=0,
        color=color.classify(crop_image),
        corners=corners_info,
    )


def reprocess(scan):
    """Re-run cropping for a known scan, preserving photos (and their votes) that still exist."""
    source = _source_file(scan)
    kinds = set(scan.uploads.values_list("kind", flat=True))
    batch = None
    if scan.source == MOBILE_SOURCE:
        from scanner.services import mobile_batches

        # The shots, while they are kept, are fused again; otherwise the fused image is used.
        batch = mobile_batches.refuse(scan, source) or mobile_batches.batch_for_scan(scan)
        if batch is not None:
            scan.shots = batch.shots_used
    image = decode_image(source.read_bytes())
    processed, reasons = analyse(
        image,
        single=bool(kinds & set(SINGLE_KINDS)),
        mobile_page=Upload.Kind.MOBILE_PAGE in kinds,
    )
    reasons += _mobile_reasons(batch)
    images.save_preview(image, scan.sha256)
    scan.width, scan.height = image.shape[1], image.shape[0]
    try:
        photo_origin.assign(scan, *photo_origin.detect_scan(scan))  # never a manual one
    except photo_origin.Unreadable:
        logger.warning("event=origin_exif_unreadable scan=%s", scan.pk)
    old_photos = list(scan.photos.all())
    # Crops fixed by hand (or cropped inwards to leave the corners out) are kept as they
    # are; automatic crops over them are dropped.
    manual = [
        p
        for p in old_photos
        if (p.crop_manual or p.corners_mode == Photo.CornersMode.CROP) and p.crop_rect.get("w")
    ]
    processed = [
        item
        for item in processed
        if not any(_inside(item.crop.center, p.crop_rect) for p in manual)
    ]
    matches, unmatched = _match_photos([p for p in old_photos if p not in manual], processed)
    pairs = list(zip(processed, matches, strict=True))
    lid_scan = not (kinds & set(SINGLE_KINDS)) and scan.source != MOBILE_SOURCE
    # Photos filled on demand keep their fill (fix-corners-on-demand-checkbox.md, 3).
    refill = [
        (item, old)
        for item, old in pairs
        if old is not None and old.corners_mode == Photo.CornersMode.FILL
    ]
    lid = cropping.lid_reference(image) if (manual or refill) and lid_scan else None
    with corners.Filler() as filler:
        pairs += [(_manual_item(image, p, lid, filler), p) for p in manual]
        if lid is not None:
            for item, _old in refill:
                _fill_item(item, lid, filler)
    rects = [(item.crop.center, item.crop.size, item.crop.angle) for item, _ in pairs]
    by_rect = {id(rect): pair for rect, pair in zip(rects, pairs, strict=True)}
    ordered = [by_rect[id(rect)] for rect in cropping.reading_order(rects)]
    processed, matches = [p[0] for p in ordered], [p[1] for p in ordered]
    # Kept photos keep their current orientation (it may have been fixed by hand).
    for item, old in zip(processed, matches, strict=True):
        if old is not None:
            _reorient(item, old.rotation)

    for old in old_photos:
        images.delete_photo_files(old.file_name)
    names = _write_files(scan.sha256, processed)
    refreshed = []

    with transaction.atomic():
        for old in unmatched:
            from gamification.services import scoring

            scoring.photo_removed(old, deleted=True)
            old.delete()
        # Free the (scan, index) slots before reassigning indices.
        for old in old_photos:
            if old not in unmatched:
                Photo.objects.filter(pk=old.pk).update(index=1000 + old.index)
        now = timezone.now()
        for index, (item, name, old) in enumerate(zip(processed, names, matches, strict=True)):
            height, width = item.crop.image.shape[:2]
            if old is None:
                refreshed.append((item.crop.image, create_photo(scan, item, index, name)))
                continue
            old_size = (old.width, old.height)
            old.file_name, old.index, old.width, old.height = name, index, width, height
            old.angle = round(item.crop.angle, 2)
            old.crop_rect = item.crop.rect
            old.corners = item.corners
            if old.corners_mode != Photo.CornersMode.CROP and not item.corners.get("filled_with"):
                old.corners_mode = Photo.CornersMode.KEEP  # nothing filled: nothing to keep
            old.catalog_changed_at = now
            color.assign(old, item.color)
            old.save()
            _refresh_faces(old, old_size, item.faces)
            _discard_variants(old)
            refresh_photo_status(old)
            refreshed.append((item.crop.image, old))

        scan.needs_review = bool(reasons)
        scan.review_reasons = reasons
        scan.reviewed = False
        scan.processed_at = now
        scan.save()
        duplicates = [d for image, photo in refreshed if (d := _fingerprint(photo, image))]
        _flag_duplicates(scan, duplicates)

    _embed_photos(refreshed)
    _score_photos(photo for _image, photo in refreshed)
    _warm_avatars(photo for _image, photo in refreshed)
    logger.info(
        "event=scan_reprocessed sha=%s photos=%d kept=%d removed=%d needs_review=%s",
        scan.sha256[:12],
        len(processed),
        sum(1 for m in matches if m),
        len(unmatched),
        scan.needs_review,
    )
    return scan
