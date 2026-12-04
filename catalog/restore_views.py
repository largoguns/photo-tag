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
from catalog.models import ColorizeJob, Photo
from catalog.services import colorize_jobs, sharing, variant_storage, vetoes
from catalog.views import IMAGE_CACHE

OPTION_KEYS = ("dust", "scratches", "color", "contrast", "grain", "sharpen")


def options_from_post(post):
    """The sheet's options: checkboxes (absent = off) and the dust strength. «Automático»
    sends the defaults."""
    if post.get("preset") == "auto":
        return {}
    options = {key: key in post for key in OPTION_KEYS}
    options["dust_strength"] = post.get("dust_strength", "medium")
    return options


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


def restore_preview(request, pk):
    """The preview of the sheet: POST asks for one with the options of the form; GET (with
    ?job=) polls it until the worker has made it, then shows the comparator."""
    photo = get_object_or_404(Photo, pk=pk)
    if request.method == "POST":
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
        width, height = photo.width, photo.height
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
    if boxes:
        response = HttpResponse(
            vetoes.blurred_jpeg(path, boxes, job.photo.width), content_type="image/jpeg"
        )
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
