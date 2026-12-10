"""Automatic videos, made at night (docs/spec/videos.md, 8.4 and 9).

The worker calls tick() every few minutes. Inside the night window it queues one
automatic video at a time (manual ones still go first in the queue), at most
VIDEO_AUTO_MAX_PER_NIGHT a night; outside it, automatic videos still waiting are
cancelled. Automatic videos have their own space limit: the least watched ones (then
the oldest) are deleted to make room. Manual videos are never deleted automatically.
"""

import logging
import shutil
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta

from django.conf import settings
from django.db.models import Count
from django.db.models.functions import ExtractYear, Trim
from django.utils import timezone

from catalog.models import EventType, Face, Person, PhotoEvent
from videos.models import VideoJob, VideoSettings
from videos.services import creation, engine, freshness, queue, storage, timing
from videos.services.sources import event as event_source
from videos.services.sources import person as person_source
from videos.services.sources import theme as theme_source

logger = logging.getLogger("videos")

Source = VideoJob.SourceType
DEFAULT_BYTES_PER_SECOND = 500_000

# Options of automatic videos (9.4): default style and format of each source, natural
# colour, automatic music fitted to the song.
COMMON_OPTIONS = {"color": "natural", "music": "auto", "fit_to_music": True}
PERSON_OPTIONS = {
    **COMMON_OPTIONS,
    "format": "square",
    "highlight_face": True,
    "smooth_motion": True,
    "show_event": False,
    "include_decade_dates": False,
    "show_age": True,  # the age instead of the year when the birth is known (life-dates.md)
}
PHOTO_OPTIONS = {**COMMON_OPTIONS, "format": "landscape", "show_year": False}


# ---------------------------------------------------------------------------
# Night window
# ---------------------------------------------------------------------------


def parse_window(text=None):
    """(start, end) times of «HH:MM-HH:MM»; the window may cross midnight."""
    start, end = (text or settings.VIDEO_AUTO_WINDOW).split("-")
    to_time = lambda value: time(*(int(part) for part in value.strip().split(":")))  # noqa: E731
    return to_time(start), to_time(end)


def in_window(now=None):
    start, end = parse_window()
    current = timezone.localtime(now or timezone.now()).time()
    if start <= end:
        return start <= current < end
    return current >= start or current < end


def window_start(now=None):
    """Start of the current (or last) night window, as an aware datetime."""
    start, end = parse_window()
    local = timezone.localtime(now or timezone.now())
    day = local.date()
    if start > end and local.time() < end:  # after midnight in a window that crosses it
        day -= timedelta(days=1)
    elif start <= end and local.time() < start:
        day -= timedelta(days=1)
    return timezone.make_aware(datetime.combine(day, start), local.tzinfo)


# ---------------------------------------------------------------------------
# Space
# ---------------------------------------------------------------------------


def free_ratio():
    """Free share of the disk holding the videos, or None if it cannot be read."""
    try:
        usage = shutil.disk_usage(settings.VIDEOS_DIR)
    except OSError:
        return None
    return usage.free / usage.total if usage.total else None


def suspended():
    """Automatic videos stop when the disk is almost full (8.4)."""
    ratio = free_ratio()
    return ratio is not None and ratio < settings.VIDEO_CLEANUP_FREE_RATIO


def estimate_bytes(seconds):
    """Size of a video of `seconds`, from the bitrate of the videos already made."""
    rows = VideoJob.objects.filter(status=VideoJob.Status.DONE, duration_seconds__gt=0)
    total = sum(rows.values_list("video_size", flat=True))
    length = sum(rows.values_list("duration_seconds", flat=True))
    per_second = total / length if total and length else DEFAULT_BYTES_PER_SECOND
    return int(per_second * seconds)


def _deletable(exclude=()):
    """Finished automatic videos, least watched first, then oldest."""
    return (
        VideoJob.objects.filter(origin=VideoJob.Origin.AUTO, status=VideoJob.Status.DONE)
        .exclude(source_type=Source.ANECDOTE)  # never deleted for space (anecdote-videos.md)
        .exclude(pk__in=list(exclude))
        .annotate(plays=Count("views"))
        .order_by("plays", "created_at", "pk")
    )


def make_room(needed, keep=()):
    """Delete automatic videos until `needed` more bytes fit in VIDEO_AUTO_MAX_BYTES.

    Returns True if they fit. Manual videos are never touched.
    """
    limit = settings.VIDEO_AUTO_MAX_BYTES
    used = storage.used_bytes(VideoJob.Origin.AUTO, exclude_anecdotes=True)
    for job in _deletable(keep):
        if used + needed <= limit:
            break
        used -= job.video_size
        logger.info(
            "event=video_auto_deleted job=%s plays=%s bytes=%s", job.pk, job.plays, job.video_size
        )
        job.delete()
    return used + needed <= limit


def enforce_limit(new_job):
    """After an automatic video is made: the limit is never exceeded, even by itself."""
    if make_room(0, keep=[new_job.pk]):
        return True
    logger.warning("event=video_auto_too_big job=%s bytes=%s", new_job.pk, new_job.video_size)
    new_job.delete()
    return False


# ---------------------------------------------------------------------------
# Candidates
# ---------------------------------------------------------------------------


@dataclass
class Candidate:
    source_type: str
    found: object  # the source's selection (person, event or theme)
    selection: engine.Selection
    fingerprint: str
    new_photos: int
    previous: VideoJob | None = None  # last automatic video of the same source
    target: dict = field(default_factory=dict)  # person / event_type / description

    @property
    def style(self):
        return (
            VideoJob.Style.YEARS if self.source_type == Source.PERSON else VideoJob.Style.KEN_BURNS
        )


def _auto_jobs(source_type, person=None, event_type=None, description=None):
    jobs = (
        VideoJob.objects.filter(origin=VideoJob.Origin.AUTO, source_type=source_type)
        .exclude(status__in=[VideoJob.Status.CANCELLED, VideoJob.Status.FAILED])
        # Birthday videos go their own way. Every person video stores the key (null when
        # it is not one), so look inside it.
        .exclude(options__birthday__has_key="year")
    )
    if person is not None:
        jobs = jobs.filter(person=person)
    if event_type is not None:
        jobs = jobs.filter(event_type=event_type)
    if description is not None:
        jobs = jobs.alias(description_key=Trim("event_description")).filter(
            description_key__iexact=description.strip()
        )
    return jobs.order_by("-created_at", "-pk")


def _candidate(source_type, found, jobs, **target):
    selection = found.selection()
    fingerprint = found.fingerprint()
    previous = jobs.first()
    if previous is not None and previous.source_fingerprint == fingerprint:
        return None  # its automatic video is up to date (or on its way)
    if previous is not None and previous.is_active:
        return None  # an outdated one is being made right now
    before = {(item["kind"], item["pk"]) for item in (previous.items if previous else [])}
    new_photos = sum(1 for item in selection.items if (item.kind, item.pk) not in before)
    return Candidate(source_type, found, selection, fingerprint, new_photos, previous, target)


def _event_candidates():
    rows = (
        PhotoEvent.objects.filter(photo__discarded=False, photo__scan__reviewed=True)
        .exclude(description_key="")
        .values("event_type", "description_key")
        .annotate(photos=Count("photo", distinct=True))
        .filter(photos__gte=settings.VIDEO_EVENT_MIN_PHOTOS)
        .order_by("event_type", "description_key")
    )
    types = EventType.objects.in_bulk({row["event_type"] for row in rows})
    for row in rows:
        event_type, description = types[row["event_type"]], row["description_key"]
        found = event_source.select(event_type, description)
        if found.enough:
            jobs = _auto_jobs(Source.EVENT, event_type=event_type, description=description)
            yield _candidate(
                Source.EVENT, found, jobs, event_type=event_type, description=found.title
            )


def _theme_candidates():
    rows = (
        PhotoEvent.objects.filter(
            photo__discarded=False, photo__scan__reviewed=True, photo__date_value__isnull=False
        )
        .values("event_type")
        .annotate(years=Count(ExtractYear("photo__date_value"), distinct=True))
        .filter(years__gte=settings.VIDEO_THEME_MIN_YEARS)
        .order_by("event_type")
    )
    for event_type in EventType.objects.filter(pk__in=[row["event_type"] for row in rows]):
        found = theme_source.select(event_type)
        if found.enough:
            jobs = _auto_jobs(Source.EVENT_TYPE, event_type=event_type)
            yield _candidate(Source.EVENT_TYPE, found, jobs, event_type=event_type)


def _person_candidates():
    minimum = settings.VIDEO_AUTO_PERSON_MIN_YEARS
    rows = (
        Face.objects.filter(
            status=Face.Status.ACTIVE,
            person__isnull=False,
            person__merged_into__isnull=True,
            photo__discarded=False,
            photo__scan__reviewed=True,
            photo__date_value__isnull=False,
        )
        .values("person")
        .annotate(years=Count(ExtractYear("photo__date_value"), distinct=True))
        .filter(years__gte=minimum)
    )
    for person in Person.objects.filter(pk__in=[row["person"] for row in rows]):
        found = person_source.select(person, {"include_decade_dates": False})
        if len(found.years) >= minimum:
            jobs = _auto_jobs(Source.PERSON, person=person)
            yield _candidate(Source.PERSON, found, jobs, person=person)


def candidates(video_settings=None):
    """Collections that deserve an automatic video tonight, most new photos first."""
    video_settings = video_settings or VideoSettings.load()
    found = []
    sources = (
        (Source.EVENT, _event_candidates),
        (Source.EVENT_TYPE, _theme_candidates),
        (Source.PERSON, _person_candidates),
    )
    for source_type, generator in sources:
        if not video_settings.enabled_for(source_type):
            continue
        try:
            found += [candidate for candidate in generator() if candidate is not None]
        except Exception:
            logger.exception("event=video_auto_candidates_failed source=%s", source_type)
    return sorted(found, key=lambda c: (-c.new_photos, c.source_type, c.fingerprint))


# ---------------------------------------------------------------------------
# Queueing
# ---------------------------------------------------------------------------


def enqueue(candidate):
    """Queue the automatic video of a candidate. Returns the job, or None."""
    style = engine.STYLES[candidate.style]
    seconds = timing.natural_seconds(style, candidate.selection)
    if not make_room(estimate_bytes(seconds)):
        logger.warning("event=video_auto_no_room source=%s", candidate.source_type)
        return None
    replaces = (
        candidate.previous
        if candidate.previous and candidate.previous.status == VideoJob.Status.DONE
        else None
    )
    extra = {"origin": VideoJob.Origin.AUTO, "replaces": replaces}
    target = candidate.target
    try:
        if candidate.source_type == Source.PERSON:
            return creation.create_person_video(
                None, target["person"], dict(PERSON_OPTIONS), **extra
            )
        if candidate.source_type == Source.EVENT:
            return creation.create_event_video(
                None, target["event_type"], target["description"], dict(PHOTO_OPTIONS), **extra
            )
        return creation.create_theme_video(None, target["event_type"], dict(PHOTO_OPTIONS), **extra)
    except queue.VideoQueueError as exc:
        logger.info("event=video_auto_skipped source=%s reason=%s", candidate.source_type, exc)
        return None


def _cancel_waiting():
    """Outside the night, the night's waiting jobs go. Not the anecdote videos queued by
    anecdote_videos_restyle: automatic only to go behind the manual ones, at any hour."""
    waiting = VideoJob.objects.filter(origin=VideoJob.Origin.AUTO, status=VideoJob.Status.QUEUED)
    # In Python: a JSON key compared in SQL leaves out the rows without it too.
    ids = [
        pk
        for pk, options in waiting.values_list("pk", "options")
        if not (options or {}).get("restyle")
    ]
    return VideoJob.objects.filter(pk__in=ids, status=VideoJob.Status.QUEUED).update(
        status=VideoJob.Status.CANCELLED, finished_at=timezone.now()
    )


def tick(now=None):
    """Worker job: one step of the night's work. Returns the queued job, if any."""
    now = now or timezone.now()
    if not settings.VIDEO_AUTO_ENABLED or not in_window(now):
        if cancelled := _cancel_waiting():
            logger.info("event=video_auto_window_closed cancelled=%d", cancelled)
        return None

    night = window_start(now)
    video_settings = VideoSettings.load()
    if not video_settings.freshness_checked_at or video_settings.freshness_checked_at < night:
        freshness.refresh_all()
        VideoSettings.objects.filter(pk=video_settings.pk).update(freshness_checked_at=now)

    if suspended():
        logger.warning("event=video_auto_suspended free_ratio=%.3f", free_ratio() or 0)
        return None
    autos = VideoJob.objects.filter(origin=VideoJob.Origin.AUTO)
    if autos.filter(status__in=VideoJob.ACTIVE_STATUSES).exists():
        return None  # one at a time
    # Birthdays first: tomorrow's (or today's, after midnight) are ready in the morning.
    from videos.services import anecdote_jobs, birthdays

    tonight = (
        autos.filter(created_at__gte=night)
        .exclude(status=VideoJob.Status.CANCELLED)
        .exclude(source_type=Source.ANECDOTE)  # they have their own maximum
    )
    if tonight.count() < settings.VIDEO_AUTO_MAX_PER_NIGHT:
        job = birthdays.queue_next(now, video_settings)
        if job is not None:
            return job
    # Then the anecdotes without a video (anecdote-videos.md, 4.1), before the rest.
    job = anecdote_jobs.queue_next(night)
    if job is not None:
        return job
    if tonight.count() >= settings.VIDEO_AUTO_MAX_PER_NIGHT:
        return None
    for candidate in candidates(video_settings):
        job = enqueue(candidate)
        if job is not None:
            logger.info(
                "event=video_auto_queued job=%s source=%s new_photos=%d",
                job.pk,
                candidate.source_type,
                candidate.new_photos,
            )
            return job
    return None


def after_done(job):
    """Runner hook: replace the outdated video and keep within the space limit."""
    if job.source_type == Source.ANECDOTE:  # one per anecdote, never cleaned up for space
        from videos.services import anecdote_jobs

        anecdote_jobs.after_done(job)
        return
    if job.replaces_id:
        VideoJob.objects.filter(pk=job.replaces_id, origin=VideoJob.Origin.AUTO).delete()
    if job.origin == VideoJob.Origin.AUTO:
        enforce_limit(job)
