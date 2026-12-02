"""Videos shown on the page of their source (docs/spec/videos.md, section 11)."""

from django.db.models.functions import Trim

from videos.models import VideoJob


def _visible():
    return VideoJob.objects.exclude(status=VideoJob.Status.CANCELLED).select_related("requested_by")


def for_person(person):
    """Videos of a person, alone or combined with an event type."""
    kinds = (VideoJob.SourceType.PERSON, VideoJob.SourceType.PERSON_EVENT_TYPE)
    return list(_visible().filter(source_type__in=kinds, person=person))


def for_event_type(event_type):
    """Theme videos of an event type, and those combined with a person."""
    kinds = (VideoJob.SourceType.EVENT_TYPE, VideoJob.SourceType.PERSON_EVENT_TYPE)
    return list(_visible().filter(source_type__in=kinds, event_type=event_type))


def for_event(event_type, description):
    return list(
        _visible()
        .filter(source_type=VideoJob.SourceType.EVENT, event_type=event_type)
        .alias(description_key=Trim("event_description"))
        .filter(description_key__iexact=(description or "").strip())
    )
