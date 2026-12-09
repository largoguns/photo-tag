from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from accounts.permissions import superadmin_required
from exporter.models import BackupRequest
from exporter.services import remote_backup, storage

# --- «Archivo y copias» page (remote-backup.md, drive-storage.md), superadmin only -------


def card_context():
    return {"backups": remote_backup.summary(), "archive": storage.summary()}


@superadmin_required
def archive(request):
    """«Archivo y copias», its own page (docs/spec/admin-home-redesign.md)."""
    return render(request, "exporter/archive.html", card_context())


@superadmin_required
def backup_card(request):
    """The card alone: its page polls it while a request is waiting for the worker."""
    return render(request, "exporter/_backup_card.html", card_context())


def _queue(request, kind, done):
    if remote_backup.request(request.user, kind) is None:
        messages.info(request, _("Ya hay una petición igual en cola."))
    else:
        messages.success(request, done)
    return redirect("admin_archive")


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
