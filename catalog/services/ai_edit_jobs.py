"""Restoring and colorizing with Google's AI: the queue (docs/spec/ai-editing-gemini.md).

Jobs are ColorizeJob rows with engine «gemini» (operation «restore» or «colorize») and a
`schedule`, like the AI restore queue: «night» ones go in one batch at GEMINI_BATCH_HOUR
(half price), «now» ones as an immediate request as soon as the worker picks them up. They
do not use the worker's CPU (Google does the work), so they never wait for heavy jobs nor
videos. Every request is reserved in the budget first (catalog/services/ai_budget.py).

What is saved is Google's answer as it came, only put back on the photo's frame and size
(framing.back and framing.align): no post-processing, so the result is the chat's.

«Restaurar y colorear a la vez» is two jobs, as in Gemini's chat: the restore job and a
colorize job of the restored version that waits for it (`options["after"]` = the restore
job). Both requests are reserved before the first is sent; when the restoration is saved
the colour job is released: «now», right after it; at night, in a second batch that same
night. The colour request continues the restoration's conversation (the photo, the restore
instructions and the model's answer as it came, kept beside the restored version: see
variant_storage.write_chat), then «Ahora colorea la imagen restaurada que acabas de generar…».

`web` never sees the key: the worker writes what is offered in AiProviderStatus
(refresh_status) and the pages read it from there.
"""

import hashlib
import logging
import time as clock
from datetime import datetime, time, timedelta

import cv2
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from accounts.services import audit
from catalog.models import (
    AiBatch,
    AiProviderStatus,
    AiTrial,
    AiUsage,
    ColorizeJob,
    FileCleanup,
    Photo,
    PhotoVariant,
)
from catalog.services import ai_budget, colorize_jobs, variant_storage
from catalog.services.colorize_jobs import ColorizeError
from scanner.services import ai_edit, colorize, images
from scanner.services.ai_edit import base, framing, prompts

logger = logging.getLogger("catalog")

ENGINE = "gemini"
Status = ColorizeJob.Status
Schedule = ColorizeJob.Schedule
Pause = AiProviderStatus.Pause
RESTORE = ColorizeJob.Operation.RESTORE
COLORIZE = ColorizeJob.Operation.COLORIZE
NORMAL, MAX = "normal", "max"
RETRIES = 3
RETRY_WAIT = 2  # seconds, doubled each time
STATUS_EVERY = timedelta(hours=1)
TRIAL_KEEP = timedelta(days=7)
TRIAL_MAX = 10
ANOMALY_FACTOR = 2


# ---------------------------------------------------------------------------
# What is offered (read by web from the status row)
# ---------------------------------------------------------------------------


def status():
    return ai_budget.status_row()


def offered():
    """The engine exists: the worker has a key and said so."""
    row = AiProviderStatus.objects.filter(provider=ENGINE).first()
    return bool(row is not None and row.configured)


def can_use(user):
    return bool(user and user.is_authenticated and user.is_catalog_admin and offered())


def paused(row=None, now=None):
    """(reason, message) while paused, else ("", "")."""
    row = row or status()
    if not row.paused_reason:
        return "", ""
    if row.paused_until is not None and (now or timezone.now()) >= row.paused_until:
        return "", ""
    return row.paused_reason, row.paused_message


def qualities(row=None):
    """[(quality, label)] offered: «Normal» and, with GEMINI_MODEL_PRO, «Máxima»."""
    row = row or status()
    rows = [(NORMAL, _("Normal"))]
    if (row.models_info or {}).get(MAX):
        rows.append((MAX, _("Máxima")))
    return rows


def price(quality, operation, batch, row=None):
    """USD of one photo, from the prices the worker wrote; 0 if unknown. Restoring and
    colorizing is the two requests."""
    row = row or status()
    if operation == base.RESTORE_COLORIZE:
        return price(quality, "restore", batch, row) + price(quality, "colorize", batch, row)
    table = (row.prices or {}).get(quality) or (row.prices or {}).get(NORMAL) or {}
    return float((table.get(operation) or {}).get("batch" if batch else "now", 0) or 0)


def money(amount):
    """«0,10 $»: two decimals, the decimal comma of the interface."""
    from django.utils.formats import number_format

    return f"{number_format(amount, 2)} $"


def now_state(quality, operation, row=None, now=None):
    """Whether «ahora» can be asked and why not: {price, text, ok, reason}."""
    row = row or status()
    cost = price(quality, operation, False, row)
    left = ai_budget.remaining(now)
    reason, message = paused(row, now)
    if reason:
        why = message or row.get_paused_reason_display()
    elif cost > left + 1e-9:
        why = _("No cabe en el presupuesto de este mes.")
    else:
        why = ""
    return {
        "price": cost,
        "price_text": money(cost),
        "left_text": money(left),
        "ok": not why,
        "reason": why,
    }


# ---------------------------------------------------------------------------
# The worker writes the status (the key never leaves it)
# ---------------------------------------------------------------------------


def _fingerprint(key):
    return hashlib.sha256(key.encode()).hexdigest()[:12] if key else ""


def refresh_status(now=None, force=False):
    """Worker: what the engine offers, written for `web`. Hourly, at start-up, and when an
    administrator asks «Comprobar conexión» (a free call)."""
    now = now or timezone.now()
    row = status()
    provider = ai_edit.get_provider()
    requested = row.check_requested_at and (
        row.checked_at is None or row.check_requested_at > row.checked_at
    )
    if not force and not requested and now - row.updated_at < STATUS_EVERY and row.configured:
        return row
    configured = provider is not None and provider.available()[0]
    row.configured = configured
    row.updated_at = now
    if not configured:
        row.models_info, row.prices = {}, {}
        row.save()
        return row
    fingerprint = _fingerprint(getattr(provider, "api_key", "") or settings.GEMINI_API_KEY)
    if row.paused_reason == Pause.AUTH and fingerprint != row.key_fingerprint:
        _unpause(row)  # a new key
    if row.paused_reason and row.paused_until is not None and now >= row.paused_until:
        _unpause(row)
    row.key_fingerprint = fingerprint
    models = provider.models()
    row.models_info = models
    row.budget = float(settings.GEMINI_MONTHLY_BUDGET_USD)
    sizes = {"restore": settings.GEMINI_RESTORE_SIZE, "colorize": settings.GEMINI_COLORIZE_SIZE}
    row.prices = {
        quality: {
            operation: {
                "now": provider.price(model, size, False),
                "batch": provider.price(model, size, True),
            }
            for operation, size in sizes.items()
        }
        for quality, model in models.items()
        if model
    }
    if requested or force:
        _check(row, provider, now)
    row.save()
    return row


def _check(row, provider, now):
    row.checked_at = now
    try:
        seen = provider.check()
    except base.AiEditError as exc:
        row.check_ok, row.check_message, row.seen_models = False, str(exc), []
        if exc.pause:
            _pause(row, exc, now, save=False)
        return
    wanted = [model for model in (row.models_info or {}).values() if model]
    missing = [model for model in wanted if not any(name.startswith(model) for name in seen)]
    row.seen_models = [name for name in seen if "image" in name][:30]
    row.check_ok = not missing
    row.check_message = (
        _("Modelo no encontrado: %(models)s") % {"models": ", ".join(missing)} if missing else ""
    )


def request_check(user):
    """«Comprobar conexión»: the worker makes the call on its next turn."""
    _admin(user)
    AiProviderStatus.objects.filter(pk=status().pk).update(check_requested_at=timezone.now())


def _pause(row, error, now=None, save=True):
    now = now or timezone.now()
    if isinstance(error, base.AuthError):
        reason, until = Pause.AUTH, None
        message = _("La clave de Gemini no es válida.")
    elif isinstance(error, (base.QuotaExceeded, base.NoCredit)):
        reason = Pause.NO_CREDIT if isinstance(error, base.NoCredit) else Pause.QUOTA
        local = timezone.localtime(now)
        until = timezone.make_aware(
            datetime.combine(local.date() + timedelta(days=1), time(0)), local.tzinfo
        )
        message = _(
            "Google ha rechazado las peticiones: sin saldo o tope alcanzado. Revisa AI Studio."
        )
    else:
        reason, until = Pause.ANOMALY, None
        message = _("Un lote ha costado más del doble de lo previsto. Revisa AI Studio.")
    row.paused_reason, row.paused_until, row.paused_message = reason, until, message
    if save:
        row.save(update_fields=["paused_reason", "paused_until", "paused_message"])
    logger.warning("event=ai_edit_paused reason=%s", reason)
    _warn_admins(row, "pause", reason, message)


def _unpause(row):
    row.paused_reason, row.paused_until, row.paused_message = "", None, ""
    notified = dict(row.notified or {})
    notified.pop("pause", None)
    row.notified = notified


def resume(user):
    """«Reanudar»: the engine works again (the jobs are still in the queue)."""
    _admin(user)
    row = status()
    _unpause(row)
    row.save(update_fields=["paused_reason", "paused_until", "paused_message", "notified"])
    audit.log(user, "ai_edit.resume", None)
    return row


def _admin(user):
    if not (user and user.is_authenticated and user.is_catalog_admin):
        raise PermissionDenied


# ---------------------------------------------------------------------------
# Asking for a version
# ---------------------------------------------------------------------------


def operation_of(job):
    """The operation of the job's one request: «restore» or «colorize»."""
    return "restore" if job.operation == RESTORE else "colorize"


def priced_operation(options):
    """What a request costs as asked: restoring and colorizing is both requests."""
    if options.get("then_colorize"):
        return base.RESTORE_COLORIZE
    return options.get("operation") or "restore"


def options_from(data, photo, kind, row=None):
    """The validated options of a request. `kind`: «restore» or «colorize». Restoring and
    colorizing a monochrome photo is a restoration with `then_colorize` (and the colour
    options for the second request)."""
    row = row or status()
    data = data or {}
    quality = data.get("quality") if data.get("quality") in dict(qualities(row)) else NORMAL
    monochrome = colorize_jobs.is_monochrome(photo)
    options = {"operation": kind, "quality": quality}
    if kind == "restore" and data.get("also_colorize") and monochrome:
        options["then_colorize"] = True
    if kind == "colorize" or options.get("then_colorize"):
        options["hint"] = prompts.clean_hint(data.get("hint"))
    if kind == "colorize" and data.get("from_restored"):
        if colorize_jobs.restored_variant(photo) is not None:
            options["source"] = "restored"
    return options


def _child_options(options, parent):
    """The colour job that follows a restoration: from the restored version."""
    return {
        "operation": "colorize",
        "quality": options.get("quality", NORMAL),
        "hint": options.get("hint", ""),
        "source": "restored",
        "after": parent.pk,
    }


def child_of(job):
    """The colour job waiting for this restoration, if any."""
    if job.operation != RESTORE:
        return None
    return (
        ColorizeJob.objects.filter(
            photo_id=job.photo_id,
            engine=ENGINE,
            operation=COLORIZE,
            status__in=ColorizeJob.ACTIVE_STATUSES,
            options__after=job.pk,
        )
        .order_by("pk")
        .first()
    )


def _sync_child(job, options, schedule, now=None):
    """The colour job of a restoration asked with «Restaurar y colorear a la vez»."""
    child = child_of(job)
    if not options.get("then_colorize"):
        if child is not None:
            ai_budget.release_job(child, "not asked")
            _finish(child, Status.CANCELLED)
        return None
    wanted = _child_options(options, job)
    if child is not None:
        child.options, child.schedule = wanted, schedule
        child.save(update_fields=["options", "schedule"])
        return child
    if active(job.photo, COLORIZE) is not None:
        return None  # a colour job of its own is already waiting
    return ColorizeJob.objects.create(
        photo=job.photo,
        operation=COLORIZE,
        engine=ENGINE,
        options=wanted,
        requested_by=job.requested_by,
        schedule=schedule,
        marked_at=job.marked_at or now or timezone.now(),
    )


def active(photo, operation=RESTORE):
    return ColorizeJob.objects.filter(
        photo=photo,
        operation=operation,
        engine=ENGINE,
        status__in=ColorizeJob.ACTIVE_STATUSES,
    ).first()


def mark(user, photo, kind, data=None, *, schedule=Schedule.NIGHT, audit_it=True, now=None):
    """Queue a version with Google's AI: tonight (in the batch) or now (full price). A
    photo already waiting keeps its job: «now» moves it ahead."""
    if not can_use(user):
        raise PermissionDenied
    if kind == "colorize" and not colorize_jobs.is_monochrome(photo):
        raise ColorizeError(_("Solo se pueden colorear fotos en blanco y negro o monocromas."))
    row = status()
    options = options_from(data, photo, kind, row)
    if schedule == Schedule.NOW:
        state = now_state(options["quality"], priced_operation(options), row, now)
        if not state["ok"]:
            raise ColorizeError(state["reason"])
    operation = RESTORE if kind == "restore" else COLORIZE
    with transaction.atomic():
        Photo.objects.select_for_update().filter(pk=photo.pk).first()
        job = active(photo, operation)
        if job is not None:
            if job.status == Status.QUEUED and not job.provider_batch and not _waiting(job):
                job.options = options
                if schedule == Schedule.NOW:
                    job.schedule = Schedule.NOW
                job.save(update_fields=["options", "schedule"])
                if operation == RESTORE:
                    _sync_child(job, options, job.schedule, now)
            return job
        job = ColorizeJob.objects.create(
            photo=photo,
            operation=operation,
            engine=ENGINE,
            options=options,
            requested_by=user,
            schedule=schedule,
            marked_at=now or timezone.now(),
        )
        if operation == RESTORE:
            _sync_child(job, options, schedule, now)
    if audit_it:
        action = "restore.request" if kind == "restore" else "colorize.request"
        audit.log(user, action, photo, engine=ENGINE, schedule=schedule, **_audit(options))
    logger.info("event=ai_edit_marked job=%s photo=%s schedule=%s", job.pk, photo.pk, schedule)
    return job


def _audit(options):
    audit_options = {key: options[key] for key in ("operation", "quality") if key in options}
    if options.get("then_colorize"):
        audit_options["operation"] = base.RESTORE_COLORIZE
    return audit_options


def _waiting(job):
    """A colour job still waiting for its restoration."""
    return "after" in (job.options or {})


def do_now(user, job, now=None):
    """«Hacer ahora» on a job of the night queue (not yet sent)."""
    if not can_use(user) or job.engine != ENGINE:
        raise PermissionDenied
    state = now_state(job.options.get("quality", NORMAL), priced_operation(job.options), now=now)
    if not state["ok"]:
        raise ColorizeError(state["reason"])
    ColorizeJob.objects.filter(pk=job.pk, status=Status.QUEUED, provider_batch="").update(
        schedule=Schedule.NOW
    )
    child = child_of(job)
    if child is not None:
        ColorizeJob.objects.filter(pk=child.pk).update(schedule=Schedule.NOW)
    job.refresh_from_db()
    audit.log(user, "ai_edit.now", job.photo)
    return job


def candidates(photos, kind):
    """Of `photos`, those that can be sent: visible, without a version of this engine nor
    a job waiting (and monochrome, to colorize)."""
    ids = [photo.pk for photo in photos]
    variant_kind = PhotoVariant.Kind.RESTORED if kind == "restore" else PhotoVariant.Kind.COLORIZED
    operation = RESTORE if kind == "restore" else COLORIZE
    done = set(
        PhotoVariant.objects.filter(photo_id__in=ids, kind=variant_kind, engine=ENGINE).values_list(
            "photo_id", flat=True
        )
    )
    waiting = set(
        ColorizeJob.objects.filter(
            photo_id__in=ids,
            operation=operation,
            engine=ENGINE,
            status__in=ColorizeJob.ACTIVE_STATUSES,
        ).values_list("photo_id", flat=True)
    )
    visible = set(Photo.objects.visible().filter(pk__in=ids).values_list("pk", flat=True))
    return [
        photo
        for photo in photos
        if photo.pk in visible
        and photo.pk not in done
        and photo.pk not in waiting
        and (kind == "restore" or colorize_jobs.is_monochrome(photo))
    ]


def batch_estimate(count, kind, quality=NORMAL, now=None, coloured=0):
    """For a batch: total cost at night and how many fit in this month's budget.
    `coloured`: of a restore batch, the photos also colorized (a second request each)."""
    operation = "restore" if kind == "restore" else "colorize"
    each = price(quality, operation, True)
    total = each * count + price(quality, "colorize", True) * coloured
    queued = queued_night().count()
    left = max(0.0, ai_budget.remaining(now) - queued * each)
    average = total / count if count else each
    fit = count if not average else min(count, int((left + 1e-9) // average))
    return {
        "count": count,
        "total": round(total, 2),
        "total_text": money(total),
        "each_text": money(each),
        "fit": fit,
        "month": _month_name(ai_budget.next_month(now)),
    }


def _month_name(value):
    from django.utils.formats import date_format

    return date_format(value, "F").lower()


def mark_many(user, photos, kind, data=None, label=""):
    """A batch from the gallery or an event: always at night."""
    if not can_use(user):
        raise PermissionDenied
    chosen = candidates(photos, kind)
    if not chosen:
        raise ColorizeError(_("Todas esas fotos ya tienen esa versión o están en la cola."))
    for photo in chosen:
        mark(user, photo, kind, data, audit_it=False)
    audit.log(user, f"{kind}.batch", None, label=label, count=len(chosen), engine=ENGINE)
    return len(chosen)


def queued_night():
    """The night jobs that can go in a batch (a colour job waiting for its restoration
    cannot yet)."""
    return ColorizeJob.objects.filter(
        engine=ENGINE, status=Status.QUEUED, schedule=Schedule.NIGHT, provider_batch=""
    ).exclude(options__has_key="after")


# ---------------------------------------------------------------------------
# Preparing a request and making the versions of its answer
# ---------------------------------------------------------------------------


def _model(job, row=None):
    row = row or status()
    models = row.models_info or {}
    quality = job.options.get("quality", NORMAL)
    return models.get(quality) or models.get(NORMAL) or settings.GEMINI_MODEL


def _size(operation):
    return (
        settings.GEMINI_COLORIZE_SIZE if operation == "colorize" else settings.GEMINI_RESTORE_SIZE
    )


def _source(job):
    """(image the request starts from, «original» or «restored»)."""
    if job.operation == COLORIZE and job.options.get("source") == "restored":
        restored = colorize_jobs.restored_variant(job.photo)
        if restored is not None:
            image = cv2.imread(str(variant_storage.path(restored.image_key)), cv2.IMREAD_COLOR)
            if image is not None:
                return image, "restored", restored
    # original on purpose (best-version-everywhere.md)
    image = cv2.imread(str(images.photo_path(job.photo.file_name)), cv2.IMREAD_COLOR)
    if image is None:
        raise ColorizeError(_("No se pudo leer la foto."))
    return image, "original", None


def _request(job, key, row=None):
    """(base.Request, framed) of a job. Colorizing a restored version made by Google's AI
    with the same model continues its conversation (_conversation); otherwise the request
    is the image and the instructions."""
    image, _origin, restored = _source(job)
    operation = operation_of(job)
    model = _model(job, row)
    hint = job.options.get("hint", "")
    chat = _conversation(job, restored, model)
    if chat is not None:
        history, framed = chat
        request = base.Request(
            key=key,
            model=model,
            jpeg=b"",
            prompt=prompts.build(operation, hint, step_two=True),
            aspect_ratio=framed.aspect_ratio,
            image_size=_size(operation),
            history=history,
        )
        return request, framed
    framed = framing.prepare(image)
    request = base.Request(
        key=key,
        model=model,
        jpeg=framed.jpeg,
        prompt=prompts.build(operation, hint),
        aspect_ratio=framed.aspect_ratio,
        image_size=_size(operation),
    )
    return request, framed


def _conversation(job, restored, model):
    """(history, framed) of the restoration that made `restored`, to colorize it as step 2
    of the chat, or None: not from Google's AI, another model (its signatures only hold
    for the same one), or the photo changed since (rotated)."""
    if job.operation != COLORIZE or restored is None or restored.engine != ENGINE:
        return None
    chat = variant_storage.read_chat(restored.image_key)
    if not chat or chat.get("model") != model or not chat.get("answer"):
        return None
    original = cv2.imread(str(images.photo_path(job.photo.file_name)), cv2.IMREAD_COLOR)
    if original is None:
        return None
    framed = framing.prepare(original)
    if list(framed.original) != list(chat.get("frame", {}).get("original", [])):
        return None
    history = [{"role": "user", "jpeg": framed.jpeg, "text": chat["prompt"]}, chat["answer"]]
    return history, framed


def _sent_options(request, framed):
    """What a job remembers of its request: the frame (to put the answer back) and whether
    it continued a conversation."""
    return {"frame": _frame_options(framed), "conversation": bool(request.history)}


def chat_of(model, prompt, framed, result):
    """What is kept of a restoration to continue it later: model, instructions, frame and
    the model's answer as it came. None if the provider gave no turn."""
    if not result.turn:
        return None
    return {
        "model": model,
        "prompt": prompt,
        "prompt_version": prompts.PROMPT_VERSION,
        "frame": _frame_options(framed),
        "answer": result.turn,
    }


def _frame_options(framed):
    return {
        "aspect_ratio": framed.aspect_ratio,
        "size": list(framed.size),
        "rect": [round(v, 3) for v in framed.rect],
        "original": list(framed.original),
    }


def _framed_from(options):
    frame = options["frame"]
    return framing.Framed(
        b"",
        frame["aspect_ratio"],
        tuple(frame["size"]),
        tuple(frame["rect"]),
        tuple(frame["original"]),
    )


def versions_from(job, answer_bytes, framed, cost, batched):
    """The version of an answer: Google's image as it came, aligned with the start image and
    with its exact size. AlignmentFailed if the model reframed the photo."""
    source, origin, restored = _source(job)
    answer = framing.back(framing.decode(answer_bytes), framed)
    aligned, correlation = framing.align(source, answer, settings.GEMINI_ALIGN_MIN)
    operation = operation_of(job)
    options = {
        "mode": ENGINE,
        "operation": operation,
        "quality": job.options.get("quality", NORMAL),
        "model": _model(job),
        "size": _size(operation),
        "batch": batched,
        "prompt_version": prompts.PROMPT_VERSION,
        "correlation": round(correlation, 3),
        "cost": cost,
        "source": origin,
    }
    if operation == "restore":
        return [(PhotoVariant.Kind.RESTORED, aligned, options)]
    options["hint"] = job.options.get("hint", "")
    options["conversation"] = bool(job.options.get("conversation"))
    if restored is not None:
        options["restored_at"] = restored.created_at.isoformat()
        options["restored_variant"] = restored.pk
    return [(PhotoVariant.Kind.COLORIZED, aligned, options)]


def save_versions(job, results):
    """Store the versions; the restored one first (the colour one may start from it)."""
    variant = None
    original_options = job.options
    for kind, image, options in results:
        job.options = {**original_options, **options}
        if kind == PhotoVariant.Kind.COLORIZED and options.get("source") == "restored":
            restored = colorize_jobs.restored_variant(job.photo)
            if restored is not None and "restored_at" not in options:
                job.options["restored_at"] = restored.created_at.isoformat()
                job.options["restored_variant"] = restored.pk
        saved = colorize_jobs._save_variant(job, colorize.encode_jpeg(image), kind)
        variant = variant or saved
    job.options = original_options
    return variant


def _finish(job, status_value, error="", variant=None):
    ColorizeJob.objects.filter(pk=job.pk).update(
        status=status_value, error=error, variant=variant, finished_at=timezone.now()
    )
    job.refresh_from_db()
    if job.operation == RESTORE:
        settle_children()


def settle_children():
    """The colour jobs waiting for a restoration: released when it is done (they can be
    sent), dropped (with their reservation) when it failed or was cancelled."""
    released = []
    for child in ColorizeJob.objects.filter(
        engine=ENGINE, status=Status.QUEUED, options__has_key="after"
    ):
        parent = ColorizeJob.objects.filter(pk=child.options["after"]).first()
        if parent is not None and parent.status in ColorizeJob.ACTIVE_STATUSES:
            continue
        if parent is not None and parent.status == Status.DONE:
            options = {key: value for key, value in child.options.items() if key != "after"}
            options["after_job"] = parent.pk
            ColorizeJob.objects.filter(pk=child.pk).update(options=options)
            released.append(child.pk)
            continue
        ai_budget.release_job(child, "restoration not done")
        ColorizeJob.objects.filter(pk=child.pk).update(
            status=Status.FAILED,
            error=_("No se pudo restaurar la foto, así que no se ha coloreado."),
            finished_at=timezone.now(),
        )
    return released


def _settle(usage, result_usage, model, batched, provider, error=""):
    """Charge what the provider said it used; release if it reported nothing."""
    real = provider.cost(model, result_usage, batched) if result_usage else None
    if real is not None:
        return ai_budget.charge(usage, real, error)
    if result_usage:
        return ai_budget.charge(usage, None, error)
    return ai_budget.release(usage, error)


def _apply(job, result, framed, usage, provider, batched):
    """An answer arrived: charge it, make the versions, finish the job."""
    model = usage.model
    real = provider.cost(model, result.usage, batched)
    ai_budget.charge(usage, real)
    cost = real if real is not None else usage.estimated
    if ColorizeJob.objects.filter(pk=job.pk, cancel_requested=True).exists():
        _finish(job, Status.CANCELLED)
        return job
    try:
        variant = save_versions(job, versions_from(job, result.image, framed, cost, batched))
    except framing.AlignmentFailed as exc:
        _finish(job, Status.FAILED, _("La IA cambió el encuadre."))
        logger.warning("event=ai_edit_reframed job=%s correlation=%.2f", job.pk, exc.correlation)
        return job
    except Exception:
        _finish(job, Status.FAILED, _("No se pudo guardar la versión."))
        logger.exception("event=ai_edit_failed job=%s", job.pk)
        return job
    chat = chat_of(model, prompts.build(RESTORE), framed, result)
    if job.operation == RESTORE and chat is not None:
        try:
            variant_storage.write_chat(variant.image_key, chat)
        except OSError:  # the version stays; colorizing it later is a request of its own
            logger.warning("event=ai_edit_chat_not_saved job=%s", job.pk)
    _finish(job, Status.DONE, variant=variant)
    logger.info("event=ai_edit_done job=%s photo=%s batch=%s", job.pk, job.photo_id, batched)
    return job


# ---------------------------------------------------------------------------
# «Ahora»: one immediate request at a time
# ---------------------------------------------------------------------------


def claim_now():
    jobs = ColorizeJob.objects.filter(engine=ENGINE, schedule=Schedule.NOW, provider_batch="")
    if jobs.filter(status=Status.RUNNING).exists():
        return None
    ready = jobs.filter(status=Status.QUEUED).exclude(options__has_key="after")
    for job in ready.order_by("marked_at", "created_at", "id")[:5]:
        if ColorizeJob.objects.filter(pk=job.pk, status=Status.QUEUED).update(
            status=Status.RUNNING, started_at=timezone.now(), error=""
        ):
            job.refresh_from_db()
            return job
    return None


def run_now(now=None, sleep=clock.sleep):
    """Worker job: the next «now» job, if the engine works and is not paused."""
    provider = ai_edit.get_provider()
    if provider is None or not provider.available()[0]:
        return None
    row = status()
    if paused(row, now)[0]:
        return None
    job = claim_now()
    if job is None:
        return None
    job = _run_immediate(job, provider, row, sleep)
    if job.status == Status.DONE and job.operation == RESTORE:
        follow = ColorizeJob.objects.filter(
            engine=ENGINE,
            status=Status.QUEUED,
            schedule=Schedule.NOW,
            options__after_job=job.pk,
        ).first()
        if follow is not None and ColorizeJob.objects.filter(
            pk=follow.pk, status=Status.QUEUED
        ).update(status=Status.RUNNING, started_at=timezone.now(), error=""):
            follow.refresh_from_db()
            _run_immediate(follow, provider, status(), sleep)
    return job


def _reservation(job):
    """A reservation made for this job when its restoration was sent, not used yet."""
    return AiUsage.objects.filter(
        job=job, status=AiUsage.Status.RESERVED, batch__isnull=True
    ).first()


def _reserve(job, model, size, batched, estimate, now=None):
    """The reservation of a job's request, and of the colour request that follows a
    restoration: both or none. (usage, child usage or None), or None if they do not fit."""
    usage = _reservation(job)
    if usage is None:
        usage = ai_budget.reserve(
            job=job,
            model=model,
            operation=operation_of(job),
            size=size,
            batched=batched,
            estimate=estimate,
            now=now,
        )
    if usage is None:
        return None
    child = child_of(job)
    if child is None or _reservation(child) is not None:
        return usage, None
    child_model = _model(child)
    child_size = _size("colorize")
    provider = ai_edit.get_provider()
    child_usage = ai_budget.reserve(
        job=child,
        model=child_model,
        operation="colorize",
        size=child_size,
        batched=batched,
        estimate=provider.price(child_model, child_size, batched),
        now=now,
    )
    if child_usage is None:
        ai_budget.release(usage, "the colour request does not fit")
        return None
    return usage, child_usage


def _run_immediate(job, provider, row, sleep):
    try:
        request, framed = _request(job, f"job-{job.pk}", row)
    except ColorizeError as exc:
        _finish(job, Status.FAILED, str(exc))
        return job
    job.options = {**job.options, **_sent_options(request, framed)}
    ColorizeJob.objects.filter(pk=job.pk).update(options=job.options)
    estimate = provider.price(request.model, request.image_size, False)
    for attempt in range(RETRIES):
        reserved = _reserve(job, request.model, request.image_size, False, estimate)
        if reserved is None:
            _finish(job, Status.FAILED, _("Presupuesto de IA del mes agotado."))
            _warn_budget()
            return job
        usage = reserved[0]
        try:
            result = provider.edit(request)
        except base.Transient as exc:
            ai_budget.release(usage, str(exc))
            logger.warning("event=ai_edit_retry job=%s attempt=%s", job.pk, attempt + 1)
            if attempt + 1 < RETRIES:
                sleep(RETRY_WAIT * 2**attempt)
            continue
        except base.AiEditError as exc:
            _settle(usage, exc.usage, request.model, False, provider, str(exc))
            if exc.pause:
                _pause(status(), exc)
                child = child_of(job)
                if child is not None:
                    ai_budget.release_job(child, str(exc))
                ColorizeJob.objects.filter(pk=job.pk).update(status=Status.QUEUED, started_at=None)
                job.refresh_from_db()
                return job
            _finish(job, Status.FAILED, _refused_text(exc))
            return job
        return _apply(job, result, framed, usage, provider, False)
    _finish(job, Status.FAILED, _("No se pudo contactar con la IA de Google."))
    return job


def _refused_text(exc):
    if isinstance(exc, base.Refused):
        return _("Rechazada por el proveedor: %(why)s") % {"why": str(exc)[:200]}
    return str(exc)[:300]


# ---------------------------------------------------------------------------
# The night: one batch at GEMINI_BATCH_HOUR, polled until it finishes
# ---------------------------------------------------------------------------


def batch_moment(now=None):
    local = timezone.localtime(now or timezone.now())
    moment = datetime.combine(local.date(), time(settings.GEMINI_BATCH_HOUR % 24))
    return timezone.make_aware(moment, local.tzinfo)


def batch_due(now=None):
    """Within three hours after GEMINI_BATCH_HOUR and nothing sent since then tonight."""
    now = now or timezone.now()
    moment = batch_moment(now)
    if not moment <= now < moment + timedelta(hours=3):
        return False
    return not AiBatch.objects.filter(submitted_at__gte=moment).exists()


def submit_night(now=None):
    """Worker: the night jobs that fit in the budget, in one batch per model."""
    now = now or timezone.now()
    provider = ai_edit.get_provider()
    if provider is None or not provider.available()[0] or not batch_due(now):
        return []
    row = status()
    if paused(row, now)[0]:
        return []
    pending = list(queued_night().select_related("photo").order_by("marked_at", "created_at", "id"))
    return _submit(provider, row, pending, now)


def _submit(provider, row, pending, now):
    """The jobs that fit in the budget, in one batch per model."""
    if not pending:
        return []
    groups, waiting = {}, 0
    for job in pending:
        try:
            request, framed = _request(job, f"job-{job.pk}-{int(now.timestamp())}", row)
        except ColorizeError as exc:
            _finish(job, Status.FAILED, str(exc))
            continue
        estimate = provider.price(request.model, request.image_size, True)
        reserved = _reserve(job, request.model, request.image_size, True, estimate, now)
        if reserved is None:
            waiting = len(pending) - sum(len(rows) for rows in groups.values())
            break
        groups.setdefault(request.model, []).append((job, request, framed, reserved[0]))
    if waiting:
        _warn_budget(waiting, now)
    batches = []
    for model, rows in groups.items():
        batches.append(_send(provider, model, rows, now))
    return [batch for batch in batches if batch is not None]


def submit_follow_ups(provider, now=None):
    """After importing a batch: the colour jobs of the restorations just saved go in a
    second batch that same night (their reservation was made with the restoration)."""
    now = now or timezone.now()
    row = status()
    if paused(row, now)[0]:
        return []
    jobs = list(
        queued_night()
        .filter(options__has_key="after_job")
        .select_related("photo")
        .order_by("marked_at", "created_at", "id")
    )
    return _submit(provider, row, jobs, now)


def _send(provider, model, rows, now):
    try:
        batch_id = provider.submit_batch([request for _job, request, _framed, _usage in rows])
    except base.AiEditError as exc:
        for *_rest, usage in rows:
            ai_budget.release(usage, str(exc))
        if exc.pause:
            _pause(status(), exc, now)
        logger.warning("event=ai_edit_batch_failed error=%s", exc)
        return None
    batch = AiBatch.objects.create(
        provider=ENGINE,
        provider_batch=batch_id,
        model=model,
        jobs=len(rows),
        estimated=round(sum(usage.estimated for *_rest, usage in rows), 4),
        submitted_at=now,
    )
    for job, request, framed, usage in rows:
        job.options = {**job.options, **_sent_options(request, framed)}
        ColorizeJob.objects.filter(pk=job.pk).update(
            status=Status.RUNNING,
            started_at=now,
            provider_batch=batch_id,
            provider_request_key=request.key,
            options=job.options,
        )
        AiUsage.objects.filter(pk=usage.pk).update(batch=batch)
    logger.info("event=ai_edit_batch_sent batch=%s jobs=%s", batch.pk, len(rows))
    return batch


def poll_batches(now=None):
    """Worker: every GEMINI_BATCH_POLL_MINUTES, the open batches; import the finished ones
    and give up on those older than GEMINI_BATCH_TIMEOUT_HOURS."""
    now = now or timezone.now()
    provider = ai_edit.get_provider()
    if provider is None:
        return 0
    every = timedelta(minutes=settings.GEMINI_BATCH_POLL_MINUTES)
    handled = 0
    for batch in AiBatch.objects.filter(state__in=(AiBatch.State.PENDING, AiBatch.State.RUNNING)):
        if now - batch.submitted_at > timedelta(hours=settings.GEMINI_BATCH_TIMEOUT_HOURS):
            _give_up(provider, batch, now)
            handled += 1
            continue
        if batch.polled_at and now - batch.polled_at < every:
            continue
        try:
            state = provider.poll_batch(batch.provider_batch)
        except base.AiEditError as exc:
            AiBatch.objects.filter(pk=batch.pk).update(polled_at=now, error=str(exc)[:2000])
            if exc.pause:
                _pause(status(), exc, now)
            continue
        AiBatch.objects.filter(pk=batch.pk).update(polled_at=now, state=state)
        batch.refresh_from_db()
        if state == base.SUCCEEDED:
            import_batch(provider, batch, now)
            handled += 1
        elif state in base.FINISHED:
            _back_to_queue(batch, now, state)
            handled += 1
    return handled


def _batch_jobs(batch):
    return ColorizeJob.objects.filter(provider_batch=batch.provider_batch).select_related("photo")


def _back_to_queue(batch, now, state):
    """The batch did not finish: its jobs wait for the next night, nothing charged."""
    for job in _batch_jobs(batch):
        ai_budget.release_job(job, state)
        child = child_of(job)
        if child is not None:
            ai_budget.release_job(child, state)  # reserved again with the restoration
        options = {key: value for key, value in job.options.items() if key != "frame"}
        if job.cancel_requested:
            ColorizeJob.objects.filter(pk=job.pk).update(
                status=Status.CANCELLED, finished_at=now, provider_batch="", options=options
            )
            continue
        ColorizeJob.objects.filter(pk=job.pk).update(
            status=Status.QUEUED,
            started_at=None,
            provider_batch="",
            provider_request_key="",
            options=options,
        )
    AiBatch.objects.filter(pk=batch.pk).update(state=state, finished_at=now)
    logger.warning("event=ai_edit_batch_returned batch=%s state=%s", batch.pk, state)


def _give_up(provider, batch, now):
    try:
        provider.cancel_batch(batch.provider_batch)
    except base.AiEditError as exc:
        logger.warning("event=ai_edit_batch_cancel_failed batch=%s error=%s", batch.pk, exc)
    _back_to_queue(batch, now, AiBatch.State.CANCELLED)


def import_batch(provider, batch, now=None):
    """The answers of a finished batch: versions, real cost, and a pause if it cost more
    than twice the estimate."""
    now = now or timezone.now()
    try:
        results = provider.fetch_batch(batch.provider_batch)
    except base.AiEditError as exc:
        AiBatch.objects.filter(pk=batch.pk).update(error=str(exc)[:2000])
        return batch
    done = failed = 0
    for job in _batch_jobs(batch):
        usage = AiUsage.objects.filter(job=job, batch=batch, status=AiUsage.Status.RESERVED).first()
        result = results.get(job.provider_request_key)
        if result is None:
            if usage is not None:
                ai_budget.release(usage, "no answer")
            _finish(job, Status.FAILED, _("La IA de Google no devolvió respuesta."))
            failed += 1
            continue
        if result.error is not None or not result.image:
            if usage is not None:
                _settle(usage, result.usage, batch.model, True, provider, str(result.error))
            _finish(job, Status.FAILED, _refused_text(result.error or base.Refused("no image")))
            failed += 1
            continue
        if usage is None:  # should not happen: charge the estimate on a new row
            usage = AiUsage.objects.create(
                job=job,
                batch=batch,
                provider=ENGINE,
                model=batch.model,
                operation=operation_of(job),
                size=_size(operation_of(job)),
                batched=True,
                estimated=provider.price(batch.model, _size(operation_of(job)), True),
            )
        framed = _framed_from(job.options)
        finished = _apply(job, result, framed, usage, provider, True)
        if finished.status == Status.DONE:
            done += 1
        else:
            failed += 1
    real = round(
        sum(row.amount for row in AiUsage.objects.filter(batch=batch).exclude(status="released")),
        4,
    )
    AiBatch.objects.filter(pk=batch.pk).update(
        state=AiBatch.State.SUCCEEDED, done=done, failed=failed, real=real, finished_at=now
    )
    batch.refresh_from_db()
    if batch.estimated and real > ANOMALY_FACTOR * batch.estimated:
        _pause(status(), base.AiEditError("anomaly"), now)
    logger.info("event=ai_edit_batch_done batch=%s done=%s failed=%s", batch.pk, done, failed)
    settle_children()
    submit_follow_ups(provider, now)
    return batch


def tick(now=None):
    """Worker job (every minute): the status for `web`, tonight's batch, the open ones and
    the old trials."""
    refresh_status(now)
    settle_children()
    submit_night(now)
    poll_batches(now)
    purge_trials(now)


def recover_interrupted():
    """At start-up: «now» jobs cut by a restart failed (their reservation goes back); the
    ones in a batch keep waiting for it."""
    jobs = ColorizeJob.objects.filter(engine=ENGINE, status=Status.RUNNING, provider_batch="")
    for job in jobs:
        ai_budget.release_job(job, "interrupted")
    return jobs.update(
        status=Status.FAILED,
        finished_at=timezone.now(),
        error=_("Interrumpido al reiniciar el servicio."),
    )


# ---------------------------------------------------------------------------
# Warnings to the administrators (each once until the situation changes)
# ---------------------------------------------------------------------------


def _admins():
    from accounts.models import Role

    return list(
        get_user_model()
        .objects.filter(role__in=(Role.ADMIN, Role.SUPERADMIN), is_active=True)
        .values_list("pk", flat=True)
    )


def _warn_admins(row, topic, value, body):
    notified = dict(row.notified or {})
    if notified.get(topic) == value:
        return 0
    notified[topic] = value
    AiProviderStatus.objects.filter(pk=row.pk).update(notified=notified)
    row.notified = notified
    from catalog.services.restore_ai_jobs import _push
    from notifications.services import payloads

    url = reverse("admin_ai")

    def build():
        return payloads.build("restore", body, url, f"phototag-ai-{topic}", heading=_("IA de pago"))

    return _push(_admins(), build)


def _warn_budget(waiting=0, now=None):
    month = ai_budget.month_start(now).strftime("%Y-%m")
    if waiting:
        body = ngettext(
            "Presupuesto de IA del mes agotado: %(count)s foto espera a %(month)s.",
            "Presupuesto de IA del mes agotado: %(count)s fotos esperan a %(month)s.",
            waiting,
        ) % {"count": waiting, "month": _month_name(ai_budget.next_month(now))}
    else:
        body = _("Presupuesto de IA del mes agotado.")
    _warn_admins(status(), "budget", month, body)


# ---------------------------------------------------------------------------
# The morning summary and Administration
# ---------------------------------------------------------------------------


def night_results(start):
    """(done, failed, spent) of the night jobs finished since `start`."""
    jobs = ColorizeJob.objects.filter(
        engine=ENGINE, schedule=Schedule.NIGHT, finished_at__gte=start
    )
    spent = sum(
        row.amount
        for row in AiUsage.objects.filter(
            batched=True, created_at__gte=start - timedelta(hours=1), status="charged"
        )
    )
    return (
        jobs.filter(status=Status.DONE).count(),
        jobs.filter(status=Status.FAILED).count(),
        round(spent, 2),
    )


def summary(now=None):
    row = status()
    charged, reserved = ai_budget.spent(now)
    limit = ai_budget.budget()
    reason, message = paused(row, now)
    open_batch = AiBatch.objects.filter(
        state__in=(AiBatch.State.PENDING, AiBatch.State.RUNNING)
    ).first()
    last = AiBatch.objects.exclude(state__in=(AiBatch.State.PENDING, AiBatch.State.RUNNING)).first()
    return {
        "row": row,
        "configured": row.configured,
        "paused": reason,
        "paused_message": message,
        "models": row.models_info or {},
        "budget": limit,
        "charged": charged,
        "reserved": reserved,
        "left": max(0.0, round(limit - charged - reserved, 2)),
        "percent": min(100, round(100 * (charged + reserved) / limit)) if limit else 0,
        "history": ai_budget.history(),
        "queued_night": queued_night().count(),
        "queued_now": ColorizeJob.objects.filter(
            engine=ENGINE, schedule=Schedule.NOW, status=Status.QUEUED
        ).count(),
        "open_batch": open_batch,
        "last_batch": last,
        "usage": list(
            AiUsage.objects.exclude(provider="text")  # the free text engine has its own card
            .select_related("job", "trial")
            .order_by("-created_at", "-pk")[:20]
        ),
        "errors": list(
            ColorizeJob.objects.filter(engine=ENGINE, status=Status.FAILED).order_by(
                "-finished_at", "-pk"
            )[:10]
        ),
        "trials": list(AiTrial.objects.select_related("photo")[:40]),
    }


# ---------------------------------------------------------------------------
# Trials (ai_edit_trial): compare before launching the batch
# ---------------------------------------------------------------------------


def run_trial(photo_ids, operation="restore", models=None, sleep=clock.sleep):
    """Immediate requests of a few photos to each configured model; the results go to the
    cache (AiTrial), not to versions. Returns the trials."""
    provider = ai_edit.get_provider()
    if provider is None:
        raise ColorizeError(_("La IA de pago no está configurada."))
    if len(photo_ids) > TRIAL_MAX:
        raise ColorizeError(_("Como mucho %(count)s fotos.") % {"count": TRIAL_MAX})
    if operation not in base.OPERATIONS:
        raise ColorizeError(_("Operación no válida."))
    refresh_status(force=False)
    models = models or [model for model in provider.models().values() if model]
    trials = []
    for photo in Photo.objects.filter(pk__in=photo_ids).order_by("pk"):
        if operation != "restore" and not colorize_jobs.is_monochrome(photo):
            continue
        for model in models:
            trials.append(_trial(provider, photo, operation, model))
    return trials


def _trial(provider, photo, operation, model):
    """One request → one AiTrial with Google's image as it came (on the photo's frame). A
    restoration keeps its conversation, so the version saved from it can be colorized as
    step 2 of the chat."""
    # original on purpose (best-version-everywhere.md)
    image = cv2.imread(str(images.photo_path(photo.file_name)), cv2.IMREAD_COLOR)
    trial = AiTrial.objects.create(photo=photo, provider=ENGINE, model=model, operation=operation)

    def failed(error, **fields):
        AiTrial.objects.filter(pk=trial.pk).update(error=error, **fields)
        trial.refresh_from_db()
        return trial

    if image is None:
        return failed(_("No se pudo leer la foto."))
    framed = framing.prepare(image)
    size = _size(operation)
    request = base.Request(
        key=f"trial-{trial.pk}",
        model=model,
        jpeg=framed.jpeg,
        prompt=prompts.build(operation),
        aspect_ratio=framed.aspect_ratio,
        image_size=size,
    )
    estimate = provider.price(model, size, False)
    usage = ai_budget.reserve(
        trial=trial, model=model, operation=operation, size=size, batched=False, estimate=estimate
    )
    if usage is None:
        return failed(_("Presupuesto de IA del mes agotado."))
    try:
        result = provider.edit(request)
    except base.AiEditError as exc:
        _settle(usage, exc.usage, model, False, provider, str(exc))
        return failed(_refused_text(exc))
    real = provider.cost(model, result.usage, False)
    ai_budget.charge(usage, real)
    cost = real if real is not None else estimate
    try:
        answer = framing.back(framing.decode(result.image), framed)
        aligned, correlation = framing.align(image, answer, settings.GEMINI_ALIGN_MIN)
    except (framing.AlignmentFailed, ValueError):
        return failed(_("La IA cambió el encuadre."), cost=cost)
    key, _size_bytes = variant_storage.store(colorize.encode_jpeg(aligned), "trials")
    chat = chat_of(model, request.prompt, framed, result) if operation == "restore" else None
    if chat is not None:
        variant_storage.write_chat(key, chat)
    options = {"correlation": round(correlation, 3), "prompt_version": prompts.PROMPT_VERSION}
    AiTrial.objects.filter(pk=trial.pk).update(image_key=key, cost=cost, options=options)
    trial.refresh_from_db()
    return trial


def save_trial(user, trial):
    """«Guardar como versión»: the trial becomes the restored or colour version."""
    _admin(user)
    if not trial.image_key:
        raise ColorizeError(_("Esa prueba no tiene imagen."))
    path = variant_storage.path(trial.image_key)
    if not path.exists():
        raise ColorizeError(_("Esa prueba no tiene imagen."))
    kind = (
        PhotoVariant.Kind.COLORIZED if trial.operation == "colorize" else PhotoVariant.Kind.RESTORED
    )
    job = ColorizeJob(
        photo=trial.photo,
        operation=COLORIZE if kind == PhotoVariant.Kind.COLORIZED else RESTORE,
        engine=ENGINE,
        requested_by=user,
        options={
            "mode": ENGINE,
            "operation": trial.operation,
            "model": trial.model,
            "quality": MAX if trial.model == (status().models_info or {}).get(MAX) else NORMAL,
            "trial": True,
            "batch": False,
            "cost": trial.cost,
            "source": "original",
            **(trial.options or {}),
        },
    )
    size = path.stat().st_size
    variant = colorize_jobs._save_variant(job, None, kind, stored=(trial.image_key, size))
    AiTrial.objects.filter(pk=trial.pk).update(saved_variant=variant)
    audit.log(user, "ai_edit.trial_saved", trial.photo, model=trial.model)
    return variant


def purge_trials(now=None):
    old = AiTrial.objects.filter(created_at__lt=(now or timezone.now()) - TRIAL_KEEP)
    kept = set(PhotoVariant.objects.values_list("image_key", flat=True))
    keys = [key for key in old.values_list("image_key", flat=True) if key and key not in kept]
    FileCleanup.objects.bulk_create(
        [FileCleanup(kind=FileCleanup.Kind.PHOTO, name=key) for key in keys]
    )
    return old.delete()[0]
