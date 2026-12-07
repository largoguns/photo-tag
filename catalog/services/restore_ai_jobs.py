"""The AI restore queue: at night by default, right away when asked (docs/spec/restore-ai.md).

Jobs are ColorizeJob rows (operation «restore» or «restore_preview», engine «ai») with a
`schedule`: «night» ones run only inside RESTORE_AI_HOURS, in the order they were marked
and at most RESTORE_AI_NIGHTLY_MAX a night; «now» ones (and previews) at any time and
before any night one. They are heavy: never beside a video or a heavy colorize job, and
they have their own turn in the worker so classic previews never wait for them.
"""

import logging
from datetime import datetime, time, timedelta

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Case, IntegerField, Value, When
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from accounts.services import audit
from catalog.models import ColorizeJob, Photo, PhotoVariant, RestoreNight
from catalog.services import colorize_jobs, restore_ai_steps
from catalog.services.colorize_jobs import AI_ENGINE, ColorizeError
from scanner.services import restore_ai

logger = logging.getLogger("catalog")

Status = ColorizeJob.Status
Schedule = ColorizeJob.Schedule
RESTORE = ColorizeJob.Operation.RESTORE
PREVIEW = ColorizeJob.Operation.RESTORE_PREVIEW


# ---------------------------------------------------------------------------
# The night window
# ---------------------------------------------------------------------------


def parse_hours(text=None):
    """(start, end) times of «1-7» or «01:30-07:00»; the window may cross midnight."""

    def to_time(value):
        parts = [int(part) for part in value.strip().split(":")]
        return time(parts[0] % 24, parts[1] if len(parts) > 1 else 0)

    try:
        start, end = (text or settings.RESTORE_AI_HOURS).split("-")
        return to_time(start), to_time(end)
    except (TypeError, ValueError):
        return time(1), time(7)


def in_hours(now=None):
    start, end = parse_hours()
    current = timezone.localtime(now or timezone.now()).time()
    if start <= end:
        return start <= current < end
    return current >= start or current < end


def window_start(now=None):
    """Start of the current (or last) night window, as an aware datetime."""
    start, end = parse_hours()
    local = timezone.localtime(now or timezone.now())
    day = local.date()
    if (start > end and local.time() < end) or (start <= end and local.time() < start):
        day -= timedelta(days=1)
    return timezone.make_aware(datetime.combine(day, start), local.tzinfo)


def window_seconds():
    start, end = parse_hours()
    seconds = (end.hour * 60 + end.minute - start.hour * 60 - start.minute) * 60
    return seconds if seconds > 0 else seconds + 24 * 3600


# ---------------------------------------------------------------------------
# Marking, «Restaurar ahora», «Quitar de la cola»
# ---------------------------------------------------------------------------


def _check(user):
    if not restore_ai_steps.can_use(user):
        raise PermissionDenied


def active(photo):
    """The pending AI restoration of a photo (at most one), or None."""
    return ColorizeJob.objects.filter(
        photo=photo, operation=RESTORE, engine=AI_ENGINE, status__in=ColorizeJob.ACTIVE_STATUSES
    ).first()


def mark(user, photo, options=None, *, schedule=Schedule.NIGHT, audit_it=True):
    """Queue the AI restoration of a photo for tonight (or now). A photo already queued
    keeps its job: «now» moves it ahead, and its options are updated while it waits."""
    _check(user)
    options = restore_ai.options_from(options or {}, restore_ai_steps.offered())
    now = timezone.now()
    with transaction.atomic():
        Photo.objects.select_for_update().filter(pk=photo.pk).first()
        job = active(photo)
        if job is not None:
            if job.status == Status.QUEUED:
                if schedule == Schedule.NOW:
                    job.schedule = Schedule.NOW
                job.options = options
                job.save(update_fields=["schedule", "options"])
            return job
        job = ColorizeJob.objects.create(
            photo=photo,
            operation=RESTORE,
            engine=AI_ENGINE,
            options=options,
            requested_by=user,
            schedule=schedule,
            marked_at=now,
        )
    if audit_it:
        audit.log(user, "restore.request", photo, options=options, mode="ai", schedule=schedule)
    logger.info("event=restore_ai_marked job=%s photo=%s schedule=%s", job.pk, photo.pk, schedule)
    return job


def restore_now(user, job):
    """A night job goes ahead of the queue (it does not stop the running one)."""
    _check(user)
    if job.engine != AI_ENGINE or job.operation != RESTORE:
        raise PermissionDenied
    ColorizeJob.objects.filter(pk=job.pk, status=Status.QUEUED).update(schedule=Schedule.NOW)
    job.refresh_from_db()
    audit.log(user, "restore.now", job.photo)
    return job


def unmark(user, job):
    """«Quitar de la cola»: the job is cancelled."""
    if not (user and user.is_authenticated and user.is_catalog_admin):
        raise PermissionDenied
    return colorize_jobs.cancel(job, user)


def candidates(photos):
    """Of `photos`, the visible ones without an AI version nor an AI job waiting."""
    ids = [photo.pk for photo in photos]
    done = set(
        PhotoVariant.objects.filter(
            photo_id__in=ids, kind=PhotoVariant.Kind.RESTORED, engine=AI_ENGINE
        ).values_list("photo_id", flat=True)
    )
    queued = set(
        ColorizeJob.objects.filter(
            photo_id__in=ids,
            operation=RESTORE,
            engine=AI_ENGINE,
            status__in=ColorizeJob.ACTIVE_STATUSES,
        ).values_list("photo_id", flat=True)
    )
    visible = set(Photo.objects.visible().filter(pk__in=ids).values_list("pk", flat=True))
    return [p for p in photos if p.pk in visible and p.pk not in done and p.pk not in queued]


def mark_many(user, photos, options=None, label=""):
    """«Marcar para restaurar de noche» for a batch (no «now» in batches)."""
    _check(user)
    chosen = candidates(photos)
    if not chosen:
        raise ColorizeError(_("Todas esas fotos ya están restauradas con IA o en la cola."))
    for photo in chosen:
        mark(user, photo, options, audit_it=False)
    audit.log(user, "restore.batch", None, label=label, count=len(chosen), mode="ai")
    return len(chosen)


def queued_night():
    return ColorizeJob.objects.filter(
        operation=RESTORE, engine=AI_ENGINE, status=Status.QUEUED, schedule=Schedule.NIGHT
    )


def restored_tonight(now=None):
    """The night jobs done in the last night window (what the morning summary counts),
    with AI on the NAS or with Google's AI."""
    return ColorizeJob.objects.filter(
        operation=RESTORE,
        engine__in=(AI_ENGINE, "gemini"),
        schedule=Schedule.NIGHT,
        status=Status.DONE,
        started_at__gte=window_start(now) - timedelta(hours=1),
    )


# ---------------------------------------------------------------------------
# The worker turn
# ---------------------------------------------------------------------------


def claim_next(now=None):
    """The next AI job, marked as running: previews, then «now», then «night» ones (only
    inside the window and under the nightly limit). None if one is running, if a video or
    another heavy job is, or if there is nothing to do."""
    jobs = ColorizeJob.objects.filter(engine=AI_ENGINE)
    if jobs.filter(status=Status.RUNNING).exists():
        return None
    from videos.models import VideoJob

    if VideoJob.objects.filter(status=VideoJob.Status.RUNNING).exists():
        return None
    if colorize_jobs.heavy_running():
        return None
    queued = jobs.filter(status=Status.QUEUED)
    night = in_hours(now) and (
        ColorizeJob.objects.filter(
            operation=RESTORE,
            engine=AI_ENGINE,
            schedule=Schedule.NIGHT,
            started_at__gte=window_start(now),
        ).count()
        < settings.RESTORE_AI_NIGHTLY_MAX
    )
    if not night:
        queued = queued.exclude(operation=RESTORE, schedule=Schedule.NIGHT)
    queued = queued.annotate(
        first=Case(
            When(operation=PREVIEW, then=Value(0)),
            When(schedule=Schedule.NOW, then=Value(1)),
            default=Value(2),
            output_field=IntegerField(),
        )
    )
    for job in queued.order_by("first", "marked_at", "created_at", "id")[:5]:
        if ColorizeJob.objects.filter(pk=job.pk, status=Status.QUEUED).update(
            status=Status.RUNNING, started_at=now or timezone.now(), error=""
        ):
            job.refresh_from_db()
            return job
    return None


def run_next(now=None):
    """Worker job: steps not measured yet (at night), then the next AI job."""
    if in_hours(now) and restore_ai_steps.pending():
        if not colorize_jobs.heavy_running():
            restore_ai_steps.measure_pending()
        return None
    job = claim_next(now)
    if job is None:
        return None
    colorize_jobs.run(job)
    if job.operation == RESTORE and job.schedule == Schedule.NOW:
        notify_done(job)
    return job


# ---------------------------------------------------------------------------
# Notifications
# ---------------------------------------------------------------------------


def _push(users, build):
    from notifications.models import PushSubscription
    from notifications.services import push

    if not push.is_enabled():
        return 0
    sent = 0
    for subscription in PushSubscription.objects.filter(user__in=users, user__is_active=True):
        try:
            with translation.override(subscription.language):
                sent += push.send(subscription, build())
        except Exception:  # a notification must never break the worker
            logger.exception("event=restore_push_failed subscription=%s", subscription.pk)
    return sent


def notify_done(job):
    """«Restaurar ahora» finished: tell whoever asked."""
    from notifications.services import payloads

    job.refresh_from_db()
    if job.requested_by_id is None or job.status not in (Status.DONE, Status.FAILED):
        return 0
    url = reverse("photo_detail", args=[job.photo_id])

    def build():
        if job.status == Status.DONE:
            body = _("La foto restaurada con IA ya está lista.")
        else:
            body = _("No se pudo restaurar la foto con IA.")
        return payloads.build("restore", body, url, f"phototag-restore-{job.photo_id}")

    return _push([job.requested_by_id], build)


def send_morning_summary(now=None):
    """Worker job: «Esta noche se restauraron 42 fotos» to the administrators, once per
    night, after the window and outside the quiet hours. Nights without results say
    nothing."""
    from django.contrib.auth import get_user_model

    from accounts.models import Role
    from notifications.services import payloads
    from notifications.services.digest import in_quiet_hours

    now = now or timezone.now()
    if in_hours(now) or in_quiet_hours(now):
        return 0
    start = window_start(now)
    night, _created = RestoreNight.objects.get_or_create(started_at=start)
    if night.notified_at:
        return 0
    jobs = ColorizeJob.objects.filter(
        operation=RESTORE, engine=AI_ENGINE, schedule=Schedule.NIGHT, started_at__gte=start
    )
    done = jobs.filter(status=Status.DONE).count()
    failed = jobs.filter(status=Status.FAILED).count()
    # Google's AI (docs/spec/ai-editing-gemini.md): what its batch made, and the cost.
    from catalog.services import ai_edit_jobs

    paid_done, paid_failed, paid_spent = ai_edit_jobs.night_results(start)
    night.notified_at = now
    night.save(update_fields=["notified_at"])
    if not done and not failed and not paid_done and not paid_failed:
        return 0
    admins = get_user_model().objects.filter(role__in=(Role.ADMIN, Role.SUPERADMIN))
    url = reverse("gallery") + "?color=restored_tonight"

    def build():
        if done or failed:
            heading = ngettext(
                "Esta noche se restauró %(count)s foto",
                "Esta noche se restauraron %(count)s fotos",
                done,
            ) % {"count": done}
        else:
            heading = ngettext(
                "Esta noche se hizo %(count)s foto con IA de Google",
                "Esta noche se hicieron %(count)s fotos con IA de Google",
                paid_done,
            ) % {"count": paid_done}
        body = summary_body(done, failed)
        if paid_done or paid_failed:
            body = " ".join(
                part for part in (body, paid_body(paid_done, paid_failed, paid_spent)) if part
            )
        return payloads.build("restore", body, url, "phototag-restore-night", heading=heading)

    sent = _push(list(admins.values_list("pk", flat=True)), build)
    logger.info(
        "event=restore_night_summary done=%s failed=%s paid=%s devices=%s",
        done,
        failed,
        paid_done,
        sent,
    )
    return sent


def paid_body(done, failed, spent):
    """«12 con IA de Google (0,61 $).»"""
    from catalog.services.ai_edit_jobs import money

    text = ngettext(
        "%(count)s con IA de Google (%(cost)s).",
        "%(count)s con IA de Google (%(cost)s).",
        done,
    ) % {"count": done, "cost": money(spent)}
    if failed:
        text += " " + ngettext(
            "%(count)s falló con IA de Google.", "%(count)s fallaron con IA de Google.", failed
        ) % {"count": failed}
    return text


def summary_body(done, failed):
    if failed:
        return ngettext(
            "%(count)s no se pudo restaurar.", "%(count)s no se pudieron restaurar.", failed
        ) % {"count": failed}
    if done:
        return _("Toca para verlas.")
    return ""


# ---------------------------------------------------------------------------
# Administration
# ---------------------------------------------------------------------------


def summary(now=None):
    """For Administration → «Coloreado y restauración»."""
    queued = queued_night().count()
    start = window_start(now)
    last = ColorizeJob.objects.filter(
        operation=RESTORE, engine=AI_ENGINE, schedule=Schedule.NIGHT, started_at__gte=start
    )
    return {
        "steps": [restore_ai_steps.status(step) for step in restore_ai.STEPS],
        "restored": PhotoVariant.objects.filter(
            kind=PhotoVariant.Kind.RESTORED, engine=AI_ENGINE
        ).count(),
        "queued": queued,
        "nights": restore_ai_steps.nights_text(queued) if queued else "",
        "last_night": {
            "date": start,
            "done": last.filter(status=Status.DONE).count(),
            "failed": last.filter(status=Status.FAILED).count(),
        },
        "enabled": bool(restore_ai_steps.offered()),
    }
