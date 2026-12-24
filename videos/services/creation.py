"""Turn a validated video request from the web into a queued job (docs/spec/videos.md, 3.1)."""

from django.utils.text import slugify
from django.utils.translation import gettext as _

from accounts.services import audit
from videos.models import VideoJob
from videos.services import engine, queue
from videos.services.sources import event as event_source
from videos.services.sources import person as person_source
from videos.services.sources import theme as theme_source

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
    # Life dates (docs/spec/life-dates.md): ages in the captions, music by tag, birthday.
    "show_age",
    "music_tags",
    "birthday",
)


def _manual(extra):
    """Videos made by hand follow the open rules; automatic ones the stricter ones (9)."""
    return extra.get("origin", VideoJob.Origin.MANUAL) == VideoJob.Origin.MANUAL


def _versions(options):
    """«Usar versiones mejoradas» (docs/spec/display.md): on unless the form says no."""
    return bool(options.get("versions", True))


def _audit(user, job, **details):
    if user is not None:
        audit.log(user, "video.create", job, name=job.title, **details)


def create_person_video(user, person, options, picks=None, **extra):
    """Queue a «Paso de los años» video of `person`.

    options: cleaned form data; picks: {year: face pk or None} chosen in the preview.
    Raises queue.VideoQueueError with a message for the user when it cannot be made.
    extra: origin and replaces, for automatic and regenerated videos.
    """
    found = person_source.select(person, options, manual=_manual(extra))
    selection = found.selection(picks)
    if len(selection.items) < found.min_years:
        raise queue.VideoQueueError(
            _("Hacen falta caras de al menos %(min)d años distintos.") % {"min": found.min_years}
        )
    versions = _versions(options)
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
        versions=versions,
        source_fingerprint=found.fingerprint(versions),
    )
    _audit(user, job, person=person.pk, faces=len(selection.items))
    return job


def create_event_video(user, event_type, description, options, picks=None, **extra):
    """Queue a Ken Burns video of an event; picks: photo pks ticked in the preview."""
    found = event_source.select(event_type, description, manual=_manual(extra))
    selection = found.selection(picks)
    count = len(selection.items)
    problem = found.problem(picks)
    if problem:
        raise queue.VideoQueueError(problem)
    versions = _versions(options)
    job = queue.enqueue(
        user=user,
        **extra,
        source_type=VideoJob.SourceType.EVENT,
        event_type=event_type,
        event_description=found.title,
        style=options.get("style") or VideoJob.Style.KEN_BURNS,
        options={
            **{key: options.get(key) for key in RENDER_OPTIONS if key in options},
            "hold_seconds": found.pace(picks),
        },
        items=engine.items_to_json(selection.items),
        title=selection.title,
        year_from=selection.year_from,
        year_to=selection.year_to,
        versions=versions,
        source_fingerprint=found.fingerprint(versions),
    )
    _audit(user, job, event_type=event_type.pk, photos=count)
    return job


def create_theme_video(user, event_type, options, picks=None, person=None, **extra):
    """Queue a Ken Burns video by chapters: an event type, optionally of one person, or
    (event_type None) every photo of a person («Todas sus fotos»)."""
    found = theme_source.select(event_type, person, manual=_manual(extra))
    selection = found.selection(picks)
    count = len(selection.items)
    problem = found.problem(picks)
    if problem:
        raise queue.VideoQueueError(problem)
    if event_type is None:
        source_type = VideoJob.SourceType.PERSON_PHOTOS
    elif person is None:
        source_type = VideoJob.SourceType.EVENT_TYPE
    else:
        source_type = VideoJob.SourceType.PERSON_EVENT_TYPE
    render_options = {key: options.get(key) for key in RENDER_OPTIONS if key in options}
    render_options["hold_seconds"] = found.pace(picks)
    if event_type is not None:
        render_options["chapter_type"] = event_type.pk
    versions = _versions(options)
    job = queue.enqueue(
        user=user,
        **extra,
        source_type=source_type,
        event_type=event_type,
        person=person,
        style=VideoJob.Style.KEN_BURNS,
        options=render_options,
        items=engine.items_to_json(selection.items),
        title=selection.title,
        year_from=selection.year_from,
        year_to=selection.year_to,
        versions=versions,
        source_fingerprint=found.fingerprint(versions),
    )
    _audit(
        user,
        job,
        event_type=event_type.pk if event_type else None,
        person=person.pk if person else None,
        photos=count,
    )
    return job


def source_url(job):
    """Page of the video's source (person or event), or None."""
    from django.urls import reverse
    from django.utils.http import urlencode

    person_kinds = (
        VideoJob.SourceType.PERSON,
        VideoJob.SourceType.PERSON_EVENT_TYPE,
        VideoJob.SourceType.PERSON_PHOTOS,
    )
    if job.source_type in person_kinds and job.person_id:
        return reverse("person_detail", args=[job.person_id])
    if job.source_type == VideoJob.SourceType.EVENT_TYPE and job.event_type_id:
        return reverse("event_type_detail", args=[job.event_type_id])
    if job.source_type == VideoJob.SourceType.EVENT and job.event_type_id:
        url = reverse("event_detail", args=[job.event_type_id])
        return f"{url}?{urlencode({'d': job.event_description})}"
    if job.source_type == VideoJob.SourceType.ANECDOTE and job.anecdote_id:
        return reverse("anecdote_detail", args=[job.anecdote_id])
    return None


def download_name(job):
    """Readable file name: «abuela-carmen-1950-2010.mp4»."""
    parts = [slugify(job.title) or "video"]
    if job.year_from and job.year_to and job.year_from != job.year_to:
        parts.append(f"{job.year_from}-{job.year_to}")
    elif job.year_from or job.year_to:
        parts.append(str(job.year_from or job.year_to))
    return "-".join(parts) + ".mp4"
