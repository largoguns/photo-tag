"""Administración → Imagen e IA → «Recuperar bordes» (docs/spec/rounded-corners.md, 5):
the photos cropped inwards whose whole print can be recovered, before and after."""

from django.contrib import messages
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from accounts.permissions import admin_required
from catalog.models import CornerRecovery
from scanner.services import corner_debug, corner_jobs


def _entries():
    entries = list(corner_jobs.pending())
    for entry in entries:
        entry.versions, entry.paid = corner_jobs.versions(entry.photo)
        entry.percent = round(100 * entry.gain)
    return entries


@admin_required
def corners_admin(request):
    """The list, «Aplicar» / «Descartar» each, and «Aplicar las seleccionadas» (with a
    confirmation when versions would be lost)."""
    confirm = None
    if request.method == "POST":
        action = request.POST.get("action", "")
        if action in ("apply", "discard"):
            recovery = get_object_or_404(
                CornerRecovery, pk=request.POST.get("recovery") or 0, status="pending"
            )
            if action == "apply":
                corner_jobs.apply(request.user, recovery)
                messages.success(request, _("Recorte guardado. Se aplica en unos segundos."))
            else:
                corner_jobs.discard(request.user, recovery)
            return redirect("admin_corners")
        if action == "apply_selected":
            chosen = [e for e in _entries() if str(e.pk) in request.POST.getlist("selected")]
            lost = sum(e.versions for e in chosen)
            paid = sum(e.paid for e in chosen)
            if lost and not request.POST.get("confirmed"):
                confirm = {"ids": [e.pk for e in chosen], "lost": lost, "paid": paid}
            else:
                for entry in chosen:
                    corner_jobs.apply(request.user, entry)
                if chosen:
                    messages.success(
                        request,
                        ngettext(
                            "%(count)s foto se recorta de nuevo; tardará unos segundos.",
                            "%(count)s fotos se recortan de nuevo; tardará unos segundos.",
                            len(chosen),
                        )
                        % {"count": len(chosen)},
                    )
                return redirect("admin_corners")
    sheets = [{"photo_id": pk} for pk, _path in corner_debug.sheets()[:12]]
    return render(
        request,
        "catalog/admin/corners.html",
        {"entries": _entries(), "confirm": confirm, "sheets": sheets},
    )


@admin_required
def corners_preview(request, pk):
    """The whole print, filled, of a proposal (made by the worker)."""
    recovery = get_object_or_404(CornerRecovery, pk=pk)
    if not recovery.preview_key:
        raise Http404
    path = corner_jobs.preview_path(recovery.preview_key)
    if not path.is_file():
        raise Http404
    response = FileResponse(path.open("rb"), content_type="image/jpeg")
    response["Cache-Control"] = "private, max-age=3600"
    return response


@admin_required
def corners_debug_sheet(request, photo_id):
    """The diagnosis sheet of a photo's corners, written by `corners_debug` in the worker."""
    path = corner_debug.sheet_path(photo_id)
    if not path.is_file():
        raise Http404
    response = FileResponse(path.open("rb"), content_type="image/jpeg")
    response["Cache-Control"] = "private, no-cache"
    return response
