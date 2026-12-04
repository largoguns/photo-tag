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
from catalog.models import ColorizeJob, Photo
from catalog.services import colorize_jobs, sharing, variant_storage, vetoes
from catalog.views import IMAGE_CACHE


def _box(request, photo, error=""):
    context = presenters.colorize_context(
        photo,
        request.user,
        request.GET.get("v") == "color",
        in_view=request.GET.get("in") == "view",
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
            response["HX-Redirect"] = f"{reverse('photo_detail', args=[photo.pk])}?v=color"
            return response
    return _box(request, photo)


def colorize_request(request, photo):
    try:
        colorize_jobs.enqueue(
            request.user,
            photo,
            engine=request.POST.get("engine") or None,
            saturation=request.POST.get("saturation", "1"),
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


@require_POST
def colorize_cancel(request, pk):
    job = get_object_or_404(ColorizeJob.objects.select_related("photo"), pk=pk)
    colorize_jobs.cancel(job, request.user)  # PermissionDenied → 403
    if not request.htmx_partial:
        return _back(request, job.photo)
    return _box(request, job.photo)


def _variant_or_404(photo):
    variant = presenters.color_variant(photo)
    if variant is None:
        raise Http404
    return variant


def color_image(request, pk, size):
    photo = get_object_or_404(Photo, pk=pk)
    variant = _variant_or_404(photo)
    if size == "full":
        path = variant_storage.path(variant.image_key)
    elif size in ("400", "1600"):
        path = variant_storage.thumb_path(variant.image_key, int(size))
        if not path.exists():
            path = variant_storage.path(variant.image_key)
    else:
        raise Http404
    if not path.exists():
        raise Http404
    boxes = vetoes.faces_to_blur(request.user, photo)
    if boxes:  # same faces, same geometry as the original (docs/spec/vetoes.md)
        response = HttpResponse(
            vetoes.blurred_jpeg(path, boxes, photo.width), content_type="image/jpeg"
        )
    else:
        response = FileResponse(path.open("rb"), content_type="image/jpeg")
    response["Cache-Control"] = IMAGE_CACHE
    return response


def color_download(request, pk):
    photo = get_object_or_404(Photo, pk=pk)
    variant = _variant_or_404(photo)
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
    variant = _variant_or_404(photo)
    colorize_jobs.delete_variant(variant, request.user)  # PermissionDenied → 403
    messages.success(request, _("Versión en color borrada."))
    return redirect("photo_detail", pk=photo.pk)
