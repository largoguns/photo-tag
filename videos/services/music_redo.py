"""Videos made without music because the song could not be downloaded, made again
(docs/spec/videos.md, 10.5): `python manage.py video_music_redo`.

A video is queued again with the same options and photos, and its files are replaced
once the new ones are stored (runner._run). An anecdote's current video only gets its
audio redone, as `anecdote_video_remix` does, without encoding the image again.
"""

import logging
import tempfile

from django.conf import settings
from django.utils import translation

from videos.models import VideoJob
from videos.services import runner

logger = logging.getLogger("videos")


def candidates(ids=None, since=None):
    """Done videos without music whose notice says the song could not be downloaded."""
    with translation.override(settings.LANGUAGE_CODE):
        notice = str(runner.DOWNLOAD_NOTICE)
    found = VideoJob.objects.filter(
        status=VideoJob.Status.DONE,
        music__isnull=True,
        notice__contains=notice,
        origin__in=(VideoJob.Origin.AUTO, VideoJob.Origin.MANUAL),
    ).exclude(video_key="")
    if ids:
        found = found.filter(pk__in=ids)
    if since:
        found = found.filter(finished_at__date__gte=since)
    return list(found.select_related("anecdote").order_by("pk"))


def remixable(job):
    """An anecdote's current video: only its audio is made again."""
    anecdote = job.anecdote if job.anecdote_id else None
    return anecdote is not None and anecdote.video_id == job.pk


def redo(job):
    """Make the music of `job` again. → "remixed" or "queued"."""
    if remixable(job):
        from videos.services import anecdote_remix

        with tempfile.TemporaryDirectory(prefix="phototag-remix-") as workdir:
            anecdote_remix.remix(job.anecdote, workdir)
        logger.info("event=video_music_redo job=%s how=remix", job.pk)
        return "remixed"
    VideoJob.objects.filter(pk=job.pk, status=VideoJob.Status.DONE).update(
        status=VideoJob.Status.QUEUED,
        started_at=None,
        finished_at=None,
        progress=0,
        error="",
        notice="",
        music_error="",
        cancel_requested=False,
    )
    logger.info("event=video_music_redo job=%s how=queue", job.pk)
    return "queued"
