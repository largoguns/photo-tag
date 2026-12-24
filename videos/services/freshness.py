"""Outdated videos and «Volver a generar» (docs/spec/videos.md, 9.3).

A video keeps the fingerprint of its collection; selecting its source again with the
same options tells whether photos, dates or accepted people have changed since.
"""

import logging

from django.core.exceptions import PermissionDenied

from videos.models import VideoJob
from videos.services import creation
from videos.services.sources import event as event_source
from videos.services.sources import person as person_source
from videos.services.sources import theme as theme_source

logger = logging.getLogger("videos")

Source = VideoJob.SourceType


def current_selection(job):
    """The source of `job` selected again with its options, or None if it is gone."""
    manual = job.origin == VideoJob.Origin.MANUAL
    if job.source_type == Source.PERSON and job.person_id:
        return person_source.select(job.person, job.options or {}, manual)
    if job.source_type == Source.EVENT and job.event_type_id:
        return event_source.select(job.event_type, job.event_description, manual)
    if job.source_type == Source.EVENT_TYPE and job.event_type_id:
        return theme_source.select(job.event_type, manual=manual)
    if job.source_type == Source.PERSON_EVENT_TYPE and job.event_type_id and job.person_id:
        return theme_source.select(job.event_type, job.person, manual)
    if job.source_type == Source.PERSON_PHOTOS and job.person_id:
        return theme_source.select(None, job.person, manual)
    return None


def is_stale(job):
    if not job.source_fingerprint:
        return False
    found = current_selection(job)
    return found is not None and found.fingerprint(job.versions) != job.source_fingerprint


def refresh(job):
    """Recompute `job.stale` and save it if it changed. Returns the value."""
    stale = is_stale(job)
    if stale != job.stale:
        VideoJob.objects.filter(pk=job.pk).update(stale=stale)
        job.stale = stale
    return stale


def refresh_all():
    """Worker, once a night: mark every finished video that no longer matches its source."""
    changed = 0
    jobs = VideoJob.objects.filter(status=VideoJob.Status.DONE).select_related(
        "person", "event_type"
    )
    for job in jobs:
        before = job.stale
        try:
            if refresh(job) != before:
                changed += 1
        except Exception:
            logger.exception("event=video_freshness_failed job=%s", job.pk)
    if changed:
        logger.info("event=video_freshness changed=%d", changed)
    return changed


def can_regenerate(user, job):
    if not user or not user.is_authenticated or job.origin != VideoJob.Origin.MANUAL:
        return False
    return user.is_catalog_admin or job.requested_by_id == user.pk


def create_again(job, user=None, **extra):
    """A new video of the same source and options, with today's default selection.

    extra: origin and replaces (automatic videos). Raises queue.VideoQueueError.
    """
    options = dict(job.options or {}) | {"versions": job.versions}
    if job.source_type == Source.PERSON:
        return creation.create_person_video(user, job.person, options, **extra)
    if job.source_type == Source.EVENT:
        return creation.create_event_video(
            user, job.event_type, job.event_description, options, **extra
        )
    if job.source_type == Source.PERSON_PHOTOS:
        return creation.create_theme_video(user, None, options, person=job.person, **extra)
    person = job.person if job.source_type == Source.PERSON_EVENT_TYPE else None
    return creation.create_theme_video(user, job.event_type, options, person=person, **extra)


def regenerate(job, user):
    """«Volver a generar» a manual video (its creator or an administrator)."""
    if not can_regenerate(user, job):
        raise PermissionDenied
    return create_again(job, user)
