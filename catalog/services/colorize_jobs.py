"""Colorize jobs: queue, worker run and colorized variants (docs/spec/colorize.md, 3.3–3.4).

One colorize job runs at a time: the worker polls run_next() from its own scheduler job
(max_instances=1, so it may run beside a video job), and claim_next() refuses to start
one while another is running. Each user may have a few jobs waiting or running.
"""

import logging
import time
from datetime import timedelta

import cv2
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from accounts.services import audit
from catalog.models import ColorizeJob, FileCleanup, Photo, PhotoVariant
from catalog.services import variant_storage
from scanner.services import colorize, images

logger = logging.getLogger("catalog")

Status = ColorizeJob.Status
MAX_ACTIVE_PER_USER = 5
MONOCHROME = (Photo.ColorMode.SEPIA, Photo.ColorMode.GRAYSCALE, Photo.ColorMode.TINTED)


class ColorizeError(Exception):
    pass


class JobCancelled(Exception):
    pass


class JobTimedOut(Exception):
    pass


def is_monochrome(photo):
    return photo.color_mode in MONOCHROME


def validated(engine, saturation, user=None):
    """(engine name, saturation) after checking them; ColorizeError otherwise. With `user`,
    the engine must also be offered to them (docs/spec/colorize-engines.md)."""
    from catalog.services import colorize_engines

    try:
        engine = colorize.get_engine(engine).name
    except colorize.EngineUnavailable as exc:
        raise ColorizeError(_("Ese motor de coloreado no está disponible.")) from exc
    if user is not None and not colorize_engines.can_use(user, engine):
        raise ColorizeError(_("Ese estilo todavía no está disponible."))
    try:
        saturation = round(float(saturation), 2)
    except (TypeError, ValueError):
        saturation = -1
    if not colorize.SATURATION_MIN <= saturation <= colorize.SATURATION_MAX:
        raise ColorizeError(_("La intensidad del color debe estar entre 0,5 y 1,5."))
    return engine, saturation


def retouch_options(clean=True, skin=True):
    """The retouches of docs/spec/colorize-engines.md, on by default."""
    return {"clean": bool(clean), "skin": bool(skin)}


def validated_hints(hints):
    """Colour hints of the «Guiado» style: at most MAX_HINTS, positions 0–1, finite a/b."""
    clean = []
    for hint in hints or []:
        try:
            values = [float(hint[key]) for key in ("x", "y", "a", "b")]
        except (KeyError, TypeError, ValueError):
            raise ColorizeError(_("Las pistas de color no son válidas.")) from None
        if not all(colorize.math_ok(v) for v in values) or not (
            0 <= values[0] <= 1 and 0 <= values[1] <= 1
        ):
            raise ColorizeError(_("Las pistas de color no son válidas."))
        x, y, a, b = values
        clean.append(
            {
                "x": round(x, 4),
                "y": round(y, 4),
                "a": round(max(-128.0, min(127.0, a)), 2),
                "b": round(max(-128.0, min(127.0, b)), 2),
                "color": str(hint.get("color", ""))[:7],
            }
        )
    if len(clean) > colorize.MAX_HINTS:
        raise ColorizeError(
            _("Como mucho %(count)s pistas de color.") % {"count": colorize.MAX_HINTS}
        )
    return clean


def enqueue(
    user,
    photo,
    engine=None,
    saturation=1.0,
    *,
    batch=None,
    audit_it=True,
    from_restored=False,
    retouch=None,
    hints=None,
):
    """Queue the colorization of a monochrome photo. An active job for the same photo and
    engine is returned instead of a new one. Batches queue their photos with `batch` and
    without one audit entry each (the batch has its own)."""
    if not is_monochrome(photo):
        raise ColorizeError(_("Solo se pueden colorear fotos en blanco y negro o monocromas."))
    engine, saturation = validated(engine, saturation, user)
    hints = validated_hints(hints) if colorize.ENGINES[engine].hints else []
    with transaction.atomic():
        # Lock the user's row: two quick submissions cannot both pass the checks.
        get_user_model().objects.select_for_update().filter(pk=user.pk).first()
        colorizing = ColorizeJob.objects.filter(
            operation=ColorizeJob.Operation.COLORIZE, status__in=ColorizeJob.ACTIVE_STATUSES
        )
        existing = colorizing.filter(photo=photo, engine=engine).first()
        if existing is not None:
            return existing
        active = colorizing.filter(requested_by=user).count()
        if active >= MAX_ACTIVE_PER_USER:
            raise ColorizeError(
                _("Ya tienes %(count)s fotos coloreándose. Espera a que terminen.")
                % {"count": MAX_ACTIVE_PER_USER}
            )
        options = {"saturation": saturation, **(retouch or retouch_options())}
        if hints:
            options["hints"] = hints
        if from_restored and restored_variant(photo) is not None:
            options["source"] = "restored"  # «Usar la versión restaurada» (restore.md)
        job = ColorizeJob.objects.create(
            photo=photo,
            engine=engine,
            options=options,
            requested_by=user,
            batch=batch,
        )
    if audit_it:
        audit.log(user, "colorize.request", photo, engine=engine, saturation=saturation)
    logger.info("event=colorize_queued job=%s photo=%s engine=%s", job.pk, photo.pk, engine)
    return job


COLORIZING = (ColorizeJob.Operation.COLORIZE,)
# Restoring has its own turn (docs/spec/restore.md): previews first, they are short.
RESTORING = (ColorizeJob.Operation.RESTORE_PREVIEW, ColorizeJob.Operation.RESTORE)


def claim_next(operations=COLORIZING):
    """Mark the oldest queued job of `operations` as running and return it (None if one of
    them is running or there is none). Previews go before full restorations. AI
    restorations have their own turn (catalog/services/restore_ai_jobs.py)."""
    from django.db.models import Case, IntegerField, Value, When

    jobs = ColorizeJob.objects.filter(operation__in=operations).exclude(engine__in=OWN_TURNS)
    if jobs.filter(status=Status.RUNNING).exists():
        return None
    # A heavy engine never runs beside a video nor another heavy job (an AI restoration):
    # it waits (docs/spec/colorize-engines.md, restore-ai.md).
    from videos.models import VideoJob

    if VideoJob.objects.filter(status=VideoJob.Status.RUNNING).exists() or heavy_running():
        jobs = jobs.exclude(engine__in=heavy_engines())
    queued = jobs.filter(status=Status.QUEUED).annotate(
        first=Case(
            When(operation=ColorizeJob.Operation.RESTORE_PREVIEW, then=Value(0)),
            default=Value(1),
            output_field=IntegerField(),
        )
    )
    for job in queued.order_by("first", "created_at", "id")[:5]:
        claimed = ColorizeJob.objects.filter(pk=job.pk, status=Status.QUEUED).update(
            status=Status.RUNNING, started_at=timezone.now(), error=""
        )
        if claimed:
            job.refresh_from_db()
            return job
    return None


def run_next():
    """Worker job: colorize the next queued photo, if any. Returns the job or None.

    Batches first queue what fits of their photos (catalog/services/colorize_batches.py).
    """
    from catalog.services import colorize_batches

    colorize_batches.feed()
    job = claim_next(COLORIZING)
    if job is not None:
        run(job)
    return job


def run_next_restore():
    """Worker job: the next restore preview or restoration (docs/spec/restore.md)."""
    from catalog.services import colorize_batches

    colorize_batches.feed()
    purge_previews()
    job = claim_next(RESTORING)
    if job is not None:
        run(job)
    return job


def heavy_engines():
    """Heavy colorize engines and the AI restoration (docs/spec/restore-ai.md)."""
    return [name for name, engine in colorize.ENGINES.items() if engine.heavy] + [AI_ENGINE]


def heavy_running():
    """Is a heavy job (colorize or AI restoration) running? Videos wait for it
    (videos/services/queue.py)."""
    return ColorizeJob.objects.filter(status=Status.RUNNING, engine__in=heavy_engines()).exists()


class _Watch:
    """Deadline and cancellation, checked between the steps of a job."""

    def __init__(self, job):
        from catalog.services import colorize_engines

        self.job = job
        self.deadline = time.monotonic() + colorize_engines.job_timeout(job.engine)

    def check(self):
        if time.monotonic() >= self.deadline:
            raise JobTimedOut
        if ColorizeJob.objects.filter(pk=self.job.pk, cancel_requested=True).exists():
            raise JobCancelled


def _finish(job, status, error="", variant=None):
    ColorizeJob.objects.filter(pk=job.pk).update(
        status=status, error=error, variant=variant, finished_at=timezone.now()
    )
    job.refresh_from_db()


def _source_image(job):
    """The image a job works on: the original, or its restored version when asked to
    colorize from it (docs/spec/restore.md, «Restaurar y colorear»)."""
    if job.options.get("source") == "restored":
        restored = PhotoVariant.objects.filter(
            photo_id=job.photo_id, kind=PhotoVariant.Kind.RESTORED
        ).first()
        if restored is not None:
            image = cv2.imread(str(variant_storage.path(restored.image_key)), cv2.IMREAD_COLOR)
            if image is not None:
                job.options = {
                    **job.options,
                    "restored_at": restored.created_at.isoformat(),
                    "restored_variant": restored.pk,
                }
                return image
        job.options = {key: v for key, v in job.options.items() if key != "source"}
    return cv2.imread(str(images.photo_path(job.photo.file_name)), cv2.IMREAD_COLOR)


def _colorize(job, image, engine):
    """The colour version with the job's options: retouches, faces and hints, with OpenCV
    limited to COLORIZE_THREADS threads (a thread left for the rest of the NAS)."""
    options = job.options
    faces = []
    if image.shape[1] and job.photo.width:
        scale = image.shape[1] / job.photo.width  # the restored version has the same size
        faces = [
            colorize.Box(int(b.x * scale), int(b.y * scale), int(b.w * scale), int(b.h * scale))
            for b in _faces_of(job.photo)
        ]
    threads = cv2.getNumThreads()
    cv2.setNumThreads(max(1, settings.COLORIZE_THREADS))
    try:
        return colorize.colorize(
            image,
            engine,
            float(options.get("saturation", 1.0)),
            faces=faces,
            hints=options.get("hints") or (),
            clean=options.get("clean", False),
            skin=options.get("skin", False),
        )
    finally:
        cv2.setNumThreads(threads)


def _faces_of(photo):
    from catalog.models import Face
    from scanner.services import restore

    return [
        restore.Box(face.x, face.y, face.w, face.h)
        for face in Face.objects.filter(photo=photo, status=Face.Status.ACTIVE)
    ]


def _restore(job, image, watch):
    """A restored version (or the preview of one): classic processing or with AI."""
    from scanner.services import restore

    color_photo = not is_monochrome(job.photo)
    faces = _faces_of(job.photo)
    if job.engine == AI_ENGINE:
        return _restore_ai(job, image, faces, color_photo, watch)
    if job.operation == ColorizeJob.Operation.RESTORE_PREVIEW:
        before, after = restore.preview(image, job.options, faces, color_photo)
        watch.check()
        before_key, _size = variant_storage.store(colorize.encode_jpeg(before), "previews")
        after_key, _size = variant_storage.store(colorize.encode_jpeg(after), "previews")
        ColorizeJob.objects.filter(pk=job.pk).update(
            options={**job.options, "before": before_key, "after": after_key}
        )
        return None
    data = colorize.encode_jpeg(restore.restore(image, job.options, faces, color_photo))
    watch.check()
    return _save_variant(job, data, PhotoVariant.Kind.RESTORED)


def _restore_ai(job, image, faces, color_photo, watch):
    """docs/spec/restore-ai.md: the whole photo, or for the preview a 512 px crop around the
    largest face (or the most damaged area) with every step. Faces are always those of the
    catalogue, on the original: nothing is ever detected or computed from a variant."""
    from scanner.services import restore, restore_ai

    if job.operation == ColorizeJob.Operation.RESTORE_PREVIEW:
        x0, y0, x1, y1 = restore_ai.preview_area(image, faces)
        crop = image[y0:y1, x0:x1].copy()
        inside = [
            restore.Box(f.x - x0, f.y - y0, f.w, f.h)
            for f in faces
            if f.x >= x0 and f.y >= y0 and f.x + f.w <= x1 and f.y + f.h <= y1
        ]
        after, info = restore_ai.restore_ai(
            crop, job.options, inside, color_photo, check=watch.check
        )
        watch.check()
        before_key, _size = variant_storage.store(colorize.encode_jpeg(crop), "previews")
        after_key, _size = variant_storage.store(colorize.encode_jpeg(after), "previews")
        ColorizeJob.objects.filter(pk=job.pk).update(
            options={
                **job.options,
                "before": before_key,
                "after": after_key,
                "left": x0,
                "top": y0,
                "width": x1 - x0,
                "height": y1 - y0,
                "info": info,
            }
        )
        return None
    result, info = restore_ai.restore_ai(image, job.options, faces, color_photo, check=watch.check)
    watch.check()
    job.options = {**job.options, **info, "mode": AI_ENGINE}
    return _save_variant(job, colorize.encode_jpeg(result), PhotoVariant.Kind.RESTORED)


def run(job):
    """Run a job (colorize, restore or a restore preview) and store its result."""
    started = time.monotonic()
    watch = _Watch(job)
    try:
        if job.operation == ColorizeJob.Operation.COLORIZE:
            image = _source_image(job)
        else:
            image = cv2.imread(str(images.photo_path(job.photo.file_name)), cv2.IMREAD_COLOR)
        if image is None:
            raise ColorizeError(_("No se pudo leer la foto."))
        watch.check()
        if job.operation != ColorizeJob.Operation.COLORIZE:
            variant = _restore(job, image, watch)
            watch.check()
            _finish(job, Status.DONE, variant=variant)
            logger.info("event=%s_done job=%s photo=%s", job.operation, job.pk, job.photo_id)
            return job
        try:
            engine = colorize.get_engine(job.engine)
        except colorize.EngineUnavailable as exc:
            raise ColorizeError(_("Ese motor de coloreado no está disponible.")) from exc
        data = colorize.encode_jpeg(_colorize(job, image, engine))
        watch.check()
        variant = _save_variant(job, data)
    except JobCancelled:
        _finish(job, Status.CANCELLED)
        logger.info("event=colorize_cancelled job=%s", job.pk)
        return job
    except JobTimedOut:
        _finish(job, Status.FAILED, _("Tardó demasiado y se detuvo."))
        logger.warning("event=colorize_timed_out job=%s", job.pk)
        return job
    except ColorizeError as exc:
        _finish(job, Status.FAILED, str(exc))
        logger.warning("event=colorize_failed job=%s error=%s", job.pk, exc)
        return job
    except Exception as exc:
        _finish(job, Status.FAILED, _("No se pudo colorear la foto."))
        logger.exception("event=colorize_failed job=%s error=%s", job.pk, exc)
        return job
    _finish(job, Status.DONE, variant=variant)
    logger.info(
        "event=colorize_done job=%s photo=%s seconds=%.1f",
        job.pk,
        job.photo_id,
        time.monotonic() - started,
    )
    return job


def _save_variant(job, data, kind=PhotoVariant.Kind.COLORIZED, stored=None):
    """Store the image and create the variant, or replace the one of the same engine.
    `stored`: (key, size) of an image already stored (a trial kept as a version, written
    by the worker: web cannot write to the photos volume)."""
    from catalog.services import eye_colors
    from catalog.signals import key_in_use

    options, raw_key, raw_size = dict(job.options or {}), "", 0
    if kind == PhotoVariant.Kind.COLORIZED and stored is None:
        # The real eye colour of each person (docs/spec/eye-color.md, 3): the engine's
        # image is kept as raw_key when something changed.
        data, raw_data, eye_options = eye_colors.fix_on_save(job.photo, data)
        options.update(eye_options)
        if raw_data is not None:
            raw_key, raw_size = variant_storage.store(raw_data, kind)
    key, size = stored or variant_storage.store(data, kind)
    with transaction.atomic():
        previous = (
            PhotoVariant.objects.select_for_update()
            .filter(photo_id=job.photo_id, kind=kind, engine=job.engine)
            .first()
        )
        old_keys = {previous.image_key, previous.raw_key} - {""} if previous else set()
        variant, _created = PhotoVariant.objects.update_or_create(
            photo_id=job.photo_id,
            kind=kind,
            engine=job.engine,
            defaults={
                "options": options,
                "created_by_id": job.requested_by_id,
                "created_at": timezone.now(),
                "image_key": key,
                "raw_key": raw_key,
                "size": size + raw_size,
            },
        )
        for old_key in old_keys - {key, raw_key}:
            if not key_in_use(old_key):
                FileCleanup.objects.create(kind=FileCleanup.Kind.PHOTO, name=old_key)
        if kind == PhotoVariant.Kind.RESTORED:
            # One restored version per photo: the one of the other mode goes (its files
            # through catalog/signals.py), docs/spec/restore-ai.md «Datos».
            for other in PhotoVariant.objects.filter(photo_id=job.photo_id, kind=kind).exclude(
                pk=variant.pk
            ):
                other.delete()
    if kind == PhotoVariant.Kind.COLORIZED and stored is not None:
        # Made in web (a version uploaded from outside, a trial kept): web cannot write
        # images, so the worker corrects its eyes in a moment.
        from catalog.services import eye_fix_jobs

        eye_fix_jobs.enqueue_after_save(variant)
    return variant


def can_cancel(user, job):
    if not user or not user.is_authenticated:
        return False
    return user.is_catalog_admin or job.requested_by_id == user.pk


def cancel(job, user):
    """The requester or an administrator cancels a job: a queued one at once, a running
    one is asked to stop (the worker drops its result)."""
    if not can_cancel(user, job):
        raise PermissionDenied
    if job.is_active:
        restoring = job.operation == ColorizeJob.Operation.RESTORE
        action = "restore.cancel" if restoring else "colorize.cancel"
        audit.log(user, action, job.photo, engine=job.engine)
    now = timezone.now()
    if ColorizeJob.objects.filter(pk=job.pk, status=Status.QUEUED).update(
        status=Status.CANCELLED, finished_at=now
    ):
        logger.info("event=colorize_cancelled job=%s while=queued", job.pk)
    elif ColorizeJob.objects.filter(pk=job.pk, status=Status.RUNNING).update(cancel_requested=True):
        logger.info("event=colorize_cancel_requested job=%s", job.pk)
    job.refresh_from_db()
    return job


def recover_interrupted():
    """At worker start-up: jobs left running by a restart can never finish. The paid AI
    engine's are handled by catalog/services/ai_edit_jobs.py (a batch keeps going)."""
    count = (
        ColorizeJob.objects.filter(status=Status.RUNNING)
        .exclude(engine=GEMINI_ENGINE)
        .update(
            status=Status.FAILED,
            finished_at=timezone.now(),
            error=_("Interrumpido al reiniciar el servicio."),
        )
    )
    if count:
        logger.warning("event=colorize_jobs_interrupted count=%s", count)
    return count


def can_delete_variant(user, variant):
    """Whoever made it or an administrator."""
    if not user or not user.is_authenticated:
        return False
    return user.is_catalog_admin or variant.created_by_id == user.pk


def delete_variant(variant, user):
    if not can_delete_variant(user, variant):
        raise PermissionDenied
    audit.log(user, "variant.delete", variant.photo, kind=variant.kind, engine=variant.engine)
    variant.delete()  # the worker removes the files (catalog/signals.py)


def discard_variants(photo):
    """The original image changed (turned, cropped, reprocessed): its variants no longer
    match it. They are regenerable, so they go."""
    deleted = 0
    for variant in PhotoVariant.objects.filter(photo_id=photo.pk):
        variant.delete()
        deleted += 1
    if deleted:
        logger.info("event=variants_discarded photo=%s count=%s", photo.pk, deleted)
    return deleted


# ---------------------------------------------------------------------------
# Restoring (docs/spec/restore.md)
# ---------------------------------------------------------------------------

RESTORE_ENGINE = "classic"
AI_ENGINE = "ai"  # docs/spec/restore-ai.md
GEMINI_ENGINE = "gemini"  # docs/spec/ai-editing-gemini.md
# Engines with a turn of their own (catalog/services/restore_ai_jobs.py, ai_edit_jobs.py).
OWN_TURNS = (AI_ENGINE, GEMINI_ENGINE)


def enqueue_restore(user, photo, options=None, *, batch=None, audit_it=True):
    """Queue the restoration of a photo (any photo), with the same rules as colorizing."""
    from scanner.services import restore

    options = restore.options_from(options or {})
    with transaction.atomic():
        get_user_model().objects.select_for_update().filter(pk=user.pk).first()
        existing = ColorizeJob.objects.filter(
            photo=photo,
            operation=ColorizeJob.Operation.RESTORE,
            engine=RESTORE_ENGINE,
            status__in=ColorizeJob.ACTIVE_STATUSES,
        ).first()
        if existing is not None:
            return existing
        active = ColorizeJob.objects.filter(
            requested_by=user,
            operation=ColorizeJob.Operation.RESTORE,
            engine=RESTORE_ENGINE,
            status__in=ColorizeJob.ACTIVE_STATUSES,
        ).count()
        if active >= MAX_ACTIVE_PER_USER:
            raise ColorizeError(
                _("Ya tienes %(count)s fotos restaurándose. Espera a que terminen.")
                % {"count": MAX_ACTIVE_PER_USER}
            )
        job = ColorizeJob.objects.create(
            photo=photo,
            operation=ColorizeJob.Operation.RESTORE,
            engine=RESTORE_ENGINE,
            options=options,
            requested_by=user,
            batch=batch,
        )
    if audit_it:
        audit.log(user, "restore.request", photo, options=options)
    return job


def enqueue_preview(user, photo, options=None, engine=RESTORE_ENGINE):
    """A preview of the restoration (the worker makes it in seconds, or in half a minute
    or more with AI); the user's previous previews of the photo go."""
    from scanner.services import restore, restore_ai

    old = ColorizeJob.objects.filter(
        photo=photo, requested_by=user, operation=ColorizeJob.Operation.RESTORE_PREVIEW
    ).exclude(status=Status.RUNNING)
    keys = preview_keys(old)
    old.delete()
    FileCleanup.objects.bulk_create(
        [FileCleanup(kind=FileCleanup.Kind.PHOTO, name=key) for key in keys]
    )
    if engine == AI_ENGINE:
        from catalog.services import restore_ai_steps

        if not restore_ai_steps.can_use(user):
            raise PermissionDenied
        options = restore_ai.options_from(options or {}, restore_ai_steps.offered())
    else:
        engine, options = RESTORE_ENGINE, restore.options_from(options or {})
    return ColorizeJob.objects.create(
        photo=photo,
        operation=ColorizeJob.Operation.RESTORE_PREVIEW,
        engine=engine,
        options=options,
        requested_by=user,
    )


def restored_variant(photo):
    return PhotoVariant.objects.filter(photo=photo, kind=PhotoVariant.Kind.RESTORED).first()


def from_older_restoration(variant, restored):
    """A colour version made from a restored version that has been made again since."""
    made_from = (variant.options or {}).get("restored_at")
    return bool(made_from and restored and restored.created_at.isoformat() != made_from)


PREVIEW_KEEP = timedelta(hours=6)


def preview_keys(jobs):
    return [
        key
        for options in jobs.values_list("options", flat=True)
        for key in (options.get("before"), options.get("after"))
        if key
    ]


def purge_previews(now=None):
    """Previews are for the sheet only: old ones go, with their files."""
    old = ColorizeJob.objects.filter(
        operation=ColorizeJob.Operation.RESTORE_PREVIEW,
        created_at__lt=(now or timezone.now()) - PREVIEW_KEEP,
    ).exclude(status=Status.RUNNING)
    keys = preview_keys(old)
    FileCleanup.objects.bulk_create(
        [FileCleanup(kind=FileCleanup.Kind.PHOTO, name=key) for key in keys]
    )
    return old.delete()[0]
