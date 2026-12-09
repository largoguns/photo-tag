"""Alerts of the archive and its copies (docs/spec/drive-storage.md, «Administración»).

Each situation (archive not mounted, Google account almost full…) is told to the
superadmins once, outside the quiet hours, and not again until it is solved and happens
again.
"""

import logging

from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext_lazy as _

from exporter.models import StorageAlert

logger = logging.getLogger("storage")

ARCHIVE_UNMOUNTED = "archive_unmounted"
UPLOADS_PENDING = "uploads_pending"
UPLOAD_ERRORS = "upload_errors"
ACCOUNT_80 = "account_80"
ACCOUNT_95 = "account_95"
SSD_FULL = "ssd_full"
LOCAL_COPY_FAILED = "local_copy_failed"
LOCAL_COPY_STALE = "local_copy_stale"
CRYPTCHECK = "cryptcheck"
RESTORE_TEST = "restore_test"

TEXTS = {
    ARCHIVE_UNMOUNTED: _("El archivo en Drive no está montado: no se guarda nada nuevo"),
    UPLOADS_PENDING: _("Hay ficheros sin subir a Drive desde hace más de una hora"),
    UPLOAD_ERRORS: _("Hay errores al subir ficheros a Drive"),
    ACCOUNT_80: _("La cuenta de Google está al 80 %: pronto hará falta ampliar el plan"),
    ACCOUNT_95: _("La cuenta de Google está casi llena (95 %)"),
    SSD_FULL: _("El SSD del NAS se está llenando"),
    LOCAL_COPY_FAILED: _("La copia nocturna en los discos ha fallado"),
    LOCAL_COPY_STALE: _("La copia en los discos no se hace desde hace más de 48 h"),
    CRYPTCHECK: _("La comprobación semanal de Drive ha encontrado diferencias"),
    RESTORE_TEST: _("La prueba de restauración ha fallado"),
}


def text(key):
    return str(TEXTS.get(key, key))


def raise_alert(key, message=""):
    """Mark the situation as active. Returns the alert (a new one only if it was solved)."""
    alert = StorageAlert.objects.filter(key=key, active=True).first()
    if alert is not None:
        return alert
    logger.warning("event=storage_alert key=%s", key)
    return StorageAlert.objects.create(key=key, message=message)


def resolve(key):
    """The situation is over: the next time it happens it is told again."""
    return StorageAlert.objects.filter(key=key, active=True).update(
        active=False, resolved_at=timezone.now()
    )


def set_state(key, active, message=""):
    if active:
        return raise_alert(key, message)
    resolve(key)
    return None


def active():
    return list(StorageAlert.objects.filter(active=True).order_by("raised_at", "pk"))


def send_pending(now=None):
    """Worker job: push the active alerts not told yet, outside the quiet hours."""
    from notifications.services.digest import in_quiet_hours

    now = now or timezone.now()
    pending = list(StorageAlert.objects.filter(active=True, sent_at__isnull=True))
    if not pending or in_quiet_hours(now):
        return 0
    sent = 0
    for alert in pending:
        sent += _push(alert)
        alert.sent_at = now
        alert.save(update_fields=["sent_at"])
    return sent


def _push(alert):
    from accounts.models import Role
    from notifications.models import PushSubscription
    from notifications.services import payloads, push

    if not push.is_enabled():
        return 0
    sent = 0
    subscriptions = PushSubscription.objects.filter(
        user__role=Role.SUPERADMIN, user__is_active=True
    )
    for subscription in subscriptions:
        try:
            with translation.override(subscription.language):
                payload = payloads.build(
                    "backup",
                    text(alert.key),
                    reverse("admin_archive"),
                    f"storage-{alert.key}",
                )
            sent += push.send(subscription, payload)
        except Exception:  # an alert must never break the worker
            logger.exception("event=storage_alert_push_failed subscription=%s", subscription.pk)
    logger.info("event=storage_alert_sent key=%s devices=%d", alert.key, sent)
    return sent
