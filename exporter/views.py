from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from accounts.permissions import admin_required, superadmin_required
from exporter.models import BackupRequest, ExportRequest
from exporter.services import remote_backup, storage
from exporter.services.export import photos_to_export, request_export


@admin_required
def export_home(request):
    return render(
        request,
        "exporter/export.html",
        {
            "pending_photos": photos_to_export().count(),
            "requests": ExportRequest.objects.select_related("requested_by")[:20],
        },
    )


@admin_required
@require_POST
def export_start(request):
    if ExportRequest.objects.filter(
        status__in=[ExportRequest.Status.PENDING, ExportRequest.Status.RUNNING]
    ).exists():
        messages.info(request, _("Ya hay una exportación en cola."))
    else:
        request_export(request.user)
        messages.success(request, _("Exportación solicitada. El worker la ejecutará en breve."))
    return redirect("export_home")


# --- «Archivo y copias» card (remote-backup.md, drive-storage.md), superadmin only -------


def card_context():
    return {"backups": remote_backup.summary(), "archive": storage.summary()}


@superadmin_required
def backup_card(request):
    """The card alone: Administration polls it while a request is waiting for the worker."""
    return render(request, "exporter/_backup_card.html", card_context())


def _queue(request, kind, done):
    if remote_backup.request(request.user, kind) is None:
        messages.info(request, _("Ya hay una petición igual en cola."))
    else:
        messages.success(request, done)
    return redirect("admin_home")


@superadmin_required
@require_POST
def backup_now(request):
    return _queue(
        request,
        BackupRequest.Kind.BACKUP,
        _("Copia pedida. El worker la hará en unos segundos."),
    )


@superadmin_required
@require_POST
def backup_check(request):
    return _queue(
        request,
        BackupRequest.Kind.CHECK,
        _("Prueba pedida. El resultado aparecerá en la tarjeta en unos segundos."),
    )


@superadmin_required
@require_POST
def backup_local_copy(request):
    return _queue(
        request,
        BackupRequest.Kind.LOCAL_COPY,
        _("Copia a los discos pedida. El worker la hará en breve."),
    )


@superadmin_required
@require_POST
def backup_restore_test(request):
    return _queue(
        request,
        BackupRequest.Kind.RESTORE_TEST,
        _("Prueba de restauración pedida. Tarda unos minutos."),
    )
