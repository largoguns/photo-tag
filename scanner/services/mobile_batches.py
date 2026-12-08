"""Batches of phone shots (docs/spec/mobile-scan.md): received by the web, fused by the
worker into one image that goes into the scans inbox as the upload's file, kept for a while
in case they have to be fused again, then deleted."""

import hashlib
import logging
import shutil
import uuid
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from accounts.services import audit
from catalog.models import MobileScanBatch, Upload
from scanner.services import external_fit, mobile_scan
from scanner.services.uploads import CHUNK, _detect_format

logger = logging.getLogger("scanner")

MIN_SHOTS, MAX_SHOTS = 3, 5
KINDS = (Upload.Kind.MOBILE_SINGLE, Upload.Kind.MOBILE_PAGE)
FORMATS = {"JPEG": ".jpg", "MPO": ".jpg", "PNG": ".png"}
MAX_SHOT_PIXELS = 200_000_000


@dataclass
class Received:
    ok: bool
    message: str
    batch: MobileScanBatch | None = None
    duplicate: bool = False


def _batch_sha(files):
    digest = hashlib.sha256()
    for uploaded in files:
        uploaded.seek(0)
        for chunk in uploaded.chunks(CHUNK):
            digest.update(chunk)
        uploaded.seek(0)
    return digest.hexdigest()


def _write(uploaded, target):
    partial = target.with_name(f".{target.name}.part")
    with partial.open("wb") as handle:
        for chunk in uploaded.chunks(CHUNK):
            handle.write(chunk)
    partial.replace(target)


def receive(user, files, kind):
    """Validate the 3 to 5 shots of one print and queue them for the worker."""
    files = list(files)
    if kind not in KINDS:
        return Received(False, _("Tipo de subida no válido."))
    if not MIN_SHOTS <= len(files) <= MAX_SHOTS:
        return Received(
            False,
            _("Hacen falta de %(min)s a %(max)s tomas de la misma foto.")
            % {"min": MIN_SHOTS, "max": MAX_SHOTS},
        )
    extensions = []
    for uploaded in files:
        if uploaded.size > settings.UPLOAD_MAX_MB * 1024 * 1024:
            return Received(
                False,
                _("Una toma supera el tamaño máximo de %(mb)s MB.")
                % {"mb": settings.UPLOAD_MAX_MB},
            )
        image_format = _detect_format(uploaded)
        if image_format not in FORMATS:
            return Received(False, _("Las tomas tienen que ser imágenes JPG o PNG."))
        extensions.append(FORMATS[image_format])
    sha = _batch_sha(files)
    existing = MobileScanBatch.objects.filter(sha256=sha).first()
    if existing is not None:
        # Sent again (a retry after a lost answer): it is already here.
        return Received(True, _("Estas tomas ya se habían subido."), existing, duplicate=True)

    token = uuid.uuid4().hex
    folder = Path(settings.MOBILE_INCOMING_DIR) / token
    folder.mkdir(parents=True, exist_ok=True)
    for index, (uploaded, extension) in enumerate(zip(files, extensions, strict=True)):
        _write(uploaded, folder / f"shot-{index + 1}{extension}")
    try:
        with transaction.atomic():
            upload = Upload.objects.create(
                user=user,
                original_name=f"mobile-{timezone.localtime():%Y%m%d-%H%M%S}.jpg",
                stored_name=f"mobile-{token}.jpg",
                kind=kind,
                sha256=sha,  # the fused image's once the worker has made it
                size=sum(uploaded.size for uploaded in files),
            )
            batch = MobileScanBatch.objects.create(
                upload=upload,
                user=user,
                kind=kind,
                sha256=sha,
                shots_received=len(files),
                shots_path=str(folder),
            )
            audit.log(user, "upload.mobile", upload, kind=kind, shots=len(files))
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return Received(True, _("En cola para procesar."), batch)


def shot_files(batch):
    folder = Path(batch.shots_path) if batch.shots_path else None
    if folder is None or not folder.is_dir():
        return []
    return sorted(
        (p for p in folder.iterdir() if p.is_file() and p.name.startswith("shot-")),
        key=lambda p: int(p.stem.split("-")[1]),
    )


def _keep_shots(batch):
    """Move the shots out of the web's incoming folder to where the worker keeps them."""
    source = Path(batch.shots_path)
    target = Path(settings.MOBILE_SHOTS_DIR) / batch.sha256
    if source == target or not source.is_dir():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        shutil.rmtree(target)
    shutil.move(str(source), target)
    batch.shots_path = str(target)
    MobileScanBatch.objects.filter(pk=batch.pk).update(shots_path=batch.shots_path)


def _fail(batch, code):
    from scanner.services.pipeline import _notify_upload

    MobileScanBatch.objects.filter(pk=batch.pk).update(
        status=MobileScanBatch.Status.FAILED, error=code
    )
    Upload.objects.filter(pk=batch.upload_id).update(status=Upload.Status.FAILED)
    _notify_upload(batch.upload)


def fuse(batch):
    """Fuse the shots of `batch` into its upload's file in the inbox."""
    paths = shot_files(batch)
    if len(paths) < 1:
        raise mobile_scan.MobileScanError("missing")
    result = mobile_scan.fuse_files(paths, batch.kind)
    data = mobile_scan.encode(result.image)
    sha = hashlib.sha256(data).hexdigest()
    inbox = Path(settings.SCANS_INBOX_DIR)
    inbox.mkdir(parents=True, exist_ok=True)
    # The pipeline finds the upload by the hash of the file it picks up.
    Upload.objects.filter(pk=batch.upload_id).update(sha256=sha, size=len(data))
    partial = inbox / f".{batch.upload.stored_name}.part"
    partial.write_bytes(data)
    partial.replace(inbox / batch.upload.stored_name)
    MobileScanBatch.objects.filter(pk=batch.pk).update(
        status=MobileScanBatch.Status.FUSED,
        shots_used=result.shots_used,
        glare_percent=result.glare_percent,
        warnings=result.warnings,
        error="",
        seconds=result.seconds,
    )
    logger.info(
        "event=mobile_scan_fused batch=%s shots=%d used=%d glare=%.1f warnings=%s seconds=%.1f",
        batch.pk,
        batch.shots_received,
        result.shots_used,
        result.glare_percent,
        ",".join(result.warnings) or "-",
        result.seconds,
    )
    return result


def run_next():
    """Fuse the oldest batch received (one per call, like the scanner's queue)."""
    batch = (
        MobileScanBatch.objects.filter(status=MobileScanBatch.Status.RECEIVED)
        .select_related("upload")
        .order_by("created_at", "pk")
        .first()
    )
    if batch is None:
        return None
    claimed = MobileScanBatch.objects.filter(
        pk=batch.pk, status=MobileScanBatch.Status.RECEIVED
    ).update(status=MobileScanBatch.Status.RUNNING)
    if not claimed:
        return None
    try:
        _keep_shots(batch)
        fuse(batch)
    except mobile_scan.MobileScanError as exc:
        logger.info("event=mobile_scan_failed batch=%s code=%s", batch.pk, exc.code)
        _fail(batch, exc.code)
    except (external_fit.NotAnImage, external_fit.TooManyPixels):
        _fail(batch, "unreadable")
    except Exception:
        logger.exception("event=mobile_scan_failed batch=%s", batch.pk)
        _fail(batch, "error")
    batch.refresh_from_db()
    return batch


def run_pending(limit=3):
    done = []
    for _index in range(limit):
        batch = run_next()
        if batch is None:
            break
        done.append(batch)
    return done


def recover():
    """Batches left half-fused by a restart go back to the queue."""
    return MobileScanBatch.objects.filter(status=MobileScanBatch.Status.RUNNING).update(
        status=MobileScanBatch.Status.RECEIVED
    )


def purge_shots(now=None):
    """Delete the shots kept longer than MOBILE_SCAN_KEEP_SHOTS_DAYS (the fused image, the
    scan's original, stays)."""
    now = now or timezone.now()
    limit = now - timedelta(days=settings.MOBILE_SCAN_KEEP_SHOTS_DAYS)
    purged = 0
    for batch in MobileScanBatch.objects.filter(
        created_at__lt=limit,
        shots_deleted_at__isnull=True,
        status__in=[MobileScanBatch.Status.FUSED, MobileScanBatch.Status.FAILED],
    ):
        if batch.shots_path:
            shutil.rmtree(batch.shots_path, ignore_errors=True)
        MobileScanBatch.objects.filter(pk=batch.pk).update(shots_path="", shots_deleted_at=now)
        purged += 1
    if purged:
        logger.info("event=mobile_shots_purged batches=%d", purged)
    return purged


def batch_for_scan(scan):
    return (
        MobileScanBatch.objects.filter(upload__scan=scan).select_related("upload").first()
        if scan.pk
        else None
    )


def refuse(scan, target):
    """Fuse the kept shots of a phone scan again into `target` (process_scans --force).
    Returns the batch, or None if the shots are no longer kept."""
    batch = batch_for_scan(scan)
    paths = shot_files(batch) if batch else []
    if not paths:
        return None
    result = mobile_scan.fuse_files(paths, batch.kind)
    partial = target.with_name(f".{target.name}.part")
    partial.write_bytes(mobile_scan.encode(result.image))
    partial.replace(target)
    MobileScanBatch.objects.filter(pk=batch.pk).update(
        shots_used=result.shots_used,
        glare_percent=result.glare_percent,
        warnings=result.warnings,
        seconds=result.seconds,
    )
    batch.refresh_from_db()
    return batch


def messages(batch):
    """Translated texts of a batch's error or warnings, for «Mis subidas»."""
    if batch.status == MobileScanBatch.Status.FAILED:
        return [mobile_scan.warning_text(batch.error)]
    return [mobile_scan.warning_text(code) for code in batch.warnings]
