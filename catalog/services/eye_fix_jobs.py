"""The eye corrections the worker does (docs/spec/eye-color.md, 3, 6 and 7).

Only the worker writes images: web creates EyeFixJob / EyeFixBatch rows and this module,
run by the worker, does them.

- The «Ojos» tool: a job per «Ver cómo queda» (a preview), applied on «Aplicar».
- Versions saved in web (uploaded from outside, trials kept): corrected right away.
- Batches: one job per version, applied directly; the tool's jobs always go first.
- «Quitar ajustes» and «Deshacer»: back to the engine's image or to the one before a batch.

Every correction starts from the engine's image (`raw_key`), never from a corrected one.
"""

import logging
from datetime import timedelta

import cv2
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from catalog.models import (
    EyeFixBatch,
    EyeFixJob,
    EyeMeasureRun,
    FileCleanup,
    Person,
    PhotoVariant,
)
from catalog.services import display, eye_colors, variant_storage
from scanner.services import colorize, eye_color

logger = logging.getLogger(__name__)

Status = EyeFixJob.Status
Action = EyeFixJob.Action
BatchStatus = EyeFixBatch.Status

OPEN = (Status.QUEUED, Status.RUNNING, Status.PREVIEW)
PREVIEW_KEEP = timedelta(hours=24)
KEEP_UNDO_BATCHES = 10  # the images before a batch are kept for the last ones only
TOOL_ROUND = 20  # tool jobs per call, so one call never runs for long


class EyeFixError(Exception):
    pass


def _admin(user):
    if not user or not user.is_authenticated or not user.is_catalog_admin:
        raise PermissionDenied


# ---------------------------------------------------------------------------
# Web side: asking
# ---------------------------------------------------------------------------


def tool_job(variant):
    """The open job of the «Ojos» tool for a version, or None."""
    return (
        EyeFixJob.objects.filter(
            variant=variant, batch=None, action=Action.FIX, apply_directly=False, status__in=OPEN
        )
        .order_by("-created_at", "-pk")
        .first()
    )


def _discard_open(variant):
    """Only one open job per version: a new one discards the previous."""
    EyeFixJob.objects.filter(
        variant=variant, batch=None, apply_directly=False, status__in=OPEN
    ).update(status=Status.DISCARDED, finished_at=timezone.now())


def clean_faces(variant, faces):
    """The tool's choices, checked: [{face_id, mode, lab?, intensity, circles?}] of the
    version's own faces."""
    allowed = {face.pk for face in eye_colors.version_faces(variant.photo)}
    result = []
    for item in faces or []:
        try:
            face_id = int(item.get("face_id"))
        except (TypeError, ValueError):
            continue
        mode = item.get("mode")
        if face_id not in allowed or mode not in ("reference", "color", "skip"):
            continue
        entry = {"face_id": face_id, "mode": mode}
        try:
            entry["intensity"] = min(1.2, max(0.5, float(item.get("intensity") or 1)))
        except (TypeError, ValueError):
            entry["intensity"] = 1.0
        if mode == "color":
            lab = eye_color.hex_to_lab(item.get("hex")) if item.get("hex") else item.get("lab")
            if not lab or len(lab) != 3:
                continue
            entry["lab"] = [float(v) for v in lab]
            if item.get("hex"):
                entry["hex"] = item["hex"]
        circles = []
        for circle in item.get("circles") or []:
            try:
                x, y, r = (float(circle[k]) for k in ("x", "y", "r"))
            except (KeyError, TypeError, ValueError):
                continue
            if 0 <= x <= variant.photo.width and 0 <= y <= variant.photo.height and 0 < r < 500:
                circles.append({"x": round(x, 1), "y": round(y, 1), "r": round(r, 1)})
        if circles:
            entry["circles"] = circles[:2]
        result.append(entry)
    return result


def request_preview(user, variant, faces, save_reference=()):
    """«Ver cómo queda»."""
    _admin(user)
    faces = clean_faces(variant, faces)
    persons = set(Person.objects.filter(pk__in=list(save_reference)).values_list("pk", flat=True))
    owners = {f.pk: f.person_id for f in eye_colors.version_faces(variant.photo)}
    keep = [
        {"person_id": owners[entry["face_id"]], "lab": entry["lab"]}
        for entry in faces
        if entry["mode"] == "color" and owners.get(entry["face_id"]) in persons
    ]
    with transaction.atomic():
        _discard_open(variant)
        job = EyeFixJob.objects.create(
            variant=variant, faces=faces, save_reference=keep, created_by=user
        )
    return job


def request_apply(user, job):
    _admin(user)
    updated = EyeFixJob.objects.filter(pk=job.pk, status=Status.PREVIEW).update(
        apply_requested=True
    )
    if not updated:
        raise EyeFixError(_("Esta vista previa ya no se puede aplicar."))
    from accounts.services import audit

    audit.log(user, "eye_fix.apply", job.variant.photo, variant=job.variant_id)
    job.refresh_from_db()
    return job


def discard(user, job):
    _admin(user)
    EyeFixJob.objects.filter(pk=job.pk, status__in=OPEN, apply_requested=False).update(
        status=Status.DISCARDED, finished_at=timezone.now()
    )


def request_remove(user, variant):
    """«Quitar ajustes»: back to the engine's image."""
    _admin(user)
    from accounts.services import audit

    with transaction.atomic():
        _discard_open(variant)
        job = EyeFixJob.objects.create(
            variant=variant, action=Action.REMOVE, apply_directly=True, created_by=user
        )
    audit.log(user, "eye_fix.remove", variant.photo, variant=variant.pk)
    return job


def request_undo(user, done):
    """«Deshacer» one version of a batch."""
    _admin(user)
    if done.status != Status.APPLIED or (done.report or {}).get("undone"):
        raise EyeFixError(_("Esta corrección ya no se puede deshacer."))
    return EyeFixJob.objects.create(
        variant=done.variant,
        action=Action.UNDO,
        apply_directly=True,
        report={"undo_of": done.pk},
        created_by=user,
    )


def corrected_versions():
    """The coloured versions whose image has corrected eyes: they keep the engine's in
    raw_key (eye_colors --undo-all)."""
    return PhotoVariant.objects.filter(kind=PhotoVariant.Kind.COLORIZED).exclude(raw_key="")


def stop_open_work():
    """Drop the tool's open jobs and cancel the open batches. Returns how many."""
    now = timezone.now()
    jobs = EyeFixJob.objects.filter(status__in=OPEN).update(
        status=Status.DISCARDED, finished_at=now
    )
    batches = EyeFixBatch.objects.filter(status__in=EyeFixBatch.OPEN_STATUSES).update(
        status=EyeFixBatch.Status.CANCELLED, finished_at=now
    )
    return jobs + batches


# --- Batches ----------------------------------------------------------------------------


def open_batch():
    return EyeFixBatch.objects.filter(status__in=EyeFixBatch.OPEN_STATUSES).first()


def create_batch(user, scope, options=None):
    """«Lanzar». Only one batch at a time."""
    if user is not None:
        _admin(user)
    options = {
        "redo": bool((options or {}).get("redo")),
        "redo_manual": bool((options or {}).get("redo") and (options or {}).get("redo_manual")),
    }
    with transaction.atomic():
        if (
            EyeFixBatch.objects.select_for_update()
            .filter(status__in=EyeFixBatch.OPEN_STATUSES)
            .exists()
        ):
            raise EyeFixError(_("Ya hay una corrección en marcha."))
        batch = EyeFixBatch.objects.create(scope=scope, options=options, created_by=user)
    if user is not None:
        from accounts.services import audit

        audit.log(user, "eye_fix.batch", None, batch=batch.pk, scope=scope.get("type"))
    return batch


def pause(user, batch):
    _admin(user)
    EyeFixBatch.objects.filter(
        pk=batch.pk, status__in=(BatchStatus.QUEUED, BatchStatus.RUNNING)
    ).update(status=BatchStatus.PAUSED)


def resume(user, batch):
    _admin(user)
    EyeFixBatch.objects.filter(pk=batch.pk, status=BatchStatus.PAUSED).update(
        status=BatchStatus.RUNNING
    )


def cancel(user, batch):
    """What is done stays; the rest is not done."""
    _admin(user)
    now = timezone.now()
    with transaction.atomic():
        updated = EyeFixBatch.objects.filter(
            pk=batch.pk, status__in=EyeFixBatch.OPEN_STATUSES
        ).update(status=BatchStatus.CANCELLED, finished_at=now)
        if updated:
            batch.jobs.filter(status=Status.QUEUED).update(status=Status.DISCARDED, finished_at=now)


def undo_batch(user, batch):
    """«Deshacer todo el lote»: every version of the batch back to its state before it."""
    _admin(user)
    with transaction.atomic():
        if (
            EyeFixBatch.objects.select_for_update()
            .filter(status__in=EyeFixBatch.OPEN_STATUSES)
            .exists()
        ):
            raise EyeFixError(_("Ya hay una corrección en marcha."))
        EyeFixBatch.objects.filter(pk=batch.pk).update(
            status=BatchStatus.RUNNING, undoing=True, finished_at=None
        )
    from accounts.services import audit

    audit.log(user, "eye_fix.batch_undo", None, batch=batch.pk)


def request_measure(user):
    """«Medir de nuevo todas las caras»."""
    _admin(user)
    run = EyeMeasureRun.objects.filter(finished_at=None).first()
    return run or EyeMeasureRun.objects.create(requested_by=user)


# ---------------------------------------------------------------------------
# Worker side: doing
# ---------------------------------------------------------------------------


def _read(key):
    image = cv2.imread(str(variant_storage.path(key)), cv2.IMREAD_COLOR)
    if image is None:
        raise EyeFixError(f"unreadable image {key}")
    return image


def _key_size(key):
    if not key:
        return 0
    total = 0
    for path in [variant_storage.path(key)] + [
        variant_storage.thumb_path(key, s) for s in settings.THUMBNAIL_SIZES
    ]:
        try:
            total += path.stat().st_size
        except OSError:
            pass
    return total


def _drop(keys):
    """Files no version uses any more go (worker: directly is fine, but the cleanup queue
    keeps the order of the rest)."""
    from catalog.signals import key_in_use

    for key in {k for k in keys if k}:
        if not key_in_use(key) and not _kept_for_undo(key):
            FileCleanup.objects.create(kind=FileCleanup.Kind.PHOTO, name=key)


def _kept_for_undo(key):
    return EyeFixJob.objects.filter(
        status=Status.APPLIED, batch__isnull=False, report__previous_key=key
    ).exists()


def _delete_preview(key):
    if not key:
        return
    try:
        variant_storage.path(key).unlink(missing_ok=True)
    except (OSError, ValueError):
        logger.warning("event=eye_preview_delete_failed key=%s", key)


def _plan(job, variant):
    """{face_id: choice} of a tool job. «No tocar» keeps what the face has now."""
    previous = {
        e.get("face_id"): e
        for e in (variant.options or {}).get("eye_fix") or []
        if isinstance(e, dict)
    }
    plan = {}
    for entry in job.faces or []:
        face_id = entry["face_id"]
        if entry["mode"] == "skip" and (previous.get(face_id) or {}).get("applied"):
            plan[face_id] = previous[face_id]
        else:
            plan[face_id] = entry
    return plan


def _correct(job, variant):
    """(image or None if nothing changed, report) from the engine's image."""
    source = _read(variant.raw_key or variant.image_key)
    redo_manual = bool(job.batch and (job.batch.options or {}).get("redo_manual"))
    plan = _plan(job, variant) if job.faces else None
    fixed, report = eye_colors.correct(
        source,
        variant.photo,
        plan=plan,
        previous=(variant.options or {}).get("eye_fix"),
        redo_manual=redo_manual,
    )
    return (None if fixed is source else fixed), report


def _set_image(variant_pk, data, report=None, *, remove=False, restore=None, batch=False):
    """Write the version's new state. Returns the job's report (keys before and after)."""
    new_key = None
    if data is not None:
        new_key, _size = variant_storage.store(data, PhotoVariant.Kind.COLORIZED)
    with transaction.atomic():
        variant = PhotoVariant.objects.select_for_update().get(pk=variant_pk)
        before = variant.image_key
        raw = variant.raw_key or variant.image_key
        options = dict(variant.options or {})
        previous_fix = options.get("eye_fix")
        had_version = "eye_fix_version" in options
        if restore is not None:  # «Deshacer»: the image and report before the batch
            image_key = restore.get("previous_key") or raw
            if restore.get("previous_eye_fix") is None:
                options.pop("eye_fix", None)
                options.pop("eye_fix_version", None)
            else:
                options["eye_fix"] = restore["previous_eye_fix"]
                options["eye_fix_version"] = eye_colors.VERSION
            options.pop("eye_fix_removed", None)
        elif remove:
            image_key = raw
            options.update(eye_fix=[], eye_fix_version=eye_colors.VERSION, eye_fix_removed=True)
        else:
            image_key = new_key or raw
            options.update(eye_fix=report or [], eye_fix_version=eye_colors.VERSION)
            options.pop("eye_fix_removed", None)
            options.pop("eye_fix_error", None)
        raw_key = raw if image_key != raw else ""
        variant.image_key = image_key
        variant.raw_key = raw_key
        variant.options = options
        variant.size = _key_size(image_key) + _key_size(raw_key)
        variant.save(update_fields=["image_key", "raw_key", "options", "size"])
        display.refresh(variant.photo)
    result = {
        "faces": report or [],
        "before_key": before,
        "after_key": image_key,
        "raw_key": raw,
        "previous_key": before if before != raw else "",
        "previous_eye_fix": previous_fix if had_version else None,
    }
    if before != image_key and before != raw and not batch:
        _drop([before])
    return result


def _save_references(job):
    for item in job.save_reference or []:
        person = Person.objects.filter(pk=item.get("person_id")).first()
        if person is not None and item.get("lab"):
            eye_colors.set_manual(person, item["lab"], job.created_by)


def _claim(job_id, statuses):
    return EyeFixJob.objects.filter(pk=job_id, status__in=statuses).update(
        status=Status.RUNNING, started_at=timezone.now()
    )


def run(job):
    """Do one job. Never raises: a failure is written in the job."""
    variant = PhotoVariant.objects.select_related("photo").filter(pk=job.variant_id).first()
    try:
        if variant is None:
            raise EyeFixError("the version no longer exists")
        if job.action == Action.REMOVE:
            report = _set_image(variant.pk, None, remove=True)
        elif job.action == Action.UNDO:
            report = _undo(job, variant)
        elif job.status == Status.RUNNING and job.apply_requested and job.preview_key:
            report = _apply_preview(job, variant)
        else:
            image, faces = _correct(job, variant)
            if not job.apply_directly:
                _store_preview(job, variant, image, faces)
                return job
            data = colorize.encode_jpeg(image) if image is not None else None
            report = _set_image(variant.pk, data, faces, batch=job.batch_id is not None)
    except Exception as exc:
        logger.exception("event=eye_fix_failed job=%s", job.pk)
        EyeFixJob.objects.filter(pk=job.pk).update(
            status=Status.FAILED, error=str(exc)[:500], finished_at=timezone.now()
        )
        job.refresh_from_db()
        return job
    EyeFixJob.objects.filter(pk=job.pk).update(
        status=Status.APPLIED, report=report, finished_at=timezone.now()
    )
    job.refresh_from_db()
    logger.info("event=eye_fix_applied job=%s variant=%s", job.pk, job.variant_id)
    return job


def _store_preview(job, variant, image, faces):
    data = colorize.encode_jpeg(image if image is not None else _read(variant.image_key))
    key = variant_storage.key_for(data, variant_storage.LOCAL_PREFIX)
    target = variant_storage.path(key)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    updated = EyeFixJob.objects.filter(pk=job.pk, status=Status.RUNNING).update(
        status=Status.PREVIEW,
        preview_key=key,
        report={"faces": faces, "changed": image is not None},
        finished_at=timezone.now(),
    )
    if not updated:  # discarded meanwhile
        _delete_preview(key)


def _apply_preview(job, variant):
    data = variant_storage.path(job.preview_key).read_bytes()
    faces = (job.report or {}).get("faces") or []
    changed = (job.report or {}).get("changed", True)
    report = _set_image(variant.pk, data if changed else None, faces)
    _save_references(job)
    _delete_preview(job.preview_key)
    return report


def _undo(job, variant):
    done = EyeFixJob.objects.filter(pk=(job.report or {}).get("undo_of")).first()
    if done is None:
        raise EyeFixError("nothing to undo")
    report = _set_image(variant.pk, None, restore=done.report or {})
    done_report = {**(done.report or {}), "undone": True}
    EyeFixJob.objects.filter(pk=done.pk).update(report=done_report)
    # The corrected image of the batch is no longer used.
    _drop([(done.report or {}).get("after_key")])
    return {**report, "undo_of": done.pk}


def _tool_waiting():
    return EyeFixJob.objects.filter(
        Q(status=Status.QUEUED) | Q(status=Status.PREVIEW, apply_requested=True), batch=None
    ).exists()


def recover_interrupted():
    """At worker start-up: jobs left running go back to the queue (they start again from
    the engine's image, so nothing is applied twice)."""
    running = EyeFixJob.objects.filter(status=Status.RUNNING)
    applying = running.filter(apply_requested=True).exclude(preview_key="")
    count = applying.update(status=Status.PREVIEW)
    return count + running.update(status=Status.QUEUED, started_at=None)


def run_tool_jobs():
    """Worker job, every EYE_FIX_POLL_SECONDS: the tool's jobs, «Quitar ajustes»,
    «Deshacer» of one version and the versions saved in web. Milliseconds per face."""
    done = 0
    for _round in range(TOOL_ROUND):
        job = (
            EyeFixJob.objects.filter(
                Q(status=Status.QUEUED) | Q(status=Status.PREVIEW, apply_requested=True),
                batch=None,
            )
            .order_by("created_at", "pk")
            .first()
        )
        if job is None:
            break
        if not _claim(job.pk, (Status.QUEUED, Status.PREVIEW)):
            continue
        job.refresh_from_db()
        run(job)
        done += 1
    return done


def _start(batch):
    """The batch's versions are decided when it starts."""
    plan = eye_colors.plan_scope(batch.scope, batch.options)
    EyeFixJob.objects.bulk_create(
        [
            EyeFixJob(variant_id=pk, batch=batch, apply_directly=True, created_by=batch.created_by)
            for pk in plan["variants"]
        ]
    )
    EyeFixBatch.objects.filter(pk=batch.pk).update(
        status=BatchStatus.RUNNING, total=len(plan["variants"])
    )
    batch.refresh_from_db()


def run_batch_chunk():
    """Worker job: EYE_FIX_BATCH_CHUNK versions of the batch in progress, unless the tool
    has something waiting."""
    batch = (
        EyeFixBatch.objects.filter(status__in=(BatchStatus.QUEUED, BatchStatus.RUNNING))
        .order_by("created_at", "pk")
        .first()
    )
    if batch is None:
        return 0
    if batch.status == BatchStatus.QUEUED:
        _start(batch)
    if batch.undoing:
        return _undo_chunk(batch)
    done = 0
    for job in batch.jobs.filter(status=Status.QUEUED).order_by("pk")[
        : settings.EYE_FIX_BATCH_CHUNK
    ]:
        if _tool_waiting() or not _still_running(batch):
            break
        if not _claim(job.pk, (Status.QUEUED,)):
            continue
        job.refresh_from_db()
        run(job)
        _count(batch, job)
        done += 1
    if not batch.jobs.filter(status__in=(Status.QUEUED, Status.RUNNING)).exists():
        _finish(batch)
    return done


def _still_running(batch):
    return EyeFixBatch.objects.filter(pk=batch.pk, status=BatchStatus.RUNNING).exists()


def _count(batch, job):
    from django.db.models import F

    faces = (job.report or {}).get("faces") or []
    changed = sum(1 for e in faces if e.get("applied"))
    EyeFixBatch.objects.filter(pk=batch.pk).update(
        done_count=F("done_count") + 1,
        changed_faces=F("changed_faces") + changed,
        skipped_faces=F("skipped_faces") + (len(faces) - changed),
        errors=F("errors") + (1 if job.status == Status.FAILED else 0),
    )


def _undo_chunk(batch):
    done = 0
    jobs = _not_undone(batch)
    for done_job in jobs[: settings.EYE_FIX_BATCH_CHUNK]:
        if _tool_waiting() or not _still_running(batch):
            break
        variant = PhotoVariant.objects.filter(pk=done_job.variant_id).first()
        if variant is not None:
            try:
                _set_image(variant.pk, None, restore=done_job.report or {})
                _drop([(done_job.report or {}).get("after_key")])
            except Exception:
                logger.exception("event=eye_undo_failed job=%s", done_job.pk)
        EyeFixJob.objects.filter(pk=done_job.pk).update(
            report={**(done_job.report or {}), "undone": True}
        )
        done += 1
    if not _not_undone(batch):
        EyeFixBatch.objects.filter(pk=batch.pk).update(
            status=BatchStatus.DONE, finished_at=timezone.now()
        )
    return done


def _not_undone(batch):
    """Applied jobs of a batch not undone yet. In Python: a missing JSON key is NULL, and
    excluding on it would leave those rows out too."""
    jobs = batch.jobs.filter(status=Status.APPLIED).order_by("pk")
    return [job for job in jobs if not (job.report or {}).get("undone")]


def _finish(batch):
    updated = EyeFixBatch.objects.filter(pk=batch.pk, status=BatchStatus.RUNNING).update(
        status=BatchStatus.DONE, finished_at=timezone.now()
    )
    if updated:
        batch.refresh_from_db()
        notify_done(batch)


def notify_done(batch):
    """«Corrección de ojos terminada: 380 fotos, 512 caras ajustadas, 41 saltadas.»"""
    if batch.created_by_id is None:
        return 0
    url = reverse("admin_eye_batch", args=[batch.pk])
    return _push(batch.created_by_id, lambda: done_text(batch), url, f"phototag-eyes-{batch.pk}")


def _push(user_id, body, url, tag):
    from notifications.models import PushSubscription
    from notifications.services import payloads, push

    if not push.is_enabled():
        return 0
    sent = 0
    for subscription in PushSubscription.objects.filter(user_id=user_id, user__is_active=True):
        try:
            with translation.override(subscription.language):
                sent += push.send(subscription, payloads.build("reviews", body(), url, tag))
        except Exception:  # a notification must never break the worker
            logger.exception("event=eye_push_failed subscription=%s", subscription.pk)
    return sent


def done_text(batch):
    return _("Corrección de ojos terminada: %(photos)s, %(changed)s, %(skipped)s. Revísalas.") % {
        "photos": ngettext("%(n)s foto", "%(n)s fotos", batch.done_count) % {"n": batch.done_count},
        "changed": ngettext("%(n)s cara ajustada", "%(n)s caras ajustadas", batch.changed_faces)
        % {"n": batch.changed_faces},
        "skipped": ngettext("%(n)s saltada", "%(n)s saltadas", batch.skipped_faces)
        % {"n": batch.skipped_faces},
    }


def run_measure_requests():
    """Worker job: «Medir de nuevo todas las caras» asked from Administration."""
    run_row = EyeMeasureRun.objects.filter(started_at=None).order_by("created_at").first()
    if run_row is None:
        return 0
    EyeMeasureRun.objects.filter(pk=run_row.pk).update(started_at=timezone.now())
    rows = eye_colors.measure_and_refresh(all_persons=True)
    summary = {
        "persons": len(rows),
        "confident": sum(1 for r in rows.values() if r.confident),
    }
    EyeMeasureRun.objects.filter(pk=run_row.pk).update(finished_at=timezone.now(), summary=summary)
    if run_row.requested_by_id:

        def body():
            persons = ngettext("%(n)s persona", "%(n)s personas", summary["persons"]) % {
                "n": summary["persons"]
            }
            return _("Medición de ojos terminada: %(persons)s, %(confident)s con color fiable.") % {
                "persons": persons,
                "confident": summary["confident"],
            }

        _push(run_row.requested_by_id, body, reverse("admin_eye_color"), "phototag-eye-measure")
    return 1


def nightly(now=None):
    """Worker job at night: new samples and references, and the old previews. It never
    corrects a version: that is done only by hand, with «Ojos» or a batch."""
    now = now or timezone.now()
    purge(now)
    eye_colors.measure_and_refresh()


def purge(now=None):
    """Previews not applied go after 24 h; the images before old batches too."""
    now = now or timezone.now()
    stale = EyeFixJob.objects.filter(
        batch=None, apply_directly=False, created_at__lt=now - PREVIEW_KEEP
    ).filter(Q(status__in=OPEN) | Q(status=Status.DISCARDED) & ~Q(preview_key=""))
    for job in stale:
        _delete_preview(job.preview_key)
    stale.update(status=Status.DISCARDED, preview_key="", finished_at=now)
    # Discarded at once (a new preview, «Cerrar»): their file goes too.
    for job in EyeFixJob.objects.filter(status=Status.DISCARDED).exclude(preview_key=""):
        _delete_preview(job.preview_key)
        EyeFixJob.objects.filter(pk=job.pk).update(preview_key="")
    recent = list(EyeFixBatch.objects.values_list("pk", flat=True)[:KEEP_UNDO_BATCHES])
    old_jobs = EyeFixJob.objects.filter(batch__isnull=False, status=Status.APPLIED).exclude(
        batch_id__in=recent
    )
    for job in old_jobs:
        key = (job.report or {}).get("previous_key")
        if not key or (job.report or {}).get("previous_dropped"):
            continue
        EyeFixJob.objects.filter(pk=job.pk).update(
            report={**(job.report or {}), "previous_dropped": True}
        )
        if key:
            _drop([key])


def images_of(job, which):
    """The key of the image «before» or «after» a job (the review grid)."""
    report = job.report or {}
    if which == "before":
        return report.get("previous_key") or report.get("raw_key") or report.get("before_key")
    return report.get("after_key")


def thumbnail_exists(key):
    try:
        return bool(key) and variant_storage.path(key).exists()
    except ValueError:
        return False
