"""Render one video job in the worker (docs/videos.md, 8.2–8.4).

Everything happens in a local temporary folder that is removed when the job ends,
successfully or not; only the finished MP4 and its thumbnail reach the videos storage.
"""

import logging
import tempfile
import time
from pathlib import Path

import cv2
from django.conf import settings
from django.utils import timezone, translation
from django.utils.translation import gettext as _

from videos.models import VideoJob
from videos.services import canvas as canvases
from videos.services import encoder, engine, montage, storage

logger = logging.getLogger("videos")

Status = VideoJob.Status
THUMBNAIL_WIDTH = 640


class JobCancelled(Exception):
    pass


class JobTimedOut(Exception):
    pass


def _canvas(job):
    return canvases.for_format(job.options.get("format", canvases.SQUARE))


def _music(job, workdir):
    """Local audio file and its credits for the job, or (None, None).

    Music from Navidrome arrives in a later phase; until then videos have no music.
    """
    return None, None


class _Watch:
    """Checks the deadline and cancellation, and reports progress, once per second."""

    def __init__(self, job, total_frames, fps):
        self.job = job
        self.total = max(1, total_frames)
        self.every = fps
        self.deadline = time.monotonic() + settings.VIDEO_JOB_TIMEOUT_SECONDS
        self.progress = -1

    def remaining(self):
        return max(1.0, self.deadline - time.monotonic())

    def check(self, index=None):
        if index is not None and index % self.every:
            return
        if time.monotonic() > self.deadline:
            raise JobTimedOut
        if VideoJob.objects.filter(pk=self.job.pk, cancel_requested=True).exists():
            raise JobCancelled
        if index is not None:
            # Rendering is ~95 % of the work; storing the result takes the rest.
            progress = min(95, int(95 * index / self.total))
            if progress != self.progress:
                self.progress = progress
                VideoJob.objects.filter(pk=self.job.pk).update(progress=progress)


def _save_thumbnail(frame, path):
    height, width = frame.shape[:2]
    size = (THUMBNAIL_WIDTH, round(height * THUMBNAIL_WIDTH / width))
    thumbnail = cv2.resize(frame, size, interpolation=cv2.INTER_AREA)
    cv2.imwrite(str(path), thumbnail, [cv2.IMWRITE_JPEG_QUALITY, 85])


def thumbnail_frame(timeline):
    """First frame where a photo or face is fully visible (not the cover or a card)."""
    for start, clip in timeline.entries:
        if clip.name not in ("cover", "chapter", "credits"):
            return round((start + clip.fade_in) * timeline.fps)
    return round(timeline.entries[0][1].duration * timeline.fps)


def render(job, workdir, load_image=None):
    """Render the job into workdir. Returns (video path, thumbnail path)."""
    style = engine.STYLES.get(job.style)
    if style is None:
        raise ValueError(f"Unknown video style: {job.style}")
    selection = engine.Selection.from_job(job)
    ctx = engine.RenderContext(canvas=_canvas(job), options=job.options or {})
    if load_image is not None:
        ctx.load_image = load_image
    audio, music = _music(job, workdir)

    timeline = montage.build(
        selection,
        style.clips(selection, ctx),
        ctx,
        music=music,
        max_duration=settings.VIDEO_MAX_DURATION_SECONDS,
    )
    video_path, thumbnail_path = Path(workdir) / "video.mp4", Path(workdir) / "video.jpg"
    # Thumbnail: the first photo or face fully visible (not the cover or a chapter card).
    content_frame = min(thumbnail_frame(timeline), timeline.frame_count - 1)

    watch = _Watch(job, timeline.frame_count, timeline.fps)
    watch.check()
    with encoder.Encoder(
        video_path, ctx.canvas, timeline.fps, timeline.duration, audio=audio
    ) as output:
        for index, frame in enumerate(timeline.frames()):
            watch.check(index)
            if index == content_frame:
                _save_thumbnail(frame, thumbnail_path)
            output.write(frame)
        output.finish(timeout=watch.remaining())
    return video_path, thumbnail_path


def _finish(job, status, **fields):
    VideoJob.objects.filter(pk=job.pk).update(
        status=status, finished_at=timezone.now(), cancel_requested=False, **fields
    )
    job.refresh_from_db()


def run(job, load_image=None):
    """Render, store and mark the job done; failed or cancelled leave no files behind.

    Titles, credits and error messages use the site language, whatever the thread had.
    """
    with translation.override(settings.LANGUAGE_CODE):
        return _run(job, load_image)


def _run(job, load_image):
    started = time.monotonic()
    logger.info("event=video_started job=%s style=%s", job.pk, job.style)
    video_key = thumbnail_key = ""
    try:
        with tempfile.TemporaryDirectory(prefix="phototag-video-") as workdir:
            video_path, thumbnail_path = render(job, workdir, load_image)
            duration = encoder.probe(video_path)["duration"]
            video_key, thumbnail_key = storage.new_keys()
            size = storage.store(video_path, video_key)
            storage.store(thumbnail_path, thumbnail_key)
        _finish(
            job,
            Status.DONE,
            progress=100,
            error="",
            duration_seconds=duration,
            video_key=video_key,
            video_size=size,
            thumbnail_key=thumbnail_key,
        )
        logger.info(
            "event=video_done job=%s seconds=%.1f duration=%.1f bytes=%s",
            job.pk,
            time.monotonic() - started,
            duration,
            size,
        )
    except JobCancelled:
        _finish(job, Status.CANCELLED)
        logger.info("event=video_cancelled job=%s while=running", job.pk)
    except Exception as exc:
        for key in (video_key, thumbnail_key):
            storage.delete(key)
        if isinstance(exc, JobTimedOut):
            error = _("Se superó el tiempo máximo de %(seconds)d s.") % {
                "seconds": settings.VIDEO_JOB_TIMEOUT_SECONDS
            }
        elif isinstance(exc, montage.VideoTooLong):
            error = str(exc)
        else:
            error = _("No se pudo generar el vídeo: %(error)s") % {"error": exc}
        _finish(job, Status.FAILED, error=error[:2000])
        logger.exception("event=video_failed job=%s", job.pk)
    return job
