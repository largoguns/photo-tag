"""Copy of each database dump outside the NAS with rclone (docs/spec/remote-backup.md).

Destination-agnostic: rclone runs with `--config /dev/null`, so its only configuration is
the RCLONE_CONFIG_* environment variables of the worker. Moving from Google Drive to any
other rclone remote is a matter of variables. The previous copy on the remote is only
deleted once the new one is there, with the same size; a failed upload never touches the
local dump.
"""

import json
import logging
import os
import re
import subprocess
import tempfile
import time
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext, ngettext

from exporter.models import BackupRequest, BackupRun

logger = logging.getLogger("backup")

RETRY_DELAY_SECONDS = 300
LIST_TIMEOUT_SECONDS = 120
DUMP_NAME = re.compile(r"^phototag-\d{8}-\d{6}\.dump$")
CHECK_FILE = ".phototag-check"
ERROR_LENGTH = 1000
ALERT_EVERY = timedelta(days=1)
STALE_AFTER = timedelta(hours=48)

# Values of RCLONE_CONFIG_* variables that are secret whatever their length.
_SECRET_NAMES = ("TOKEN", "SECRET", "PASS", "KEY", "CLIENT_ID")
_TOKEN_FIELDS = re.compile(r'("(?:access|refresh)_token"\s*:\s*)"[^"]*"')


class RcloneError(Exception):
    """rclone failed; the message is already free of secrets."""


def configured():
    """A destination is set (it can be tested even while the upload is off)."""
    return bool(settings.BACKUP_REMOTE)


def enabled():
    """Dumps are uploaded: the BACKUP_REMOTE_ENABLED switch is on and there is a destination."""
    return settings.BACKUP_REMOTE_ENABLED and configured()


def remote_path(name, remote=None):
    remote = (remote or settings.BACKUP_REMOTE).rstrip("/")
    return f"{remote}{name}" if remote.endswith(":") else f"{remote}/{name}"


# --- Secrets ----------------------------------------------------------------------------


def _secrets():
    values = set()
    for name, value in os.environ.items():
        if not name.startswith("RCLONE_CONFIG_") or not value:
            continue
        if any(part in name for part in _SECRET_NAMES) or len(value) >= 16:
            values.add(value)
        try:  # a token is JSON: its parts may show up on their own
            parsed = json.loads(value)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            values.update(str(v) for v in parsed.values() if isinstance(v, str) and len(v) >= 8)
    return sorted(values, key=len, reverse=True)


def scrub(text):
    """Text without any rclone secret, trimmed: safe for logs, the database and the UI."""
    text = _TOKEN_FIELDS.sub(r'\1"***"', str(text or ""))
    for secret in _secrets():
        text = text.replace(secret, "***")
    text = text.strip()
    return text if len(text) <= ERROR_LENGTH else text[: ERROR_LENGTH - 1] + "…"


def explain(error):
    """Readable reason of an rclone error (for the administration card and the check)."""
    lowered = (error or "").lower()
    if any(k in lowered for k in ("invalid_grant", "expired or revoked", "unauthorized_client")):
        return gettext(
            "El token de Google ha caducado o se ha revocado: repite la autorización "
            "(guía de despliegue, sección 9)."
        )
    if any(k in lowered for k in ("didn't find section", "not found in config", "unknown backend")):
        return gettext(
            "El destino de rclone no está configurado: revisa BACKUP_REMOTE y las variables "
            "RCLONE_CONFIG_*."
        )
    if "rclone not installed" in lowered:
        return gettext("rclone no está instalado en el contenedor.")
    network = ("dial tcp", "no such host", "i/o timeout", "network is unreachable", "timed out")
    if any(k in lowered for k in (*network, "connection refused", "timeout after")):
        return gettext("Sin conexión con el destino: comprueba la salida a internet del worker.")
    if any(k in lowered for k in ("not found", "permission", "403", "insufficient")):
        return gettext("No se puede acceder a la carpeta del destino.")
    if not error:
        return gettext("Error desconocido.")
    return gettext("Error de rclone: %(error)s") % {"error": error.splitlines()[0][:200]}


# --- rclone -----------------------------------------------------------------------------


def _rclone(*args, timeout=LIST_TIMEOUT_SECONDS):
    command = ["rclone", "--config", "/dev/null", *map(str, args)]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError as exc:
        raise RcloneError("rclone not installed") from exc
    except subprocess.TimeoutExpired as exc:
        raise RcloneError(f"timeout after {timeout}s ({args[0]})") from exc
    if result.returncode:
        message = scrub(result.stderr or result.stdout) or f"exit status {result.returncode}"
        raise RcloneError(message)
    return result.stdout


def _remote_dumps(remote=None):
    """Names of the dumps on the remote, oldest first. Other files are never listed."""
    listing = _rclone("lsf", "--files-only", remote or settings.BACKUP_REMOTE)
    names = (line.strip() for line in listing.splitlines())
    return sorted(name for name in names if DUMP_NAME.match(name))


def _copy_and_check(path):
    _rclone("copyto", path, remote_path(path.name), timeout=settings.BACKUP_REMOTE_TIMEOUT_SECONDS)
    listing = json.loads(_rclone("lsjson", "--files-only", settings.BACKUP_REMOTE) or "[]")
    copied = next((entry for entry in listing if entry.get("Name") == path.name), None)
    if copied is None:
        raise RcloneError(f"{path.name} not found on the remote after the upload")
    if copied.get("Size") != path.stat().st_size:
        raise RcloneError(
            f"size mismatch: {copied.get('Size')} on the remote, {path.stat().st_size} here"
        )


def apply_retention():
    """Delete all but the newest BACKUP_REMOTE_KEEP dumps. Returns (deleted, kept)."""
    names = _remote_dumps()
    old = names[: -settings.BACKUP_REMOTE_KEEP] if len(names) > settings.BACKUP_REMOTE_KEEP else []
    for name in old:
        _rclone("deletefile", remote_path(name))
    return old, len(names) - len(old)


def _wait(seconds):
    time.sleep(seconds)  # the job runs in its own scheduler thread


def upload(run, path):
    """Copy the dump `path` to BACKUP_REMOTE and record the result in `run` (saved)."""
    run.remote = settings.BACKUP_REMOTE if enabled() else ""
    if not enabled():
        run.remote_status = BackupRun.Result.SKIPPED
        run.save()
        return run
    path = Path(path)
    error = None
    for attempt in (1, 2):
        if attempt == 2:
            _wait(RETRY_DELAY_SECONDS)
        run.attempts = attempt
        try:
            _copy_and_check(path)
            error = None
            break
        except RcloneError as exc:
            error = str(exc)
            logger.warning(
                "event=backup_remote_attempt_failed file=%s attempt=%d error=%s",
                path.name,
                attempt,
                error,
            )
    if error:
        return _failed(run, error)
    run.remote_status = BackupRun.Result.OK
    try:
        run.remote_deleted, run.remote_count = apply_retention()
    except RcloneError as exc:  # the new copy is there: only the cleanup failed
        run.error = scrub(f"retention: {exc}")
        logger.warning("event=backup_remote_retention_failed error=%s", run.error)
    run.save()
    logger.info(
        "event=backup_remote_done file=%s remote=%s deleted=%d kept=%s",
        path.name,
        run.remote,
        len(run.remote_deleted),
        run.remote_count,
    )
    return run


def _failed(run, error):
    from accounts.services import audit

    run.remote_status = BackupRun.Result.FAILED
    run.error = scrub(error)
    run.save()
    audit.log(None, "backup.remote_failed", run, error=run.error)
    logger.error("event=backup_remote_failed file=%s error=%s", run.file_name, run.error)
    return run


def upload_latest():
    """`backup_db --remote-only`: upload the newest local dump without making a new one."""
    directory = Path(settings.BACKUPS_DIR)
    dumps = sorted(p for p in directory.glob("phototag-*.dump") if DUMP_NAME.match(p.name))
    if not dumps:
        return None
    path = dumps[-1]
    run = BackupRun(
        trigger=BackupRun.Trigger.COMMAND, file_name=path.name, size=path.stat().st_size
    )
    upload(run, path)
    BackupRun.prune()
    return run


def _probe(remote):
    """Write, read and delete a small file in `remote`. Returns an error text or ""."""
    content = f"PhotoTag {timezone.now().isoformat()}\n"
    with tempfile.TemporaryDirectory() as tmp:
        probe = Path(tmp) / CHECK_FILE
        probe.write_text(content)
        _rclone("copyto", probe, remote_path(CHECK_FILE, remote))
    read = _rclone("cat", remote_path(CHECK_FILE, remote))
    _rclone("deletefile", remote_path(CHECK_FILE, remote))
    if read != content:
        return gettext("El fichero de prueba no se ha leído igual que se escribió.")
    return ""


def storage_configured():
    """The rclone remote of the archive (gcrypt) has its variables (drive-storage.md)."""
    name = settings.STORAGE_REMOTE.partition(":")[0].upper()
    return bool(name) and bool(os.environ.get(f"RCLONE_CONFIG_{name}_TYPE"))


def _check_archive_remotes():
    """The Google account and the encrypted archive answer. Returns (ok, message)."""
    from exporter.services import storage

    try:
        used, total = storage.account_usage()
        error = _probe(settings.STORAGE_REMOTE)
    except (RcloneError, ValueError) as exc:
        logger.warning("event=storage_remote_check_failed error=%s", exc)
        return False, gettext("Archivo en Drive: %(reason)s") % {"reason": explain(str(exc))}
    if error:
        return False, gettext("Archivo en Drive: %(reason)s") % {"reason": error}
    from django.template.defaultfilters import filesizeformat

    space = (
        gettext(" (cuenta: %(used)s de %(total)s)")
        % {"used": filesizeformat(used), "total": filesizeformat(total)}
        if total
        else ""
    )
    return True, gettext("Archivo en Drive correcto: %(remote)s%(space)s") % {
        "remote": settings.STORAGE_REMOTE,
        "space": space,
    }


def check_connection():
    """Test the backup destination and, if configured, the archive in Drive (gdrive and
    gcrypt). Returns (ok, message); touches no copy."""
    results = []
    if configured():
        try:
            error = _probe(settings.BACKUP_REMOTE)
            count = len(_remote_dumps())
        except RcloneError as exc:
            logger.warning("event=backup_remote_check_failed error=%s", exc)
            results.append((False, explain(str(exc))))
        else:
            if error:
                results.append((False, error))
            else:
                results.append(
                    (
                        True,
                        ngettext(
                            "Conexión correcta: %(count)d copia en %(remote)s",
                            "Conexión correcta: %(count)d copias en %(remote)s",
                            count,
                        )
                        % {"count": count, "remote": settings.BACKUP_REMOTE},
                    )
                )
    if storage_configured():
        results.append(_check_archive_remotes())
    if not results:
        return False, gettext("No hay destino configurado: BACKUP_REMOTE está vacía.")
    return all(ok for ok, _message in results), " · ".join(message for _ok, message in results)


# --- Requests from Administration -------------------------------------------------------


def request(user, kind):
    """Queue a backup or a connection test for the worker. None if one is already queued."""
    from accounts.services import audit

    active = [BackupRequest.Status.PENDING, BackupRequest.Status.RUNNING]
    if BackupRequest.objects.filter(kind=kind, status__in=active).exists():
        return None
    queued = BackupRequest.objects.create(kind=kind, requested_by=user)
    if kind == BackupRequest.Kind.BACKUP:
        audit.log(user, "backup.manual", queued)
    return queued


def run_summary(run):
    if run is None:
        return False, gettext("La base de datos no es PostgreSQL: no se ha hecho ninguna copia.")
    if run.remote_status == BackupRun.Result.OK:
        return True, gettext("Copia hecha y subida a %(remote)s.") % {"remote": run.remote}
    if run.remote_status == BackupRun.Result.SKIPPED:
        return True, gettext("Copia local hecha (copia externa desactivada).")
    return False, gettext("Copia local hecha, pero la copia externa ha fallado: %(reason)s") % {
        "reason": explain(run.error)
    }


def run_pending_requests():
    """Worker job: run the oldest pending backup or connection test."""
    from exporter.services import backup

    with transaction.atomic():
        queued = (
            BackupRequest.objects.select_for_update(skip_locked=True)
            .filter(status=BackupRequest.Status.PENDING)
            .order_by("requested_at", "pk")
            .first()
        )
        if queued is None:
            return None
        queued.status = BackupRequest.Status.RUNNING
        queued.save(update_fields=["status"])
    try:
        if queued.kind == BackupRequest.Kind.CHECK:
            ok, message = check_connection()
        elif queued.kind == BackupRequest.Kind.LOCAL_COPY:
            from exporter.services import local_copy

            ok, message = local_copy.summary_text(local_copy.run())
        elif queued.kind == BackupRequest.Kind.RESTORE_TEST:
            from exporter.services import storage_checks

            ok, message = storage_checks.summary_text(storage_checks.restore_test())
        else:
            ok, message = run_summary(backup.backup_database(BackupRun.Trigger.MANUAL))
    except Exception as exc:
        logger.exception("event=backup_request_failed request=%s", queued.pk)
        ok, message = False, scrub(exc) or gettext("Error desconocido.")
    queued.status = BackupRequest.Status.DONE if ok else BackupRequest.Status.FAILED
    queued.message = message
    queued.finished_at = timezone.now()
    queued.save(update_fields=["status", "message", "finished_at"])
    return queued


# --- Alert ------------------------------------------------------------------------------


def send_failure_alert(now=None):
    """Worker job: push «La copia de seguridad externa ha fallado» to the superadmins.

    Only for the latest run, once, outside the quiet hours (the nightly copy always fails
    inside them, so the alert waits for the morning) and at most once a day.
    """
    from notifications.services.digest import in_quiet_hours

    now = now or timezone.now()
    latest = BackupRun.objects.first()
    if latest is None or latest.remote_status != BackupRun.Result.FAILED or latest.alerted_at:
        return 0
    if in_quiet_hours(now):
        return 0
    if BackupRun.objects.filter(alerted_at__gt=now - ALERT_EVERY).exists():
        return 0
    sent = _push_to_superadmins()
    latest.alerted_at = now
    latest.save(update_fields=["alerted_at"])
    logger.info("event=backup_alert_sent run=%s devices=%d", latest.pk, sent)
    return sent


def _push_to_superadmins():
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
                    gettext("La copia de seguridad externa ha fallado"),
                    reverse("admin_archive"),
                    "backup",
                )
            sent += push.send(subscription, payload)
        except Exception:  # an alert must never break the worker
            logger.exception("event=backup_alert_failed subscription=%s", subscription.pk)
    return sent


# --- Administration card ----------------------------------------------------------------


def summary(now=None):
    """What the «Copias de seguridad» card shows."""
    now = now or timezone.now()
    runs = BackupRun.objects.all()
    latest = runs.first()
    last_local = runs.filter(local_status=BackupRun.Result.OK).first()
    last_remote = runs.filter(remote_status=BackupRun.Result.OK).first()
    tried = runs.exclude(remote_status=BackupRun.Result.SKIPPED).first()
    failed = tried is not None and tried.remote_status == BackupRun.Result.FAILED
    stale = last_remote is not None and now - last_remote.created_at > STALE_AFTER
    requests = BackupRequest.objects.all()
    return {
        "latest": latest,
        "local_failed": latest is not None and latest.local_status == BackupRun.Result.FAILED,
        "last_local": last_local,
        "last_remote": last_remote,
        # Whether the upload is on, as the worker saw it on its last dump.
        "remote_configured": last_local is not None
        and last_local.remote_status != BackupRun.Result.SKIPPED,
        "failed": failed,
        "failure_reason": explain(tried.error) if failed else "",
        "stale": stale,
        "last_check": requests.filter(kind=BackupRequest.Kind.CHECK).first(),
        "last_manual": requests.filter(kind=BackupRequest.Kind.BACKUP).first(),
        "last_local_copy": requests.filter(kind=BackupRequest.Kind.LOCAL_COPY).first(),
        "last_restore_test": requests.filter(kind=BackupRequest.Kind.RESTORE_TEST).first(),
        "busy": requests.filter(
            status__in=[BackupRequest.Status.PENDING, BackupRequest.Status.RUNNING]
        ).exists(),
    }
