"""Birthday videos (docs/spec/life-dates.md): the night before a person's birthday, an
automatic «Paso de los años» video with their age on every frame.

Only persons with a birth date of precision day and faces in at least three different
years. Music of the tags «Alegre» and «Festivo» («Emotivo» for those who are gone). The
video is made again every year and replaces the previous year's.
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.utils.translation import gettext as _
from django.utils.translation import override

from catalog.services import life_dates
from videos.models import VideoJob
from videos.services import auto, creation, queue
from videos.services.sources import person as person_source

logger = logging.getLogger("videos")

MIN_YEARS = 3
BIRTHDAY_TAGS = ["Alegre", "Festivo"]
MEMORIAL_TAGS = ["Emotivo"]


def target_day(now):
    """The birthday tonight's videos are for: the day the night window ends in."""
    return (auto.window_start(now) + timedelta(hours=6)).date()


def jobs_for(person, year=None):
    jobs = VideoJob.objects.filter(
        origin=VideoJob.Origin.AUTO,
        source_type=VideoJob.SourceType.PERSON,
        person=person,
        options__birthday__has_key="year",  # other person videos store it as null
    )
    if year is not None:
        jobs = jobs.filter(options__birthday__year=year)
    return jobs.order_by("-created_at", "-pk")


def video_for(person, day):
    """This year's birthday video of `person`, if it is ready."""
    return jobs_for(person, day.year).filter(status=VideoJob.Status.DONE).first()


def title_for(person, gone):
    with override(settings.LANGUAGE_CODE):  # the cover is rendered once, in Spanish
        if gone:
            return _("En recuerdo de %(name)s") % {"name": person.shown_name}
        return _("¡Feliz cumpleaños, %(name)s!") % {"name": person.shown_name}


def candidates(day):
    """Persons whose birthday is `day`, with enough faces and no video for that year yet."""
    found = []
    for person in life_dates.birthdays_on(day, deceased=True, pets=False):
        made = jobs_for(person, day.year).exclude(
            status__in=[VideoJob.Status.CANCELLED, VideoJob.Status.FAILED]
        )
        if made.exists():
            continue
        selection = person_source.select(person, {"include_decade_dates": False})
        if len(selection.years) >= MIN_YEARS:
            found.append(person)
    return found


def enqueue(person, day):
    """Queue the birthday video of `person` for `day`. Returns the job, or None."""
    gone = bool(person.death_date)
    options = {
        **auto.PERSON_OPTIONS,
        "show_age": True,
        "music_tags": MEMORIAL_TAGS if gone else BIRTHDAY_TAGS,
        "birthday": {"year": day.year, "date": day.isoformat(), "gone": gone},
    }
    previous = jobs_for(person).filter(status=VideoJob.Status.DONE).first()
    try:
        job = creation.create_person_video(
            None, person, options, origin=VideoJob.Origin.AUTO, replaces=previous
        )
    except queue.VideoQueueError as exc:
        logger.info("event=video_birthday_skipped person=%s reason=%s", person.pk, exc)
        return None
    # The cover says what it is; the fingerprint has the year, so it is made every year.
    VideoJob.objects.filter(pk=job.pk).update(
        title=title_for(person, gone), source_fingerprint=f"birthday-{day.year}-{person.pk}"
    )
    job.refresh_from_db()
    logger.info("event=video_birthday_queued job=%s person=%s", job.pk, person.pk)
    return job


def queue_next(now, video_settings):
    """Called first by auto.tick(): one birthday video at a time, before any other."""
    if not settings.VIDEO_BIRTHDAY_ENABLED or not video_settings.auto_birthday:
        return None
    day = target_day(now)
    for person in candidates(day):
        job = enqueue(person, day)
        if job is not None:
            return job
    return None
