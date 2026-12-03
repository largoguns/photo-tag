"""Colorize jobs: queue, worker run and colorized variants (docs/spec/colorize.md, 3.3–3.4).

One colorize job runs at a time: the worker polls run_next() from its own scheduler job
(max_instances=1, so it may run beside a video job), and claim_next() refuses to start
one while another is running. Each user may have a few jobs waiting or running.
"""

import logging
import time

import cv2
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from accounts.services import audit
from catalog.models import ColorizeJob, FileCleanup, Photo, PhotoVariant
from catalog.services import variant_storage
from scanner.services import colorize, images

logger = logging.getLogger("catalog")

Status = ColorizeJob.Status
MAX_ACTIVE_PER_USER = 5
MONOCHROME = (Photo.ColorMode.SEPIA, Photo.ColorMode.GRAYSCALE, Photo.ColorMode.TINTED)


class ColorizeError(Exception):
    pass


class JobCancelled(Exception):
    pass


class JobTimedOut(Exception):
    pass


def is_monochrome(photo):
    return photo.color_mode in MONOCHROME


def validated(engine, saturation):
    """(engine name, saturation) after checking them; ColorizeError otherwise."""
    try:
        engine = colorize.get_engine(engine).name
    except colorize.EngineUnavailable as exc:
        raise ColorizeError(_("Ese motor de coloreado no está disponible.")) from exc
    try:
        saturation = round(float(saturation), 2)
    except (TypeError, ValueError):
        saturation = -1
    if not colorize.SATURATION_MIN <= saturation <= colorize.SATURATION_MAX:
        raise ColorizeError(_("La intensidad del color debe estar entre 0,5 y 1,5."))
    return engine, saturation


def enqueue(user, photo, engine=None, saturation=1.0, *, batch=None, audit_it=True):
    """Queue the colorization of a monochrome photo. An active job for the same photo and
    engine is returned instead of a new one. Batches queue their photos with `batch` and
    without one audit entry each (the batch has its own)."""
    if not is_monochrome(photo):
        raise ColorizeError(_("Solo se pueden colorear fotos en blanco y negro o monocromas."))
    engine, saturation = validated(engine, saturation)
    with transaction.atomic():
        # Lock the user's row: two quick submissions cannot both pass the checks.
        get_user_model().objects.select_for_update().filter(pk=user.pk).first()
        existing = ColorizeJob.objects.filter(
            photo=photo, engine=engine, status__in=ColorizeJob.ACTIVE_STATUSES
        ).first()
        if existing is not None:
            return existing
        active = ColorizeJob.objects.filter(
            requested_by=user, status__in=ColorizeJob.ACTIVE_STATUSES
        ).count()
        if active >= MAX_ACTIVE_PER_USER:
            raise ColorizeError(
                _("Ya tienes %(count)s fotos coloreándose. Espera a que terminen.")
                % {"count": MAX_ACTIVE_PER_USER}
            )
        job = ColorizeJob.objects.create(
            photo=photo,
            engine=engine,
            options={"saturation": saturation},
            requested_by=user,
            batch=batch,
        )
    if audit_it:
        audit.log(user, "colorize.request", photo, engine=engine, saturation=saturation)
    logger.info("event=colorize_queued job=%s photo=%s engine=%s", job.pk, photo.pk, engine)
    return job


def claim_next():
    """Mark the oldest queued job as running and return it (None if busy or empty)."""
    if ColorizeJob.objects.filter(status=Status.RUNNING).exists():
        return None
    for job in ColorizeJob.objects.filter(status=Status.QUEUED).order_by("created_at", "id")[:5]:
        claimed = ColorizeJob.objects.filter(pk=job.pk, status=Status.QUEUED).update(
            status=Status.RUNNING, started_at=timezone.now(), error=""
        )
        if claimed:
            job.refresh_from_db()
            return job
    return None


def run_next():
    """Worker job: colorize the next queued photo, if any. Returns the job or None.

    Batches first queue what fits of their photos (catalog/services/colorize_batches.py).
    """
    from catalog.services import colorize_batches

    colorize_batches.feed()
    job = claim_next()
    if job is not None:
        run(job)
    return job


class _Watch:
    """Deadline and cancellation, checked between the steps of a job."""

    def __init__(self, job):
        self.job = job
        self.deadline = time.monotonic() + settings.COLORIZE_JOB_TIMEOUT_SECONDS

    def check(self):
        if time.monotonic() >= self.deadline:
            raise JobTimedOut
        if ColorizeJob.objects.filter(pk=self.job.pk, cancel_requested=True).exists():
            raise JobCancelled


def _finish(job, status, error="", variant=None):
    ColorizeJob.objects.filter(pk=job.pk).update(
        status=status, error=error, variant=variant, finished_at=timezone.now()
    )
    job.refresh_from_db()


def run(job):
    """Colorize the photo of a running job and store the result as its variant."""
    started = time.monotonic()
    watch = _Watch(job)
    try:
        image = cv2.imread(str(images.photo_path(job.photo.file_name)), cv2.IMREAD_COLOR)
        if image is None:
            raise ColorizeError(_("No se pudo leer la foto."))
        watch.check()
        try:
            engine = colorize.get_engine(job.engine)
        except colorize.EngineUnavailable as exc:
            raise ColorizeError(_("Ese motor de coloreado no está disponible.")) from exc
        saturation = float(job.options.get("saturation", 1.0))
        data = colorize.encode_jpeg(colorize.colorize(image, engine, saturation))
        watch.check()
        variant = _save_variant(job, data)
    except JobCancelled:
        _finish(job, Status.CANCELLED)
        logger.info("event=colorize_cancelled job=%s", job.pk)
        return job
    except JobTimedOut:
        _finish(job, Status.FAILED, _("Tardó demasiado y se detuvo."))
        logger.warning("event=colorize_timed_out job=%s", job.pk)
        return job
    except ColorizeError as exc:
        _finish(job, Status.FAILED, str(exc))
        logger.warning("event=colorize_failed job=%s error=%s", job.pk, exc)
        return job
    except Exception as exc:
        _finish(job, Status.FAILED, _("No se pudo colorear la foto."))
        logger.exception("event=colorize_failed job=%s error=%s", job.pk, exc)
        return job
    _finish(job, Status.DONE, variant=variant)
    logger.info(
        "event=colorize_done job=%s photo=%s seconds=%.1f",
        job.pk,
        job.photo_id,
        time.monotonic() - started,
    )
    return job


def _save_variant(job, data):
    """Store the image and create the variant, or replace the one of the same engine."""
    key, size = variant_storage.store(data)
    with transaction.atomic():
        previous = (
            PhotoVariant.objects.select_for_update()
            .filter(photo_id=job.photo_id, kind=PhotoVariant.Kind.COLORIZED, engine=job.engine)
            .first()
        )
        old_key = previous.image_key if previous else None
        variant, _created = PhotoVariant.objects.update_or_create(
            photo_id=job.photo_id,
            kind=PhotoVariant.Kind.COLORIZED,
            engine=job.engine,
            defaults={
                "options": job.options,
                "created_by_id": job.requested_by_id,
                "created_at": timezone.now(),
                "image_key": key,
                "size": size,
            },
        )
        if old_key and old_key != key and not PhotoVariant.objects.filter(image_key=old_key):
            FileCleanup.objects.create(kind=FileCleanup.Kind.PHOTO, name=old_key)
    return variant


def can_cancel(user, job):
    if not user or not user.is_authenticated:
        return False
    return user.is_catalog_admin or job.requested_by_id == user.pk


def cancel(job, user):
    """The requester or an administrator cancels a job: a queued one at once, a running
    one is asked to stop (the worker drops its result)."""
    if not can_cancel(user, job):
        raise PermissionDenied
    if job.is_active:
        audit.log(user, "colorize.cancel", job.photo, engine=job.engine)
    now = timezone.now()
    if ColorizeJob.objects.filter(pk=job.pk, status=Status.QUEUED).update(
        status=Status.CANCELLED, finished_at=now
    ):
        logger.info("event=colorize_cancelled job=%s while=queued", job.pk)
    elif ColorizeJob.objects.filter(pk=job.pk, status=Status.RUNNING).update(cancel_requested=True):
        logger.info("event=colorize_cancel_requested job=%s", job.pk)
    job.refresh_from_db()
    return job


def recover_interrupted():
    """At worker start-up: jobs left running by a restart can never finish."""
    count = ColorizeJob.objects.filter(status=Status.RUNNING).update(
        status=Status.FAILED,
        finished_at=timezone.now(),
        error=_("Interrumpido al reiniciar el servicio."),
    )
    if count:
        logger.warning("event=colorize_jobs_interrupted count=%s", count)
    return count


def can_delete_variant(user, variant):
    """Whoever made it or an administrator."""
    if not user or not user.is_authenticated:
        return False
    return user.is_catalog_admin or variant.created_by_id == user.pk


def delete_variant(variant, user):
    if not can_delete_variant(user, variant):
        raise PermissionDenied
    audit.log(user, "variant.delete", variant.photo, kind=variant.kind, engine=variant.engine)
    variant.delete()  # the worker removes the files (catalog/signals.py)


def discard_variants(photo):
    """The original image changed (turned, cropped, reprocessed): its variants no longer
    match it. They are regenerable, so they go."""
    deleted = 0
    for variant in PhotoVariant.objects.filter(photo_id=photo.pk):
        variant.delete()
        deleted += 1
    if deleted:
        logger.info("event=variants_discarded photo=%s count=%s", photo.pk, deleted)
    return deleted
