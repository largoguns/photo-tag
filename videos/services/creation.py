"""Turn a validated video request from the web into a queued job (docs/videos.md, 3.1)."""

from django.utils.text import slugify
from django.utils.translation import gettext as _

from accounts.services import audit
from videos.models import VideoJob
from videos.services import engine, queue
from videos.services.sources import person as person_source

# Options stored with the job and read by the montage and the styles.
RENDER_OPTIONS = (
    "format",
    "color",
    "highlight_face",
    "show_event",
    "smooth_motion",
    "year_from",
    "year_to",
    "include_decade_dates",
)


def create_person_video(user, person, options, picks=None):
    """Queue a «Paso de los años» video of `person`.

    options: cleaned form data; picks: {year: face pk or None} chosen in the preview.
    Raises queue.VideoQueueError with a message for the user when it cannot be made.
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
    audit.log(
        user, "video.create", job, name=job.title, person=person.pk, faces=len(selection.items)
    )
    return job


def download_name(job):
    """Readable file name: «abuela-carmen-1950-2010.mp4»."""
    parts = [slugify(job.title) or "video"]
    if job.year_from and job.year_to and job.year_from != job.year_to:
        parts.append(f"{job.year_from}-{job.year_to}")
    elif job.year_from or job.year_to:
        parts.append(str(job.year_from or job.year_to))
    return "-".join(parts) + ".mp4"
