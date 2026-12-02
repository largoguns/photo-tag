"""Turn a validated video request from the web into a queued job (docs/spec/videos.md, 3.1)."""

from django.conf import settings
from django.utils.text import slugify
from django.utils.translation import gettext as _

from accounts.services import audit
from videos.models import VideoJob
from videos.services import engine, queue
from videos.services.sources import event as event_source
from videos.services.sources import person as person_source
from videos.services.sources import theme as theme_source
from videos.services.styles import ken_burns

# Options stored with the job and read by the montage and the styles.
RENDER_OPTIONS = (
    "format",
    "color",
    "highlight_face",
    "show_event",
    "show_year",
    "smooth_motion",
    "morph",
    "year_from",
    "year_to",
    "include_decade_dates",
    "music",
    "fit_to_music",
)


def _audit(user, job, **details):
    if user is not None:
        audit.log(user, "video.create", job, name=job.title, **details)


def create_person_video(user, person, options, picks=None, **extra):
    """Queue a «Paso de los años» video of `person`.

    options: cleaned form data; picks: {year: face pk or None} chosen in the preview.
    Raises queue.VideoQueueError with a message for the user when it cannot be made.
    extra: origin and replaces, for automatic and regenerated videos.
    """
    found = person_source.select(person, options)
    selection = found.selection(picks)
    if len(selection.items) < person_source.MIN_YEARS:
        raise queue.VideoQueueError(
            _("Hacen falta caras de al menos %(min)d años distintos.")
            % {"min": person_source.MIN_YEARS}
        )
    job = queue.enqueue(
        user=user,
        **extra,
        source_type=VideoJob.SourceType.PERSON,
        person=person,
        style=options.get("style") or VideoJob.Style.YEARS,
        options={key: options.get(key) for key in RENDER_OPTIONS},
        items=engine.items_to_json(selection.items),
        title=selection.title,
        year_from=selection.year_from,
        year_to=selection.year_to,
        source_fingerprint=found.fingerprint(),
    )
    _audit(user, job, person=person.pk, faces=len(selection.items))
    return job


def create_event_video(user, event_type, description, options, picks=None, **extra):
    """Queue a Ken Burns video of an event; picks: photo pks ticked in the preview."""
    found = event_source.select(event_type, description)
    selection = found.selection(picks)
    count = len(selection.items)
    if count < found.min_photos:
        raise queue.VideoQueueError(
            _("Hacen falta al menos %(min)d fotos del evento (hay %(count)d elegidas).")
            % {"min": found.min_photos, "count": count}
        )
    if count > found.max_photos:
        raise queue.VideoQueueError(
            _("Como máximo caben %(max)d fotos (hay %(count)d elegidas).")
            % {"max": found.max_photos, "count": count}
        )
    job = queue.enqueue(
        user=user,
        **extra,
        source_type=VideoJob.SourceType.EVENT,
        event_type=event_type,
        event_description=found.title,
        style=options.get("style") or VideoJob.Style.KEN_BURNS,
        options={key: options.get(key) for key in RENDER_OPTIONS if key in options},
        items=engine.items_to_json(selection.items),
        title=selection.title,
        year_from=selection.year_from,
        year_to=selection.year_to,
        source_fingerprint=found.fingerprint(),
    )
    _audit(user, job, event_type=event_type.pk, photos=count)
    return job


def create_theme_video(user, event_type, options, picks=None, person=None, **extra):
    """Queue a Ken Burns video of an event type by chapters, optionally of one person."""
    found = theme_source.select(event_type, person)
    selection = found.selection(picks)
    chapters = found.chapter_count(picks)
    count = len(selection.items)
    if chapters < found.min_chapters:
        raise queue.VideoQueueError(
            _("Hacen falta fotos de al menos %(min)d años distintos (hay %(count)d).")
            % {"min": found.min_chapters, "count": chapters}
        )
    most = min(
        settings.VIDEO_MAX_FRAMES,
        ken_burns.max_photos(chapters, settings.VIDEO_MAX_DURATION_SECONDS),
    )
    if count > most:
        raise queue.VideoQueueError(
            _("Como máximo caben %(max)d fotos (hay %(count)d elegidas).")
            % {"max": most, "count": count}
        )
    source_type = (
        VideoJob.SourceType.EVENT_TYPE if person is None else VideoJob.SourceType.PERSON_EVENT_TYPE
    )
    job = queue.enqueue(
        user=user,
        **extra,
        source_type=source_type,
        event_type=event_type,
        person=person,
        style=VideoJob.Style.KEN_BURNS,
        options={
            **{key: options.get(key) for key in RENDER_OPTIONS if key in options},
            "chapter_type": event_type.pk,
        },
        items=engine.items_to_json(selection.items),
        title=selection.title,
        year_from=selection.year_from,
        year_to=selection.year_to,
        source_fingerprint=found.fingerprint(),
    )
    _audit(user, job, event_type=event_type.pk, person=person.pk if person else None, photos=count)
    return job


def source_url(job):
    """Page of the video's source (person or event), or None."""
    from django.urls import reverse
    from django.utils.http import urlencode

    person_kinds = (VideoJob.SourceType.PERSON, VideoJob.SourceType.PERSON_EVENT_TYPE)
    if job.source_type in person_kinds and job.person_id:
        return reverse("person_detail", args=[job.person_id])
    if job.source_type == VideoJob.SourceType.EVENT_TYPE and job.event_type_id:
        return reverse("event_type_detail", args=[job.event_type_id])
    if job.source_type == VideoJob.SourceType.EVENT and job.event_type_id:
        url = reverse("event_detail", args=[job.event_type_id])
        return f"{url}?{urlencode({'d': job.event_description})}"
    return None


def download_name(job):
    """Readable file name: «abuela-carmen-1950-2010.mp4»."""
    parts = [slugify(job.title) or "video"]
    if job.year_from and job.year_to and job.year_from != job.year_to:
        parts.append(f"{job.year_from}-{job.year_to}")
    elif job.year_from or job.year_to:
        parts.append(str(job.year_from or job.year_to))
    return "-".join(parts) + ".mp4"
