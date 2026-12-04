"""Video job queue (docs/spec/videos.md, 8.2).

A single video job runs at a time in the whole system: the worker polls run_next()
from one scheduler job with max_instances=1, and claim_next() refuses to start one
while another is running. Manual jobs go before automatic ones; FIFO otherwise.
"""

import logging

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Case, IntegerField, Value, When
from django.utils import timezone
from django.utils.translation import gettext as _

from accounts.services import audit
from videos.models import VideoJob

logger = logging.getLogger("videos")

Status = VideoJob.Status


class VideoQueueError(Exception):
    pass


def enqueue(*, user=None, origin=VideoJob.Origin.MANUAL, **fields):
    """Create a queued job. A user may have at most one manual job queued or running."""
    with transaction.atomic():
        if origin == VideoJob.Origin.MANUAL:
            if user is None:
                raise ValueError("Manual video jobs need a user")
            # Lock the user's row: two quick submissions cannot both pass the check.
            get_user_model().objects.select_for_update().filter(pk=user.pk).first()
            busy = VideoJob.objects.filter(
                requested_by=user,
                origin=VideoJob.Origin.MANUAL,
                status__in=VideoJob.ACTIVE_STATUSES,
            ).exists()
            if busy:
                raise VideoQueueError(
                    _("Ya tienes un vídeo en preparación. Espera a que termine o cancélalo.")
                )
        job = VideoJob.objects.create(requested_by=user, origin=origin, **fields)
    logger.info("event=video_queued job=%s origin=%s style=%s", job.pk, origin, job.style)
    return job


def queued():
    """Queued jobs in the order they will run: manual first, then oldest first."""
    priority = Case(
        When(origin=VideoJob.Origin.MANUAL, then=Value(0)),
        default=Value(1),
        output_field=IntegerField(),
    )
    return (
        VideoJob.objects.filter(status=Status.QUEUED)
        .annotate(priority=priority)
        .order_by("priority", "created_at", "id")
    )


def claim_next():
    """Mark the next queued job as running and return it (None if busy or empty)."""
    if VideoJob.objects.filter(status=Status.RUNNING).exists():
        return None
    from catalog.services import colorize_jobs

    if colorize_jobs.heavy_running():  # a heavy colorize engine (colorize-engines.md)
        return None
    for job in queued()[:5]:
        claimed = VideoJob.objects.filter(pk=job.pk, status=Status.QUEUED).update(
            status=Status.RUNNING, started_at=timezone.now(), progress=0, error=""
        )
        if claimed:
            job.refresh_from_db()
            return job
    return None


def run_next():
    """Worker job: run the next queued video, if any. Returns the job or None."""
    from videos.services import runner

    job = claim_next()
    if job is not None:
        runner.run(job)
    return job


def can_cancel(user, job):
    if not user or not user.is_authenticated:
        return False
    return user.is_catalog_admin or job.requested_by_id == user.pk


def cancel(job, user):
    """The requester or an administrator cancels a job.

    A queued job is cancelled at once; a running one is asked to stop and the worker
    cancels it within a second of video.
    """
    if not can_cancel(user, job):
        raise PermissionDenied
    if job.is_active:
        audit.log(user, "video.cancel", job, name=job.title)
    now = timezone.now()
    if VideoJob.objects.filter(pk=job.pk, status=Status.QUEUED).update(
        status=Status.CANCELLED, finished_at=now
    ):
        logger.info("event=video_cancelled job=%s while=queued", job.pk)
    elif VideoJob.objects.filter(pk=job.pk, status=Status.RUNNING).update(cancel_requested=True):
        logger.info("event=video_cancel_requested job=%s", job.pk)
    job.refresh_from_db()
    return job


def position(job):
    """1-based place of a queued job in the queue (None if it is not queued)."""
    if job.status != Status.QUEUED:
        return None
    for index, pk in enumerate(queued().values_list("pk", flat=True), start=1):
        if pk == job.pk:
            return index
    return None


def can_delete(user, job):
    """Manual videos: their creator or an administrator. Automatic ones: administrators."""
    if not user or not user.is_authenticated or job.is_active:
        return False
    if user.is_catalog_admin:
        return True
    return job.origin == VideoJob.Origin.MANUAL and job.requested_by_id == user.pk


def delete(job, user):
    """Delete a finished, failed or cancelled video; the worker removes its files."""
    if not can_delete(user, job):
        raise PermissionDenied
    pk = job.pk
    audit.log(user, "video.delete", job, name=job.title)
    job.delete()
    logger.info("event=video_deleted job=%s", pk)


def recover_interrupted():
    """At worker start-up: jobs left running by a restart can never finish."""
    count = VideoJob.objects.filter(status=Status.RUNNING).update(
        status=Status.FAILED,
        finished_at=timezone.now(),
        error=_("Interrumpido al reiniciar el servicio."),
    )
    if count:
        logger.warning("event=video_jobs_interrupted count=%s", count)
    return count
