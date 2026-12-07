"""Restored version of a photo (docs/spec/restore.md): request it with a preview, follow it,
view, download and delete it. The rules live in catalog/services/colorize_jobs.py (the same
jobs as colorizing) and scanner/services/restore.py."""

from io import BytesIO

from django.contrib import messages
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from accounts.services import audit
from catalog import presenters
from catalog.colorize_views import variant_image
from catalog.models import ColorizeJob, Photo
from catalog.services import colorize_jobs, sharing, variant_storage, vetoes
from catalog.views import IMAGE_SIZES

OPTION_KEYS = ("dust", "scratches", "color", "contrast", "grain", "sharpen")


def options_from_post(post):
    """The sheet's options: checkboxes (absent = off) and the dust strength. «Automático»
    sends the defaults."""
    if post.get("preset") == "auto":
        return {}
    options = {key: key in post for key in OPTION_KEYS}
    options["dust_strength"] = post.get("dust_strength", "medium")
    return options


AI_FLAGS = ("damage", "faces")


def ai_options_from_post(post):
    """The options of the AI mode (docs/spec/restore-ai.md); «Automático» sends none (every
    step offered, with the defaults)."""
    if post.get("ai_preset", "auto") == "auto":
        return {}
    options = {key: f"ai_{key}" in post for key in AI_FLAGS}
    options["color"] = options["contrast"] = "ai_color" in post
    options["detail"] = post.get("ai_detail", "medium")
    options["fidelity"] = post.get("ai_fidelity", "0.7")
    return options


def is_ai(post):
    return post.get("mode") == colorize_jobs.AI_ENGINE


def _box(request, photo, error=""):
    context = presenters.restore_context(
        photo,
        request.user,
        request.GET.get("v") == "restored",
        in_view=request.GET.get("in") == "view",
    )
    return render(
        request,
        "catalog/_restore_box.html",
        {"photo": photo, "restore": context, "restore_error": error},
    )


def restore_box(request, pk):
    """The restore box, polled while a job is queued or running; when the job being
    followed has finished, the page moves to the restored version."""
    photo = get_object_or_404(Photo, pk=pk)
    if request.method == "POST":
        return _request(request, photo)
    followed = request.GET.get("job", "")
    if followed.isdigit():
        job = ColorizeJob.objects.filter(pk=followed, photo=photo).first()
        if job is not None and job.status == ColorizeJob.Status.DONE and job.variant_id:
            response = HttpResponse(status=204)
            response["HX-Redirect"] = f"{reverse('photo_detail', args=[photo.pk])}?v=restored"
            return response
    return _box(request, photo)


def _request(request, photo):
    if is_ai(request.POST):
        return _request_ai(request, photo)
    if request.POST.get("mode") == colorize_jobs.GEMINI_ENGINE:
        return _request_paid(request, photo)
    try:
        colorize_jobs.enqueue_restore(request.user, photo, options_from_post(request.POST))
    except colorize_jobs.ColorizeError as exc:
        if not request.htmx_partial:
            messages.error(request, str(exc))
            return redirect("photo_detail", pk=photo.pk)
        return _box(request, photo, error=str(exc))
    if not request.htmx_partial:
        messages.success(request, _("Restauración pedida. Estará lista en unos segundos."))
        return redirect("photo_detail", pk=photo.pk)
    return _box(request, photo)


def _request_ai(request, photo):
    """«Restaurar esta noche» or «Restaurar ahora» (administrators; 403 otherwise)."""
    from catalog.services import restore_ai_jobs

    now = request.POST.get("schedule") == ColorizeJob.Schedule.NOW
    restore_ai_jobs.mark(
        request.user,
        photo,
        ai_options_from_post(request.POST),
        schedule=ColorizeJob.Schedule.NOW if now else ColorizeJob.Schedule.NIGHT,
    )
    if not request.htmx_partial:
        if now:
            messages.success(request, _("Restauración con IA pedida: empieza en cuanto se pueda."))
        else:
            messages.success(request, _("Marcada para restaurar con IA esta noche."))
        return redirect("photo_detail", pk=photo.pk)
    return _box(request, photo)


def _request_paid(request, photo):
    """«Restaurar esta noche» or «Restaurar ahora» with Google's AI (administrators)."""
    from catalog.colorize_views import paid_data, paid_schedule
    from catalog.services import ai_edit_jobs

    schedule = paid_schedule(request.POST)
    try:
        ai_edit_jobs.mark(
            request.user, photo, "restore", paid_data(request.POST), schedule=schedule
        )
    except colorize_jobs.ColorizeError as exc:
        if not request.htmx_partial:
            messages.error(request, str(exc))
            return redirect("photo_detail", pk=photo.pk)
        return _box(request, photo, error=str(exc))
    if not request.htmx_partial:
        if schedule == ColorizeJob.Schedule.NOW:
            messages.success(request, _("Pedida a la IA de Google: empieza en cuanto se pueda."))
        else:
            messages.success(request, _("Marcada para restaurar con IA de Google esta noche."))
        return redirect("photo_detail", pk=photo.pk)
    return _box(request, photo)


@require_POST
def restore_now(request, pk):
    """«Restaurar ahora» on a photo of the night queue."""
    from catalog.services import restore_ai_jobs

    job = get_object_or_404(
        ColorizeJob.objects.select_related("photo"),
        pk=pk,
        operation=ColorizeJob.Operation.RESTORE,
        engine=colorize_jobs.AI_ENGINE,
    )
    restore_ai_jobs.restore_now(request.user, job)  # PermissionDenied → 403
    if not request.htmx_partial:
        return redirect("photo_detail", pk=job.photo_id)
    return _box(request, job.photo)


def restore_preview(request, pk):
    """The preview of the sheet: POST asks for one with the options of the form; GET (with
    ?job=) polls it until the worker has made it, then shows the comparator."""
    photo = get_object_or_404(Photo, pk=pk)
    if request.method == "POST" and is_ai(request.POST):
        job = colorize_jobs.enqueue_preview(
            request.user, photo, ai_options_from_post(request.POST), colorize_jobs.AI_ENGINE
        )
    elif request.method == "POST":
        job = colorize_jobs.enqueue_preview(request.user, photo, options_from_post(request.POST))
    else:
        job = get_object_or_404(
            ColorizeJob,
            pk=request.GET.get("job") or 0,
            photo=photo,
            requested_by=request.user,
            operation=ColorizeJob.Operation.RESTORE_PREVIEW,
        )
    ready = job.status == ColorizeJob.Status.DONE and job.options.get("after")
    context = {"photo": photo, "job": job, "ready": ready}
    if ready:
        # The AI preview is a crop of the photo (docs/spec/restore-ai.md).
        width = job.options.get("width", photo.width)
        height = job.options.get("height", photo.height)
        context.update(
            {
                "width": width,
                "height": height,
                "before_src": reverse("restore_preview_image", args=[job.pk, "before"]),
                "after_src": reverse("restore_preview_image", args=[job.pk, "after"]),
                "before_label": _("Original"),
                "after_label": _("Restaurada"),
                "comparator_id": "restore",
            }
        )
    return render(request, "catalog/_restore_preview.html", context)


def restore_preview_image(request, pk, side):
    job = get_object_or_404(
        ColorizeJob,
        pk=pk,
        requested_by=request.user,
        operation=ColorizeJob.Operation.RESTORE_PREVIEW,
    )
    key = job.options.get(side) if side in ("before", "after") else None
    if not key:
        raise Http404
    path = variant_storage.path(key)
    if not path.exists():
        raise Http404
    boxes = vetoes.faces_to_blur(request.user, job.photo)
    width = job.photo.width
    if "left" in job.options:  # the AI preview is a crop: its own coordinates
        left, top = job.options["left"], job.options["top"]
        boxes = [(x - left, y - top, w, h) for x, y, w, h in boxes]
        width = job.options["width"]
    if boxes:
        response = HttpResponse(vetoes.blurred_jpeg(path, boxes, width), content_type="image/jpeg")
    else:
        response = FileResponse(path.open("rb"), content_type="image/jpeg")
    response["Cache-Control"] = "private, no-store"
    return response


def _variant_or_404(photo):
    variant = colorize_jobs.restored_variant(photo)
    if variant is None:
        raise Http404
    return variant


def restored_image(request, pk, size):
    if size not in IMAGE_SIZES:
        raise Http404
    photo = get_object_or_404(Photo, pk=pk)
    return variant_image(request, photo, _variant_or_404(photo), size)


def restored_download(request, pk):
    photo = get_object_or_404(Photo, pk=pk)
    variant = _variant_or_404(photo)
    path = variant_storage.path(variant.image_key)
    if not path.exists():
        raise Http404
    audit.log(request.user, "photo.download", None, count=1, ids=[photo.pk], restored=True)
    boxes = vetoes.faces_to_blur(request.user, photo)
    source = (
        BytesIO(vetoes.blurred_jpeg(path, boxes, photo.width, quality=92))
        if boxes
        else path.open("rb")
    )
    name = sharing.download_name(photo).removesuffix(".jpg") + "-restaurada.jpg"
    response = FileResponse(source, content_type="image/jpeg", as_attachment=True, filename=name)
    response["Cache-Control"] = "private, no-store"
    return response


@require_POST
def restored_delete(request, pk):
    photo = get_object_or_404(Photo, pk=pk)
    variant = _variant_or_404(photo)
    colorize_jobs.delete_variant(variant, request.user)  # PermissionDenied → 403
    messages.success(request, _("Versión restaurada borrada."))
    return redirect("photo_detail", pk=photo.pk)


@require_POST
def restore_cancel(request, pk):
    job = get_object_or_404(
        ColorizeJob.objects.select_related("photo"),
        pk=pk,
        operation=ColorizeJob.Operation.RESTORE,
    )
    colorize_jobs.cancel(job, request.user)  # PermissionDenied → 403
    if not request.htmx_partial:
        return redirect("photo_detail", pk=job.photo_id)
    return _box(request, job.photo)
