"""Videos shown on the page of their source (docs/spec/videos.md, section 11)."""

from datetime import timedelta

from django.db.models import Exists, OuterRef
from django.db.models.functions import Trim
from django.utils import timezone

from videos.models import VideoJob, VideoView


def _visible(user=None):
    """Not cancelled; without the videos of persons `user` vetoed (docs/spec/vetoes.md).
    Anecdote videos have their own place, Galería → Anécdotas (docs/spec/anecdote-videos.md)."""
    from catalog.services import vetoes

    jobs = (
        VideoJob.objects.exclude(status=VideoJob.Status.CANCELLED)
        .exclude(source_type=VideoJob.SourceType.ANECDOTE)
        .select_related("requested_by")
    )
    return vetoes.hide(jobs, user, field="person")


def hidden_from(user, job):
    """True when `job` is a video of a person `user` vetoed, or of an anecdote with a
    protagonist they vetoed."""
    from catalog.services import vetoes

    if job.anecdote_id is not None:
        from catalog.services import anecdotes

        return not anecdotes.visible_for(user).filter(pk=job.anecdote_id).exists()
    return job.person_id is not None and job.person_id in vetoes.vetoed_ids(user)


def for_person(person):
    """Videos of a person: alone, combined with an event type or with all their photos."""
    kinds = SOURCE_FILTERS["person"]
    return list(_visible().filter(source_type__in=kinds, person=person))


def for_event_type(event_type, user=None):
    """Theme videos of an event type, and those combined with a person."""
    kinds = (VideoJob.SourceType.EVENT_TYPE, VideoJob.SourceType.PERSON_EVENT_TYPE)
    return list(_visible(user).filter(source_type__in=kinds, event_type=event_type))


def for_event(event_type, description):
    return list(
        _visible()
        .filter(source_type=VideoJob.SourceType.EVENT, event_type=event_type)
        .alias(description_key=Trim("event_description"))
        .filter(description_key__iexact=(description or "").strip())
    )


NEW_DAYS = 14
NEW_LIMIT = 8


def with_seen(jobs, user):
    """Annotate `is_new`: finished videos the user has not played yet."""
    seen = VideoView.objects.filter(video=OuterRef("pk"), user=user)
    return jobs.annotate(seen=Exists(seen))


def new_videos(user, limit=NEW_LIMIT, now=None):
    """Videos finished in the last 14 days, newest first, marked if the user has not seen them."""
    since = (now or timezone.now()) - timedelta(days=NEW_DAYS)
    jobs = _visible(user).filter(status=VideoJob.Status.DONE, finished_at__gte=since)
    rows = list(with_seen(jobs, user).order_by("-finished_at", "-pk")[:limit])
    for job in rows:
        job.is_new = not job.seen
    return rows


SOURCE_FILTERS = {
    "person": (
        VideoJob.SourceType.PERSON,
        VideoJob.SourceType.PERSON_EVENT_TYPE,
        VideoJob.SourceType.PERSON_PHOTOS,
    ),
    "event": (VideoJob.SourceType.EVENT,),
    "theme": (VideoJob.SourceType.EVENT_TYPE, VideoJob.SourceType.PERSON_EVENT_TYPE),
}


def all_videos(user, source=None, origin=None):
    """The «Vídeos» screen: every video, newest first, optionally filtered."""
    jobs = _visible(user)
    if source in SOURCE_FILTERS:
        jobs = jobs.filter(source_type__in=SOURCE_FILTERS[source])
    if origin in (VideoJob.Origin.MANUAL, VideoJob.Origin.AUTO):
        jobs = jobs.filter(origin=origin)
    rows = list(with_seen(jobs, user).order_by("-created_at", "-pk"))
    for job in rows:
        job.is_new = job.status == VideoJob.Status.DONE and not job.seen
    return rows
