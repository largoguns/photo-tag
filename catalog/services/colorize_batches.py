"""Colorize batches: the monochrome photos of an event or a selection, a few at a time.

A batch keeps the photos still to queue. On every worker tick, feed() queues as many of
them as its creator has room for (colorize_jobs.MAX_ACTIVE_PER_USER), so a batch never
takes more than that from the queue and single requests of other users interleave
(docs/spec/colorize.md, 4.3 and section 12).
"""

import logging

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from accounts.services import audit
from catalog.models import ColorizeBatch, ColorizeJob, Photo, PhotoVariant
from catalog.services import colorize_jobs
from catalog.services.colorize_jobs import MAX_ACTIVE_PER_USER, MONOCHROME, ColorizeError

logger = logging.getLogger("catalog")

FINISHED = (ColorizeJob.Status.DONE, ColorizeJob.Status.FAILED, ColorizeJob.Status.CANCELLED)


def candidates(photos, engine):
    """Of `photos` (in their order), the visible monochrome ones without a variant of
    `engine`: a batch never makes again what already exists."""
    ids = [photo.pk for photo in photos]
    done = set(
        PhotoVariant.objects.filter(
            photo_id__in=ids, kind=PhotoVariant.Kind.COLORIZED, engine=engine
        ).values_list("photo_id", flat=True)
    )
    eligible = set(
        Photo.objects.visible()
        .filter(pk__in=ids, color_mode__in=MONOCHROME)
        .values_list("pk", flat=True)
    )
    return [photo for photo in photos if photo.pk in eligible and photo.pk not in done]


def photos_of_event(event_type, description):
    """The photos of an event, as its page shows them."""
    from videos.services.sources import event as event_source

    found = event_source.select(event_type, description)
    return event_source.in_order(found.photos + found.duplicates)


def create(user, photos, label, engine=None, saturation=1.0, retouch=None):
    """A new batch with the candidates among `photos`. ColorizeError if there are none."""
    if not user.is_catalog_admin:
        raise PermissionDenied
    engine, saturation = colorize_jobs.validated(engine, saturation, user)
    chosen = candidates(photos, engine)
    if not chosen:
        raise ColorizeError(_("No hay fotos en blanco y negro o monocromas sin versión en color."))
    batch = ColorizeBatch.objects.create(
        created_by=user,
        label=label[:255],
        engine=engine,
        options={"saturation": saturation, **(retouch or colorize_jobs.retouch_options())},
        pending=[photo.pk for photo in chosen],
        total=len(chosen),
    )
    audit.log(user, "colorize.batch", batch, label=batch.label, count=batch.total)
    logger.info("event=colorize_batch_created batch=%s photos=%s", batch.pk, batch.total)
    return batch


def feed():
    """Worker: queue the pending photos of active batches while their creators have room."""
    queued = 0
    for batch_id in ColorizeBatch.objects.filter(status=ColorizeBatch.Status.ACTIVE).values_list(
        "pk", flat=True
    ):
        queued += _feed_one(batch_id)
    return queued


def _feed_one(batch_id):
    with transaction.atomic():
        batch = (
            ColorizeBatch.objects.select_for_update()
            .select_related("created_by")
            .filter(pk=batch_id, status=ColorizeBatch.Status.ACTIVE)
            .first()
        )
        if batch is None:
            return 0
        user = batch.created_by
        pending = list(batch.pending)
        queued = 0
        if user is not None and user.is_active:
            operation = (
                ColorizeJob.Operation.RESTORE
                if batch.operation == "restore"
                else ColorizeJob.Operation.COLORIZE
            )
            room = (
                MAX_ACTIVE_PER_USER
                - ColorizeJob.objects.filter(
                    requested_by=user,
                    operation=operation,
                    status__in=ColorizeJob.ACTIVE_STATUSES,
                ).count()
            )
            while pending and room > 0:
                photo = Photo.objects.filter(pk=pending.pop(0)).first()
                if not _queue(batch, user, photo):
                    batch.skipped += 1
                    continue
                queued += 1
                room -= 1
        else:  # nobody to queue them for
            batch.skipped += len(pending)
            pending = []
        batch.pending = pending
        active = batch.jobs.filter(status__in=ColorizeJob.ACTIVE_STATUSES).exists()
        if not pending and not active:
            batch.status = ColorizeBatch.Status.DONE
            batch.finished_at = timezone.now()
        batch.save(update_fields=["pending", "skipped", "status", "finished_at"])
    if queued:
        logger.info("event=colorize_batch_fed batch=%s queued=%s", batch.pk, queued)
    return queued


def _queue(batch, user, photo):
    """Queue one photo of the batch; False when it has to be skipped."""
    if photo is None or photo.discarded:
        return False
    if batch.operation == "restore":
        job = colorize_jobs.enqueue_restore(user, photo, batch.options, batch=batch, audit_it=False)
        return job.batch_id == batch.pk
    try:
        job = colorize_jobs.enqueue(
            user,
            photo,
            engine=batch.engine,
            saturation=batch.options.get("saturation", 1.0),
            batch=batch,
            audit_it=False,
            retouch=colorize_jobs.retouch_options(
                batch.options.get("clean", True), batch.options.get("skin", True)
            ),
        )
    except ColorizeError:  # no longer monochrome, engine gone…
        return False
    return job.batch_id == batch.pk  # an active job of someone else: already on its way


def cancel(batch, user):
    """An administrator stops a batch: nothing more is queued and its jobs are cancelled."""
    if not user.is_catalog_admin:
        raise PermissionDenied
    with transaction.atomic():
        batch = ColorizeBatch.objects.select_for_update().get(pk=batch.pk)
        if batch.status != ColorizeBatch.Status.ACTIVE:
            return batch
        batch.skipped += len(batch.pending)
        batch.pending = []
        batch.status = ColorizeBatch.Status.CANCELLED
        batch.finished_at = timezone.now()
        batch.save(update_fields=["pending", "skipped", "status", "finished_at"])
    for job in batch.jobs.filter(status__in=ColorizeJob.ACTIVE_STATUSES):
        colorize_jobs.cancel(job, user)
    audit.log(user, "colorize.batch_cancel", batch, label=batch.label)
    return batch


def progress(batch):
    """Counts for the screen: finished (done, failed, cancelled or skipped), in progress,
    waiting to be queued, and the total."""
    counts = {status: 0 for status in ColorizeJob.Status.values}
    for status in batch.jobs.values_list("status", flat=True):
        counts[status] += 1
    finished = sum(counts[status] for status in FINISHED) + batch.skipped
    return {
        "done": counts[ColorizeJob.Status.DONE],
        "failed": counts[ColorizeJob.Status.FAILED],
        "finished": finished,
        "active": counts[ColorizeJob.Status.QUEUED] + counts[ColorizeJob.Status.RUNNING],
        "pending": len(batch.pending),
        "total": batch.total,
        "percent": round(100 * finished / batch.total) if batch.total else 100,
    }


def restore_candidates(photos):
    """Of `photos`, the visible ones without a restored version (docs/spec/restore.md)."""
    ids = [photo.pk for photo in photos]
    done = set(
        PhotoVariant.objects.filter(photo_id__in=ids, kind=PhotoVariant.Kind.RESTORED).values_list(
            "photo_id", flat=True
        )
    )
    visible = set(Photo.objects.visible().filter(pk__in=ids).values_list("pk", flat=True))
    return [photo for photo in photos if photo.pk in visible and photo.pk not in done]


def create_restore(user, photos, label, options=None):
    """A batch restoring `photos` (those without a restored version), «Automático» or the
    options chosen. ColorizeError if there are none."""
    from scanner.services import restore

    if not user.is_catalog_admin:
        raise PermissionDenied
    chosen = restore_candidates(photos)
    if not chosen:
        raise ColorizeError(_("Todas esas fotos ya tienen versión restaurada."))
    batch = ColorizeBatch.objects.create(
        created_by=user,
        label=label[:255],
        operation="restore",
        engine=colorize_jobs.RESTORE_ENGINE,
        options=restore.options_from(options or {}),
        pending=[photo.pk for photo in chosen],
        total=len(chosen),
    )
    audit.log(user, "restore.batch", batch, label=batch.label, count=batch.total)
    return batch
