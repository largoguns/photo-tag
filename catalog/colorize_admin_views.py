"""Administration of colour versions: statistics and colorize batches.

docs/spec/colorize.md, 4.3. The rules live in catalog/services/colorize_batches.py.
"""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Count
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.decorators.http import require_POST

from accounts.permissions import admin_required
from catalog.models import ColorizeBatch, ColorizeJob, EventType, Photo, PhotoVariant
from catalog.services import batch_tagging, colorize_batches, variant_storage
from catalog.services.colorize_jobs import ColorizeError
from scanner.services import colorize

RECENT_BATCHES = 10


def summary():
    """For the Administration home card."""
    return {
        "variants": PhotoVariant.objects.count(),
        "bytes": variant_storage.used_bytes(),
        "active_batches": ColorizeBatch.objects.filter(status=ColorizeBatch.Status.ACTIVE).count(),
    }


def _mode_counts():
    """[(label, count, gallery filter or "")] of the visible photos by colour mode."""
    visible = Photo.objects.visible()
    counts = dict(visible.values_list("color_mode").annotate(n=Count("pk")))
    unclassified = visible.filter(color_metrics__isnull=True).count()
    Mode = Photo.ColorMode
    rows = [
        (Mode.COLOR.label, counts.get(Mode.COLOR, 0), Mode.COLOR),
        (Mode.SEPIA.label, counts.get(Mode.SEPIA, 0), Mode.SEPIA),
        (Mode.GRAYSCALE.label, counts.get(Mode.GRAYSCALE, 0), Mode.GRAYSCALE),
        (Mode.TINTED.label, counts.get(Mode.TINTED, 0), Mode.TINTED),
        (Mode.UNKNOWN.label, max(0, counts.get(Mode.UNKNOWN, 0) - unclassified), ""),
        (_("Sin clasificar"), unclassified, ""),
    ]
    return rows


@admin_required
def colorize_admin(request):
    active = list(ColorizeBatch.objects.filter(status=ColorizeBatch.Status.ACTIVE))
    recent = list(
        ColorizeBatch.objects.exclude(status=ColorizeBatch.Status.ACTIVE).order_by(
            "-created_at", "-pk"
        )[:RECENT_BATCHES]
    )
    batches = active + recent
    for batch in batches:
        batch.progress = colorize_batches.progress(batch)
    return render(
        request,
        "catalog/admin/colorize.html",
        {
            "modes": _mode_counts(),
            "variants": PhotoVariant.objects.count(),
            "used_bytes": variant_storage.used_bytes(),
            "queued": ColorizeJob.objects.filter(status=ColorizeJob.Status.QUEUED).count(),
            "running": ColorizeJob.objects.filter(status=ColorizeJob.Status.RUNNING).count(),
            "batches": batches,
            "engines": colorize.available_engines(),
        },
    )


def batch_form_context(photos, label, hidden):
    """What the batch sheet needs: candidates among `photos`, engines and hidden fields."""
    engines = colorize.available_engines()
    chosen = colorize_batches.candidates(photos, engines[0]) if engines else []
    return {
        "batch_count": len(chosen),
        "batch_total": len(photos),
        "batch_label": label,
        "batch_hidden": hidden,
        "engines": colorize.engine_choices(engines),
    }


@admin_required
def colorize_batch_sheet(request):
    """Sheet of the gallery selection: how many of the selected photos would be colorized."""
    try:
        ids = batch_tagging.parse_ids(request.GET.get("ids"))
    except ValidationError as exc:
        return HttpResponseBadRequest(" ".join(exc.messages))
    photos = batch_tagging.photos_for(ids)
    if not photos:
        raise Http404
    label = ngettext("Selección de %(count)s foto", "Selección de %(count)s fotos", len(photos)) % {
        "count": len(photos)
    }
    context = batch_form_context(photos, label, {"ids": ",".join(str(p.pk) for p in photos)})
    return render(request, "catalog/_colorize_batch_sheet.html", context)


def _back(request):
    target = request.POST.get("next", "")
    if target and url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(target)
    return redirect("admin_colorize")


@admin_required
@require_POST
def colorize_batch_create(request):
    """A batch from a gallery selection (`ids`) or from an event (`event_type` + `d`)."""
    if request.POST.get("event_type", "").isdigit():
        event_type = get_object_or_404(EventType, pk=request.POST["event_type"])
        description = request.POST.get("d", "").strip()
        photos = colorize_batches.photos_of_event(event_type, description)
        label = description or str(event_type)
    else:
        try:
            ids = batch_tagging.parse_ids(request.POST.get("ids"))
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return _back(request)
        photos = batch_tagging.photos_for(ids)
        label = ngettext(
            "Selección de %(count)s foto", "Selección de %(count)s fotos", len(photos)
        ) % {"count": len(photos)}
    try:
        batch = colorize_batches.create(
            request.user,
            photos,
            label,
            engine=request.POST.get("engine") or None,
            saturation=request.POST.get("saturation", "1"),
        )
    except ColorizeError as exc:
        messages.error(request, str(exc))
        return _back(request)
    messages.success(
        request,
        ngettext("Lote creado: %(count)s foto.", "Lote creado: %(count)s fotos.", batch.total)
        % {"count": batch.total},
    )
    return redirect("admin_colorize")


@admin_required
@require_POST
def colorize_batch_cancel(request, pk):
    batch = get_object_or_404(ColorizeBatch, pk=pk)
    colorize_batches.cancel(batch, request.user)
    messages.success(request, _("Lote «%(label)s» cancelado.") % {"label": batch.label})
    return redirect("admin_colorize")
