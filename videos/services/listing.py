"""Videos shown on the page of their source (docs/videos.md, section 11)."""

from django.db.models.functions import Trim

from videos.models import VideoJob


def _visible():
    return VideoJob.objects.exclude(status=VideoJob.Status.CANCELLED).select_related("requested_by")


def for_person(person):
    return list(_visible().filter(source_type=VideoJob.SourceType.PERSON, person=person))


def for_event(event_type, description):
    return list(
        _visible()
        .filter(source_type=VideoJob.SourceType.EVENT, event_type=event_type)
        .alias(description_key=Trim("event_description"))
        .filter(description_key__iexact=(description or "").strip())
    )
