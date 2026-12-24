"""Render one video job in the worker (docs/spec/videos.md, 8.2–8.4).

Everything happens in a local temporary folder that is removed when the job ends,
successfully or not; only the finished MP4 and its thumbnail reach the videos storage.
"""

import logging
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import cv2
from django.conf import settings
from django.utils import timezone, translation
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from videos.models import VideoJob
from videos.services import canvas as canvases
from videos.services import encoder, engine, montage, storage, timing
from videos.services import music as music_library
from videos.services.subsonic import Client, SubsonicError

logger = logging.getLogger("videos")

Status = VideoJob.Status
THUMBNAIL_WIDTH = 640
# A song that fails to download is tried again after these waits (s); then another song
# of the same pool, up to MUSIC_MAX_SONGS in all (docs/spec/videos.md, 10.5).
MUSIC_RETRY_WAITS = (5, 15)
MUSIC_MAX_SONGS = 3
DOWNLOAD_NOTICE = gettext_lazy("No se pudo descargar la canción: el vídeo se generó sin música.")


class JobCancelled(Exception):
    pass


class JobTimedOut(Exception):
    pass


def _canvas(job):
    return canvases.for_format(job.options.get("format", canvases.SQUARE))


@dataclass
class Music:
    """The song of a video, downloaded to the temporary folder, or why there is none."""

    path: Path | None = None
    credits: dict | None = None  # title, artist and licence for the final credits
    hold: float | None = None  # seconds per element with «Ajustar a la música»
    notice: str = ""

    @property
    def info(self):
        if not self.credits:
            return None
        return {**self.credits, "id": self.song_id, **(self.reason or {})}

    song_id: str = ""
    # Why the automatic music chose it (anecdotes, 3.5): {"reason": "mood", "mood": …},
    # {"reason": "fallback", "tag": …} or {"reason": "general"}.
    reason: dict | None = None
    # Last download error when there is no music after the retries (VideoJob.music_error).
    error: str = ""


def _previous_song(job):
    """Song of the last video of the same source, to avoid repeating it."""
    previous = (
        VideoJob.objects.filter(
            source_type=job.source_type,
            anecdote_id=job.anecdote_id,
            person_id=job.person_id,
            event_type_id=job.event_type_id,
            event_description=job.event_description,
            music__isnull=False,
        )
        .exclude(pk=job.pk)
        .order_by("-finished_at", "-pk")
        .first()
    )
    return (previous.music or {}).get("id") if previous else None


def _download(job, song, workdir):
    """Download and probe `song`, retrying after each wait of MUSIC_RETRY_WAITS.
    → (path, probed, last error, attempts); path is None when every attempt failed."""
    path = Path(workdir) / f"song.{song.suffix or 'audio'}"
    error = ""
    for attempt, wait in enumerate((*MUSIC_RETRY_WAITS, None), start=1):
        try:
            Client.from_settings().download(
                song.id, path, settings.NAVIDROME_MAX_SONG_MB * 1024 * 1024
            )
            return path, encoder.probe(path), "", attempt
        except (SubsonicError, encoder.EncoderError) as exc:
            prefix = "ffprobe: " if isinstance(exc, encoder.EncoderError) else ""
            error = f"{prefix}{exc}"[:255]
            path.unlink(missing_ok=True)
            logger.warning(
                "event=video_music_retry job=%s song=%s attempt=%s error=%s",
                job.pk,
                song.id,
                attempt,
                error,
            )
        if wait is not None:
            time.sleep(wait)
    return None, None, error, attempt


def _music(job, workdir, style, selection):
    """Choose and download the song of the job (10.2–10.5). Never fails the video."""
    options = job.options or {}
    choice = str(options.get("music") or "none")
    reason = None
    if choice == "none":
        return Music()
    found = music_library.library()
    if not found.available:
        return Music(notice=_("Navidrome no respondió: el vídeo se generó sin música."))
    if choice == "auto":
        previous = _previous_song(job)
        if style is None:  # an anecdote: its length is the voice's (anecdote-videos.md)
            natural = float(options.get("natural_seconds") or 60)
            mood = job.anecdote.mood if job.anecdote_id else ""

            def pick(failed):
                return anecdote_song(found, natural, previous, mood, exclude=failed)
        else:
            natural = timing.natural_seconds(style, selection, options)

            def pick(failed):
                song = music_library.automatic_song(
                    found,
                    job.event_type,
                    natural,
                    previous,
                    tags=options.get("music_tags") or None,  # a birthday's (life-dates.md)
                    exclude=failed,
                )
                return song, None

        song, reason = pick(set())
        if song is None:
            return Music(
                notice=_("No hay canciones en las playlists: el vídeo se generó sin música.")
            )
    else:
        hit = found.find(choice)
        if hit is None:
            return Music(
                notice=_("La canción ya no está en las playlists: el vídeo se generó sin música.")
            )
        song = hit[0]
        pick = None  # a song chosen by hand is only retried, never swapped

    # A failed download or probe is retried, then another song of the same pool (10.5).
    failed, attempts, error = set(), 0, ""
    while song is not None:
        path, probed, error, tries = _download(job, song, workdir)
        attempts += tries
        if path is not None:
            break
        failed.add(song.id)
        if pick is None or len(failed) >= MUSIC_MAX_SONGS:
            song = None
        else:
            song, reason = pick(failed)
    if song is None:
        logger.warning(
            "event=video_music_failed job=%s songs=%s attempts=%s error=%s",
            job.pk,
            len(failed),
            attempts,
            error,
        )
        return Music(notice=str(DOWNLOAD_NOTICE), error=error)
    kind = found.find(song.id)[1]
    seconds = probed["duration"] or song.duration
    # The shareable playlist's licence, and that of any imported song (Creative Commons
    # BY licences require crediting the author, docs/spec/music-tags.md).
    licence = probed["comment"][:120] if kind == music_library.SHAREABLE else ""
    licence = licence or music_library.licence_in(probed["comment"])
    hold = None
    if style is not None and options.get("fit_to_music", True) and seconds:
        hold = timing.fit_hold(style, selection, seconds, options=options)
    credits = {"title": song.title, "artist": song.artist, "license": licence}
    return Music(path=path, credits=credits, hold=hold, song_id=song.id, reason=reason)


def anecdote_music(found, mood=""):
    """Where the automatic music of an anecdote comes from (anecdote-videos.md, 3.5), in
    order: the tag of its tone, the first of VIDEO_ANECDOTE_MUSIC_TAGS with songs, the
    general list. → (reason, tag name): "mood", "fallback", "general" or "none"."""
    from catalog.services import anecdote_mood

    name = anecdote_mood.name_of(mood)
    if name and found.by_tag.get(music_library.normalize(name)):
        return "mood", name
    for tag in settings.VIDEO_ANECDOTE_MUSIC_TAGS:
        if found.by_tag.get(music_library.normalize(tag)):
            return "fallback", tag
    if found.general or found.shareable or any(found.by_tag.values()):
        return "general", ""
    return "none", ""


def anecdote_song(found, natural, avoid_id=None, mood="", exclude=()):
    """(song, why) for an anecdote's automatic music: among the candidates of
    `anecdote_music`, the closest in length and not the last one (nor one in `exclude`)."""
    reason, tag = anecdote_music(found, mood)
    tags = [tag] if reason in ("mood", "fallback") else None
    song = music_library.automatic_song(found, None, natural, avoid_id, tags=tags, exclude=exclude)
    why = {"reason": reason}
    if reason == "mood":
        why["mood"] = mood
    elif reason == "fallback":
        why["tag"] = tag
    return song, (why if song is not None else None)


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
    """Render the job into workdir. Returns (video path, thumbnail path, Music)."""
    if job.source_type == VideoJob.SourceType.ANECDOTE:
        from videos.services import anecdote_video

        song = _music(job, workdir, None, None)
        video_path, thumbnail_path, marks = anecdote_video.render(
            job, workdir, load_image, song=song
        )
        if marks.notice:
            song.notice = " ".join(filter(None, [song.notice, marks.notice]))
        options = dict(job.options or {}) | {"reveal_at": round(marks.reveal_at, 2)}
        VideoJob.objects.filter(pk=job.pk).update(options=options)
        job.options = options
        return video_path, thumbnail_path, song
    style = engine.STYLES.get(job.style)
    if style is None:
        raise ValueError(f"Unknown video style: {job.style}")
    selection = engine.Selection.from_job(job)
    song = _music(job, workdir, style, selection)
    options = dict(job.options or {})
    if song.hold:
        options["hold_seconds"] = song.hold
    ctx = engine.RenderContext(canvas=_canvas(job), options=options, versions=job.versions)
    if load_image is not None:
        ctx.load_image = load_image

    timeline = montage.build(
        selection,
        style.clips(selection, ctx),
        ctx,
        music=song.credits,
        max_duration=settings.VIDEO_MAX_DURATION_SECONDS,
    )
    video_path, thumbnail_path = Path(workdir) / "video.mp4", Path(workdir) / "video.jpg"
    # Thumbnail: the first photo or face fully visible (not the cover or a chapter card).
    content_frame = min(thumbnail_frame(timeline), timeline.frame_count - 1)

    watch = _Watch(job, timeline.frame_count, timeline.fps)
    watch.check()
    with encoder.Encoder(
        video_path, ctx.canvas, timeline.fps, timeline.duration, audio=song.path
    ) as output:
        for index, frame in enumerate(timeline.frames()):
            watch.check(index)
            if index == content_frame:
                _save_thumbnail(frame, thumbnail_path)
            output.write(frame)
        output.finish(timeout=watch.remaining())
    return video_path, thumbnail_path, song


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
    # A video made again (video_music_redo) replaces its files once the new ones are stored.
    old_keys = [key for key in (job.video_key, job.thumbnail_key) if key]
    try:
        with tempfile.TemporaryDirectory(prefix="phototag-video-") as workdir:
            video_path, thumbnail_path, song = render(job, workdir, load_image)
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
            music=song.info,
            notice=song.notice[:255],
            music_error=song.error[:255],
        )
        if old_keys:
            from catalog.models import FileCleanup

            FileCleanup.objects.bulk_create(
                [FileCleanup(kind=FileCleanup.Kind.VIDEO, name=key) for key in old_keys]
            )
        try:
            from videos.services import auto

            auto.after_done(job)
        except Exception:
            logger.exception("event=video_after_done_failed job=%s", job.pk)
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
