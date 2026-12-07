"""Colour version of a photo: request it, follow it, view, download and delete it.

docs/spec/colorize.md, 4.1. The rules live in catalog/services/colorize_jobs.py.
"""

from io import BytesIO

from django.contrib import messages
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from accounts.services import audit
from catalog import presenters
from catalog.http import photo_image_response
from catalog.models import ColorizeJob, Photo
from catalog.services import colorize_jobs, sharing, thumbnails, variant_storage, vetoes
from catalog.views import IMAGE_SIZES
from scanner.services import colorize


def _box(request, photo, error=""):
    context = presenters.colorize_context(
        photo,
        request.user,
        request.GET.get("v") == "color",
        in_view=request.GET.get("in") == "view",
        engine=request.GET.get("engine"),
    )
    return render(
        request,
        "catalog/_colorize_box.html",
        {"photo": photo, "colorize": context, "colorize_error": error},
    )


def _back(request, photo):
    """Without HTMX (no JavaScript), every action goes back to the photo page."""
    return redirect("photo_detail", pk=photo.pk)


def colorize_box(request, pk):
    """The colorize box, polled while a job is queued or running.

    When the job being followed has finished, the page moves to the colour version.
    """
    photo = get_object_or_404(Photo, pk=pk)
    if request.method == "POST":
        return colorize_request(request, photo)
    followed = request.GET.get("job", "")
    if followed.isdigit():
        job = ColorizeJob.objects.filter(pk=followed, photo=photo).first()
        if job is not None and job.status == ColorizeJob.Status.DONE and job.variant_id:
            response = HttpResponse(status=204)
            url = reverse("photo_detail", args=[photo.pk])
            response["HX-Redirect"] = f"{url}?v=color&engine={job.engine}"
            return response
    return _box(request, photo)


def hints_from_post(post):
    """The taps of the «Guiado» sheet: JSON [{x, y, color: "#rrggbb"}] → Lab hints."""
    import json

    try:
        taps = json.loads(post.get("hints") or "[]")
        return [colorize.hint_from_hex(t["x"], t["y"], t["color"]) for t in taps]
    except (ValueError, TypeError, KeyError) as exc:
        raise colorize_jobs.ColorizeError(_("Las pistas de color no son válidas.")) from exc


def retouch_from_post(post):
    """Both retouch boxes come with the form; a form without them keeps the defaults."""
    if "retouch_sent" not in post:
        return colorize_jobs.retouch_options()
    return colorize_jobs.retouch_options(clean="clean" in post, skin="skin" in post)


def paid_data(post):
    """The fields of the «IA de Google» part of a sheet (docs/spec/ai-editing-gemini.md)."""
    return {
        "quality": post.get("quality", "normal"),
        "also_colorize": bool(post.get("also_colorize")),
        "hint": post.get("hint", ""),
        "full_detail": bool(post.get("full_detail")),
        "from_restored": bool(post.get("from_restored")),
    }


def paid_schedule(post):
    return ColorizeJob.Schedule.NOW if post.get("schedule") == "now" else ColorizeJob.Schedule.NIGHT


def colorize_request(request, photo):
    if request.POST.get("engine") == colorize_jobs.GEMINI_ENGINE:
        return _colorize_paid(request, photo)
    try:
        colorize_jobs.enqueue(
            request.user,
            photo,
            engine=request.POST.get("engine") or None,
            saturation=request.POST.get("saturation", "1"),
            from_restored=bool(request.POST.get("from_restored")),
            retouch=retouch_from_post(request.POST),
            hints=hints_from_post(request.POST),
        )
    except colorize_jobs.ColorizeError as exc:
        if not request.htmx_partial:
            messages.error(request, str(exc))
            return _back(request, photo)
        return _box(request, photo, error=str(exc))
    if not request.htmx_partial:
        messages.success(request, _("Versión en color pedida. Estará lista en unos segundos."))
        return _back(request, photo)
    return _box(request, photo)


def _colorize_paid(request, photo):
    """«Colorear esta noche» or «Colorear ahora» with Google's AI (administrators)."""
    from catalog.services import ai_edit_jobs

    schedule = paid_schedule(request.POST)
    try:
        ai_edit_jobs.mark(
            request.user, photo, "colorize", paid_data(request.POST), schedule=schedule
        )
    except colorize_jobs.ColorizeError as exc:
        if not request.htmx_partial:
            messages.error(request, str(exc))
            return _back(request, photo)
        return _box(request, photo, error=str(exc))
    if not request.htmx_partial:
        if schedule == ColorizeJob.Schedule.NOW:
            messages.success(request, _("Pedida a la IA de Google: empieza en cuanto se pueda."))
        else:
            messages.success(request, _("Marcada para colorear con IA de Google esta noche."))
        return _back(request, photo)
    return _box(request, photo)


@require_POST
def ai_edit_now(request, pk):
    """«Hacer ahora» on a photo waiting for tonight's batch of Google's AI."""
    from catalog import restore_views
    from catalog.services import ai_edit_jobs

    job = get_object_or_404(
        ColorizeJob.objects.select_related("photo"), pk=pk, engine=colorize_jobs.GEMINI_ENGINE
    )
    error = ""
    try:
        ai_edit_jobs.do_now(request.user, job)  # PermissionDenied → 403
    except colorize_jobs.ColorizeError as exc:
        error = str(exc)
        if not request.htmx_partial:
            messages.error(request, error)
    if not request.htmx_partial:
        return _back(request, job.photo)
    if job.operation == ColorizeJob.Operation.RESTORE:
        return restore_views._box(request, job.photo, error=error)
    return _box(request, job.photo, error=error)


@require_POST
def colorize_cancel(request, pk):
    job = get_object_or_404(ColorizeJob.objects.select_related("photo"), pk=pk)
    colorize_jobs.cancel(job, request.user)  # PermissionDenied → 403
    if not request.htmx_partial:
        return _back(request, job.photo)
    return _box(request, job.photo)


def _variant_or_404(photo, engine=None):
    variant = presenters.color_variant(photo, engine)
    if variant is None:
        raise Http404
    return variant


def color_image(request, pk, size):
    if size not in IMAGE_SIZES:
        raise Http404
    photo = get_object_or_404(Photo, pk=pk)
    variant = _variant_or_404(photo, request.GET.get("engine"))
    return variant_image(request, photo, variant, size)


def variant_image(request, photo, variant, size):
    """A colorized or restored version: same faces, same geometry as the original
    (docs/spec/vetoes.md), same caching as the photo (catalog/http.py)."""
    path, stand_in = thumbnails.pick(
        variant_storage.path(variant.image_key),
        lambda s: variant_storage.thumb_path(variant.image_key, s),
        size,
        variant=variant,
    )
    if not path.exists():
        raise Http404
    return photo_image_response(
        request,
        photo=photo,
        path=path,
        version=presenters.image_version(photo, request.user, variant),
        stem=presenters.variant_stem(variant),
        size=size,
        stand_in=stand_in,
    )


def color_download(request, pk):
    photo = get_object_or_404(Photo, pk=pk)
    variant = _variant_or_404(photo, request.GET.get("engine"))
    path = variant_storage.path(variant.image_key)
    if not path.exists():
        raise Http404
    audit.log(request.user, "photo.download", None, count=1, ids=[photo.pk], color=True)
    boxes = vetoes.faces_to_blur(request.user, photo)
    source = (
        BytesIO(vetoes.blurred_jpeg(path, boxes, photo.width, quality=92))
        if boxes
        else path.open("rb")
    )
    name = sharing.download_name(photo).removesuffix(".jpg") + "-color.jpg"
    response = FileResponse(source, content_type="image/jpeg", as_attachment=True, filename=name)
    response["Cache-Control"] = "private, no-store"
    return response


@require_POST
def color_delete(request, pk):
    photo = get_object_or_404(Photo, pk=pk)
    variant = _variant_or_404(photo, request.POST.get("engine"))
    colorize_jobs.delete_variant(variant, request.user)  # PermissionDenied → 403
    messages.success(request, _("Versión en color borrada."))
    return redirect("photo_detail", pk=photo.pk)
