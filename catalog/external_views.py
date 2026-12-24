"""Downloading a photo, «Editar con IA» and versions made outside (docs/spec/
external-versions.md). The rules live in catalog/services/external_versions.py."""

from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from accounts.services import audit
from catalog import busy
from catalog.models import ExternalUpload, Photo
from catalog.services import (
    colorize_jobs,
    display,
    external_prompts,
    external_versions,
    variant_storage,
    vetoes,
)
from scanner.services import images


def download_response(request, photo, path, version):
    """The image as a clean JPEG (no metadata), with a neutral name and the viewer's
    vetoes blurred."""
    if not path.exists():
        raise Http404
    flags = {version: True} if version in ("color", "restored") else {}
    audit.log(
        request.user, "photo.download", None, count=1, ids=[photo.pk], version=version, **flags
    )
    data = external_versions.clean_jpeg(
        path, vetoes.faces_to_blur(request.user, photo), photo.width
    )
    response = HttpResponse(data, content_type="image/jpeg")
    name = external_versions.download_name(photo, version)
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    response["Cache-Control"] = "private, no-store"
    return response


def photo_download(request, pk):
    """The original of one photo («Descargar», everyone)."""
    photo = get_object_or_404(Photo.objects.visible(), pk=pk)
    return download_response(request, photo, images.photo_path(photo.file_name), "original")


def _admin(request):
    if not external_versions.can_use(request.user):
        raise PermissionDenied


def ai_chat_panel(request, pk):
    """«Editar con IA»: the photo and the instructions ready for an AI chat."""
    _admin(request)
    photo = get_object_or_404(Photo.objects.visible(), pk=pk)
    audit.log(request.user, "external.export", photo)
    restored = colorize_jobs.restored_variant(photo)
    return render(
        request,
        "catalog/_ai_chat_panel.html",
        {
            "photo": photo,
            "restored": restored,
            "monochrome": colorize_jobs.is_monochrome(photo),
            "chats": external_versions.CHATS,
            "restore_prompt": external_prompts.RESTORE,
            "colorize_prompt": external_prompts.COLORIZE,
            "max_hint": external_prompts.MAX_HINT,
            "image_url": display.url(photo, "full", display.ORIGINAL, user=request.user),
            "restored_url": display.kind_url(
                photo.pk, "full", display.RESTORED, display.variant_stem(restored)
            )
            if restored
            else "",
        },
    )


def _previews(upload):
    rows = []
    if upload is None or upload.status != ExternalUpload.Status.READY:
        return rows
    for slot, label in (
        (external_versions.RESTORED, _("Restaurada")),
        (external_versions.COLORIZED, _("Coloreada")),
    ):
        result = upload.results.get(slot)
        if not result:
            continue
        rows.append(
            {
                "slot": slot,
                "label": label,
                "quality": result["quality"],
                "quality_label": external_versions.quality_label(result["quality"]),
                "before": reverse("external_upload_image", args=[upload.pk, slot, "before"]),
                "after": reverse("external_upload_image", args=[upload.pk, slot, "after"]),
            }
        )
    return rows


def _upload_context(photo, upload=None, error=""):
    return {
        "photo": photo,
        "upload": upload,
        "previews": _previews(upload),
        "doubts": bool(upload) and external_versions.needs_confirmation(upload),
        "original_label": _("Original"),
        "error": error,
        "can_colorize": external_versions.can_colorize(photo),
        "has_restored": colorize_jobs.restored_variant(photo) is not None,
        "max_mb": _max_mb(),
        "tools": ExternalUpload.Tool.choices,
    }


def _max_mb():
    from django.conf import settings

    return settings.EXTERNAL_VERSION_MAX_UPLOAD_MB


@busy.refuse_while_busy(busy.by_photo)
def upload_form(request, pk):
    """«Subir versiones hechas fuera»: GET the form, POST the images (then it is polled)."""
    _admin(request)
    photo = get_object_or_404(Photo.objects.visible(), pk=pk)
    if request.method != "POST":
        return render(request, "catalog/_external_upload.html", _upload_context(photo))
    files = {slot: request.FILES.get(slot) for slot in external_versions.SLOTS}
    panel = None
    if request.POST.get("panel"):
        panel = {"hint": external_prompts.clean_hint(request.POST.get("hint", ""))}
    try:
        upload = external_versions.receive(
            request.user,
            photo,
            files,
            tool=request.POST.get("tool", "gemini"),
            color_only=bool(request.POST.get("color_only")),
            panel=panel,
        )
    except external_versions.UploadError as exc:
        return render(
            request, "catalog/_external_upload.html", _upload_context(photo, error=str(exc))
        )
    return render(request, "catalog/_external_upload.html", _upload_context(photo, upload))


def _upload(request, upload_pk):
    _admin(request)
    return get_object_or_404(ExternalUpload.objects.select_related("photo"), pk=upload_pk)


def upload_status(request, upload_pk):
    """Polled while the worker fits the images; then the previews."""
    upload = _upload(request, upload_pk)
    return render(request, "catalog/_external_upload.html", _upload_context(upload.photo, upload))


def upload_image(request, upload_pk, slot, side):
    """The two sides of a preview in the comparator: the reference and the result."""
    upload = _upload(request, upload_pk)
    result = upload.results.get(slot) or {}
    photo = upload.photo
    if side == "after" and result.get("key"):
        path = variant_storage.path(result["key"])
    elif side == "before":
        path = images.photo_path(photo.file_name)
    else:
        raise Http404
    if not path.exists():
        raise Http404
    data = external_versions.clean_jpeg(
        path, vetoes.faces_to_blur(request.user, photo), photo.width, quality=85
    )
    response = HttpResponse(data, content_type="image/jpeg")
    response["Cache-Control"] = "private, no-store"
    return response


@require_POST
def upload_save(request, upload_pk):
    upload = _upload(request, upload_pk)
    try:
        saved = external_versions.save(
            request.user, upload, confirmed=bool(request.POST.get("confirmed"))
        )
    except external_versions.NeedsConfirmation:
        return render(
            request,
            "catalog/_external_upload.html",
            {
                **_upload_context(upload.photo, upload),
                "error": _("Confirma que encaja antes de guardar."),
            },
        )
    except external_versions.UploadError as exc:
        return render(
            request,
            "catalog/_external_upload.html",
            _upload_context(upload.photo, upload, error=str(exc)),
        )
    version = "restored" if external_versions.RESTORED in saved else "color"
    url = f"{reverse('photo_detail', args=[upload.photo_id])}?edit=1&v={version}"
    if version == "color":
        url += f"&engine={external_versions.ENGINE}"
    if request.htmx_partial:
        response = HttpResponse(status=204)
        response["HX-Redirect"] = url
        return response
    return redirect(url)


@require_POST
def upload_discard(request, upload_pk):
    upload = _upload(request, upload_pk)
    photo = upload.photo
    external_versions.discard(request.user, upload)
    if request.htmx_partial:
        return render(request, "catalog/_external_upload.html", _upload_context(photo))
    return redirect("photo_detail", pk=photo.pk)


@require_POST
def upload_both(request, upload_pk):
    """«Usarla para las dos»."""
    upload = _upload(request, upload_pk)
    upload = external_versions.use_for_both(request.user, upload)
    return render(request, "catalog/_external_upload.html", _upload_context(upload.photo, upload))
