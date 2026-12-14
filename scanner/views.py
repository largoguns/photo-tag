from django.conf import settings
from django.contrib import messages
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from accounts.permissions import admin_required
from catalog.models import Upload
from scanner.services import mobile_batches
from scanner.services.uploads import WEB_KINDS, save_uploads


def _my_uploads(user):
    uploads = list(Upload.objects.filter(user=user).select_related("scan", "mobile_batch")[:30])
    for item in uploads:
        batch = getattr(item, "mobile_batch", None)
        item.mobile_batch_or_none = batch
        item.mobile_messages = mobile_batches.messages(batch) if batch else []
        item.first_photo = (
            item.scan.photos.filter(discarded=False).order_by("index").first()
            if item.scan_id
            else None
        )
    return uploads


def upload(request):
    """Any signed-in user can upload scans or single photos for processing."""
    if request.method == "POST":
        kind = request.POST.get("kind", "")  # no default (fix-photo-origin-detection.md, 4)
        results = save_uploads(request.user, request.FILES.getlist("files"), kind)
        if request.headers.get("Accept") == "application/json":
            return JsonResponse(
                {"results": [{"name": r.name, "ok": r.ok, "message": r.message} for r in results]}
            )
        for result in results:
            level = messages.success if result.ok else messages.error
            level(request, f"{result.name}: {result.message}")
        return redirect("upload")
    return render(
        request,
        "scanner/upload.html",
        {
            "kinds": [(value, label) for value, label in Upload.Kind.choices if value in WEB_KINDS],
            "max_mb": settings.UPLOAD_MAX_MB,
            "max_files": settings.UPLOAD_MAX_FILES,
            "my_uploads": _my_uploads(request.user),
            "site_url": request.build_absolute_uri("/"),
        },
    )


@require_http_methods(["GET", "POST"])
def mobile(request):
    """Scanning with the phone (docs/spec/mobile-scan.md): the capture screen, and the
    batches of 3 to 5 shots it sends in the background (JSON)."""
    if request.method == "POST":
        kind = request.POST.get("kind", Upload.Kind.MOBILE_SINGLE)
        received = mobile_batches.receive(request.user, request.FILES.getlist("shots"), kind)
        return JsonResponse(
            {
                "ok": received.ok,
                "duplicate": received.duplicate,
                "message": received.message,
            },
            status=200 if received.ok else 400,
        )
    return render(
        request,
        "scanner/mobile.html",
        {
            "kinds": [
                (Upload.Kind.MOBILE_SINGLE, Upload.Kind.MOBILE_SINGLE.label),
                (Upload.Kind.MOBILE_PAGE, Upload.Kind.MOBILE_PAGE.label),
            ],
            "max_mb": settings.UPLOAD_MAX_MB,
            "texts": _mobile_texts(),
        },
    )


def _mobile_texts():
    """What the capture screen says from JavaScript (in the active language)."""
    from django.utils.translation import gettext as _

    return {
        "frame": _("Encaja la foto en el marco"),
        "frame_page": _("Encaja la página en el marco"),
        "hold": _("Quieto…"),
        "tilt": {
            "tl": _("Inclina el móvil hacia el punto ↖"),
            "tr": _("Inclina el móvil hacia el punto ↗"),
            "br": _("Inclina el móvil hacia el punto ↘"),
            "bl": _("Inclina el móvil hacia el punto ↙"),
        },
        "tilt_button": _("Después, pulsa el botón."),
        "tilt_ring": _(
            "Inclina el móvil, sin mover la foto, hasta llevar el círculo al punto marcado"
        ),
        "done": _("¡Listo! Revisa la toma central"),
        "counter_scanned": _("%(count)s escaneadas"),
        "counter_uploading": _("%(count)s subiendo"),
        "counter_failed": _("%(count)s con error"),
        "cellular": _("Cada foto ocupa unos 15–25 MB; mejor con wifi."),
        "no_camera": _(
            "No se puede usar la cámara aquí (el navegador no lo admite o no hay permiso). "
            "Usa la cámara del móvil."
        ),
        "heic": _(
            "Esta foto está en formato HEIC y no se ha podido convertir. En el iPhone, elige "
            "«Más compatible» en Ajustes → Cámara → Formatos."
        ),
        "picked": _("%(count)s de 3 a 5 fotos"),
        "queued": _("En cola para subir"),
        "rejected": _("Una tanda no se ha podido subir: %(reason)s"),
        "retrying": _("No se ha podido subir una tanda (%(reason)s): se volverá a intentar sola."),
        "offline": _("sin conexión"),
        "summary": _("Has escaneado %(count)s fotos en esta sesión."),
    }


def _scan_panel_context(request):
    from scanner.models import ScanJob

    latest = ScanJob.objects.select_related("upload__scan").first()
    photos = []
    if latest and latest.upload and latest.upload.scan_id:
        photos = list(latest.upload.scan.photos.filter(discarded=False))
    processing = bool(
        latest
        and latest.status == ScanJob.Status.DONE
        and latest.upload
        and latest.upload.status == Upload.Status.PENDING
    )
    return {
        "job": latest,
        "busy": bool(latest and latest.is_active),
        "processing": processing,
        "result_photos": photos,
        "resolutions": settings.SCAN_RESOLUTIONS,
        "default_resolution": settings.SCAN_DEFAULT_RESOLUTION,
    }


@admin_required
def scan(request):
    """Drive the network scanner: "Ready to scan?" → scan → result → ready again."""
    from scanner.models import ScanJob
    from scanner.services import scanning

    configured = scanning.is_configured()
    if request.method == "POST" and configured:
        try:
            resolution = int(request.POST.get("resolution", settings.SCAN_DEFAULT_RESOLUTION))
        except ValueError:
            resolution = 0
        if resolution not in settings.SCAN_RESOLUTIONS:
            return HttpResponseBadRequest("invalid resolution")
        if not ScanJob.objects.filter(
            status__in=[ScanJob.Status.QUEUED, ScanJob.Status.SCANNING]
        ).exists():
            scanning.request_scan(request.user, resolution)
        if not request.htmx_partial:
            return redirect("scan")
    context = _scan_panel_context(request) if configured else {}
    if request.htmx_partial:
        return render(request, "scanner/_scan_panel.html", context)
    context.update(
        {
            "configured": configured,
            "recent_jobs": ScanJob.objects.select_related("requested_by", "upload")[:10],
        }
    )
    return render(request, "scanner/scan.html", context)
