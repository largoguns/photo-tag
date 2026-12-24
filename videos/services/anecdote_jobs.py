"""One video per anecdote (docs/spec/anecdote-videos.md, section 4).

- An anecdote has at most one video: `Anecdote.video`, the current one. A unique partial
  index keeps a second job of the same anecdote from being queued while one is on its way.
- A new video replaces the old one only once it is done; if it fails, the old one stays.
- At night, up to VIDEO_ANECDOTE_AUTO_PER_NIGHT anecdotes without a video get theirs; the
  night never replaces a video, outdated or not.
- By hand, the author or an administrator; replacing asks for confirmation (`replace`).
"""

import logging

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef
from django.utils.translation import gettext as _

from accounts.services import audit
from catalog.models import Anecdote
from catalog.services import anecdotes
from videos.models import VideoJob
from videos.services import anecdote_video, canvas, queue
from videos.services.sources import anecdote as source

logger = logging.getLogger("videos")

PAUSES = (3, 5, 8)
FORMATS = (canvas.LANDSCAPE, canvas.VERTICAL)


def music_warning(found):
    """What the video form warns about the automatic music (3.7): no songs at all.
    Nothing when Navidrome does not answer (the form says so on its own); where a song
    would come from is `music_explanation`."""
    from videos.services import runner

    if not found.available or runner.anecdote_music(found)[0] != "none":
        return ""
    return _("No hay canciones: el vídeo saldrá sin música.")


def music_explanation(anecdote, found):
    """What «Automática» will do for this anecdote (3.5, 3.7): «Una canción de
    «Divertido», el tono de la anécdota.», or why it falls back."""
    from catalog.services import anecdote_mood
    from videos.services import runner

    if not found.available:
        return ""
    reason, tag = runner.anecdote_music(found, anecdote.mood)
    mood = anecdote_mood.name_of(anecdote.mood)
    if reason == "mood":
        return _("Una canción de «%(tag)s», el tono de la anécdota.") % {"tag": tag}
    if reason == "fallback":
        if mood:
            return _("Una canción de «%(tag)s»: «%(mood)s» no tiene canciones.") % {
                "tag": tag,
                "mood": mood,
            }
        return _("Una canción de «%(tag)s».") % {"tag": tag}
    if reason == "general":
        if mood:
            return _("Una canción de la lista general: «%(mood)s» no tiene canciones.") % {
                "mood": mood
            }
        return _("Una canción de la lista general.")
    return ""


def mood_without_songs(anecdote, found):
    """The anecdote's tone has no songs (and Navidrome answers): the fallback is used."""
    from videos.services import runner

    if not anecdote.mood or not found.available:
        return False
    return runner.anecdote_music(found, anecdote.mood)[0] != "mood"


class AlreadyHasVideo(Exception):
    """There is a video and the request did not say to replace it (HTTP 409)."""


def can_make(user, anecdote):
    return anecdotes.can_change(user, anecdote)


def active_job(anecdote):
    return (
        VideoJob.objects.filter(anecdote=anecdote, status__in=VideoJob.ACTIVE_STATUSES)
        .order_by("-created_at")
        .first()
    )


def current(anecdote):
    """The anecdote's video, if it is there and done."""
    video = anecdote.video
    if video is not None and video.status == VideoJob.Status.DONE and video.video_key:
        return video
    return None


def clean_options(data):
    """Format, music and pause of the form (3.7), and the style: the one given (a
    «Rehacer» that keeps it), else the current mode's."""
    data = data or {}
    style = data.get("style")
    style = style if style in anecdote_video.STYLES else anecdote_video.default_style()
    fmt = data.get("format") if data.get("format") in FORMATS else canvas.LANDSCAPE
    try:
        pause = int(data.get("pause") or settings.ANECDOTE_VIDEO_PAUSE_SECONDS)
    except (TypeError, ValueError):
        pause = settings.ANECDOTE_VIDEO_PAUSE_SECONDS
    if pause not in PAUSES:
        pause = settings.ANECDOTE_VIDEO_PAUSE_SECONDS
    music = str(data.get("music") or "auto")
    options = {"format": fmt, "pause": pause, "music": music, "color": "natural", "style": style}
    if style == anecdote_video.STORY:
        options.pop("pause")  # no countdown in a story
    return options


def create(
    user,
    anecdote,
    options=None,
    replace=False,
    origin=VideoJob.Origin.MANUAL,
    versions=True,
):
    """Queue the video of `anecdote`. Raises queue.VideoQueueError with the reason, or
    AlreadyHasVideo when it has one and `replace` was not confirmed."""
    if origin == VideoJob.Origin.MANUAL and not can_make(user, anecdote):
        from django.core.exceptions import PermissionDenied

        raise PermissionDenied
    code = source.missing(anecdote)
    if code:
        raise queue.VideoQueueError(source.missing_message(code))
    if active_job(anecdote) is not None:
        raise queue.VideoQueueError(_("El vídeo de esta anécdota ya se está generando."))
    if current(anecdote) is not None and not replace:
        raise AlreadyHasVideo
    options = clean_options(options)
    items = source.selection(anecdote)
    seconds = anecdote_video.total_seconds(
        anecdote.narration_seconds or 0,
        anecdote.protagonists.count(),
        options.get("pause", 0),
        options["style"],
    )
    options["natural_seconds"] = round(seconds, 1)
    try:
        with transaction.atomic():
            job = queue.enqueue(
                user=user,
                origin=origin,
                source_type=VideoJob.SourceType.ANECDOTE,
                anecdote=anecdote,
                style=VideoJob.Style.ANECDOTE,
                options=options,
                items=source.items_json(items),
                title=source.question_for(anecdote) or "",
                year_from=anecdote.era_year,
                year_to=anecdote.era_year,
                versions=versions,
                source_fingerprint=source.fingerprint(anecdote, items, options["style"], versions),
            )
    except IntegrityError:
        raise queue.VideoQueueError(_("El vídeo de esta anécdota ya se está generando.")) from None
    if user is not None:
        audit.log(
            user,
            "video.create",
            job,
            name=job.title,
            anecdote=anecdote.pk,
            replace=bool(current(anecdote)),
        )
    return job


def after_done(job):
    """Runner hook: the new video becomes the anecdote's and the old one goes."""
    if job.source_type != VideoJob.SourceType.ANECDOTE or not job.anecdote_id:
        return
    with transaction.atomic():
        anecdote = Anecdote.objects.select_for_update().filter(pk=job.anecdote_id).first()
        if anecdote is None:
            return
        old = anecdote.video_id
        Anecdote.objects.filter(pk=anecdote.pk).update(video=job)
        if old and old != job.pk:
            VideoJob.objects.filter(pk=old).delete()  # its files go through FileCleanup
    logger.info("event=anecdote_video_done anecdote=%s job=%s", job.anecdote_id, job.pk)


def outdated(anecdote):
    """The anecdote changed since its video was made (4.2): only says so."""
    video = current(anecdote)
    if video is None:
        return False
    return video.source_fingerprint != source.fingerprint(
        anecdote, style=anecdote_video.default_style(), versions=video.versions
    )


# ---------------------------------------------------------------------------
# The night (4.1)
# ---------------------------------------------------------------------------


def waiting():
    """Anecdotes ready for their first video, newest first."""
    active = VideoJob.objects.filter(anecdote=OuterRef("pk"), status__in=VideoJob.ACTIVE_STATUSES)
    rows = (
        Anecdote.objects.filter(
            video__isnull=True,
            narration_status=Anecdote.NarrationStatus.READY,
            narration_words__isnull=False,
        )
        .exclude(narration_key="")
        .exclude(Exists(active))
        .order_by("-created_at", "-pk")
    )
    if anecdotes.game_enabled():  # the riddle waits for its question; a story never waits
        rows = rows.exclude(question_status=Anecdote.QuestionStatus.PENDING)
    return rows


def tonight_count(night):
    return (
        VideoJob.objects.filter(
            source_type=VideoJob.SourceType.ANECDOTE,
            origin=VideoJob.Origin.AUTO,
            created_at__gte=night,
        )
        .exclude(status=VideoJob.Status.CANCELLED)
        .count()
    )


def queue_next(night):
    """Called by the night's tick after the birthdays: one anecdote video at a time."""
    if tonight_count(night) >= settings.VIDEO_ANECDOTE_AUTO_PER_NIGHT:
        return None
    for anecdote in waiting()[:20]:
        if source.missing(anecdote):
            continue
        try:
            job = create(None, anecdote, origin=VideoJob.Origin.AUTO)
        except (queue.VideoQueueError, AlreadyHasVideo) as exc:
            logger.info("event=anecdote_video_skipped anecdote=%s reason=%s", anecdote.pk, exc)
            continue
        logger.info("event=anecdote_video_queued anecdote=%s job=%s", anecdote.pk, job.pk)
        return job
    return None


# ---------------------------------------------------------------------------
# Restyling the existing videos (anecdotes.md story mode: anecdote_videos_restyle)
# ---------------------------------------------------------------------------


def restyle_rows():
    """Anecdotes whose current video has another style than the mode's, oldest first."""
    style = anecdote_video.default_style()
    rows = (
        Anecdote.objects.filter(
            video__status=VideoJob.Status.DONE,
            video__source_type=VideoJob.SourceType.ANECDOTE,
        )
        .exclude(video__video_key="")
        .select_related("video")
        .order_by("created_at", "pk")
    )
    return [a for a in rows if anecdote_video.style_of(a.video.options) != style]


def restyle_options(video):
    """The options of a «Rehacer el vídeo» in the current style that keeps the format and
    the song of `video` (its chosen one, or the one the automatic music picked)."""
    options = dict(video.options or {})
    song = (video.music or {}).get("id")
    return {
        "format": options.get("format") or canvas.LANDSCAPE,
        "pause": options.get("pause"),
        "music": str(song) if song else str(options.get("music") or "auto"),
        "style": anecdote_video.default_style(),
    }


def restyle(anecdote):
    """Queue the anecdote's video again in the current style, as an automatic job (behind
    the manual ones) that the night's clean-up leaves alone (`restyle`). The current
    video stays until the new one is done (after_done)."""
    job = create(
        None,
        anecdote,
        restyle_options(anecdote.video),
        replace=True,
        origin=VideoJob.Origin.AUTO,
    )
    job.options = dict(job.options or {}) | {"restyle": True}
    VideoJob.objects.filter(pk=job.pk).update(options=job.options)
    return job


# ---------------------------------------------------------------------------
# «En preparación» (5)
# ---------------------------------------------------------------------------

RUNNING, TONIGHT, READY_BY_HAND = "running", "tonight", "manual"


def state(anecdote):
    """(code, job): what the strip says of an anecdote without a video."""
    job = active_job(anecdote)
    if job is not None:
        return RUNNING, job
    code = source.missing(anecdote)
    if code:
        return code, None
    return TONIGHT, None


def preparing_for(user):
    """Anecdotes without a video the user may make: their own, every one for an
    administrator."""
    rows = anecdotes.visible_for(user).filter(video__isnull=True)
    if not user.is_catalog_admin:
        rows = rows.filter(author=user)
    return rows.order_by("-created_at", "-pk")
