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


def _listed(items):
    """«a, b y c» (and «a and b» in English)."""
    items = list(items)
    if len(items) < 2:
        return "".join(items)
    return _("%(first)s y %(last)s") % {"first": ", ".join(items[:-1]), "last": items[-1]}


def music_warning(found):
    """What the video form warns about the automatic music (3.7): the anecdote tags
    without songs, or no songs at all. Nothing when Navidrome does not answer (the form
    says so on its own)."""
    from videos.services import music

    if not found.available:
        return ""
    tags = settings.VIDEO_ANECDOTE_MUSIC_TAGS
    if any(found.by_tag.get(music.normalize(tag)) for tag in tags):
        return ""
    if found.general or found.shareable or any(found.by_tag.values()):
        if not tags:
            return ""
        return _("Las etiquetas %(tags)s no tienen canciones; se usará la lista general.") % {
            "tags": _listed(tags)
        }
    return _("No hay canciones: el vídeo saldrá sin música.")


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
    """Format, music and pause of the form (3.7)."""
    data = data or {}
    fmt = data.get("format") if data.get("format") in FORMATS else canvas.LANDSCAPE
    try:
        pause = int(data.get("pause") or settings.ANECDOTE_VIDEO_PAUSE_SECONDS)
    except (TypeError, ValueError):
        pause = settings.ANECDOTE_VIDEO_PAUSE_SECONDS
    if pause not in PAUSES:
        pause = settings.ANECDOTE_VIDEO_PAUSE_SECONDS
    music = str(data.get("music") or "auto")
    return {"format": fmt, "pause": pause, "music": music, "color": "natural"}


def create(user, anecdote, options=None, replace=False, origin=VideoJob.Origin.MANUAL):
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
        anecdote.narration_seconds or 0, anecdote.protagonists.count(), options["pause"]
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
                source_fingerprint=source.fingerprint(anecdote, items),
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
    return video.source_fingerprint != source.fingerprint(anecdote)


# ---------------------------------------------------------------------------
# The night (4.1)
# ---------------------------------------------------------------------------


def waiting():
    """Anecdotes ready for their first video, newest first."""
    active = VideoJob.objects.filter(anecdote=OuterRef("pk"), status__in=VideoJob.ACTIVE_STATUSES)
    return (
        Anecdote.objects.filter(
            video__isnull=True,
            narration_status=Anecdote.NarrationStatus.READY,
            narration_words__isnull=False,
        )
        .exclude(narration_key="")
        .exclude(question_status=Anecdote.QuestionStatus.PENDING)
        .exclude(Exists(active))
        .order_by("-created_at", "-pk")
    )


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
