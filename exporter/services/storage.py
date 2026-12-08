"""State of the archive in Google Drive (docs/spec/drive-storage.md).

The «storage» service mounts the encrypted archive with rclone; the worker reads its state
every 5 minutes from rclone's remote control (internal network only): uploads waiting,
upload errors and the cache on the SSD. Once an hour it also asks Google how full the
account is. What it sees goes to StorageStatus (the web shows it) and to the alerts.
"""

import base64
import json
import logging
import re
import shutil
import urllib.error
import urllib.request
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from catalog.services import archive
from exporter.models import LocalCopyRun, StorageCheckRun, StorageStatus
from exporter.services import remote_backup, storage_alerts

logger = logging.getLogger("storage")

RC_TIMEOUT_SECONDS = 15
PENDING_ALERT_AFTER = timedelta(hours=1)
ERROR_CHECKS_ALERT = 2  # checks in a row with upload errors
ACCOUNT_EVERY = timedelta(hours=1)
ACCOUNT_WARN = 80
ACCOUNT_FULL = 95
LOCAL_COPY_STALE = timedelta(hours=48)
_SIZE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([KMGTP]?)i?B?\s*$", re.IGNORECASE)


class RcError(Exception):
    """The remote control of the «storage» service did not answer."""


def parse_size(value):
    """«25G» → bytes (rclone's suffixes are powers of 1024). None if it cannot be read."""
    match = _SIZE.match(str(value or ""))
    if not match:
        return None
    number, unit = float(match.group(1)), match.group(2).upper()
    return int(number * 1024 ** "BKMGTP".index(unit or "B"))


def percent(used, total):
    if not total or used is None:
        return None
    return round(100 * used / total)


# --- Remote control ---------------------------------------------------------------------


def rc(command, **params):
    """POST to rclone's remote control. Returns the JSON answer."""
    request = urllib.request.Request(
        f"{settings.STORAGE_RC_URL}/{command}",
        data=json.dumps(params).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    if settings.STORAGE_RC_USER:
        credentials = f"{settings.STORAGE_RC_USER}:{settings.STORAGE_RC_PASS}".encode()
        request.add_header("Authorization", f"Basic {base64.b64encode(credentials).decode()}")
    try:
        with urllib.request.urlopen(request, timeout=RC_TIMEOUT_SECONDS) as response:
            return json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        raise RcError(f"HTTP {exc.code} from the storage service ({command})") from exc
    except (OSError, ValueError) as exc:
        raise RcError(f"the storage service does not answer ({command}): {exc}") from exc


def refresh_listing():
    """Ask the mount to read the folders again (after uploading straight to Drive)."""
    try:
        rc("vfs/refresh", recursive="true")
    except RcError as exc:
        logger.warning("event=storage_refresh_failed error=%s", exc)


# --- Google account ---------------------------------------------------------------------


def account_usage():
    """(used, total) bytes of the Google account (`rclone about`), counting the trash and
    the rest of Google (Gmail, Photos): it is all the same 15 GB."""
    about = json.loads(
        remote_backup._rclone("about", "--json", settings.STORAGE_ACCOUNT_REMOTE) or "{}"
    )
    total = about.get("total")
    if not total:
        return None, None
    if about.get("free") is not None:
        return total - about["free"], total
    used = sum(about.get(key) or 0 for key in ("used", "trashed", "other"))
    return used, total


# --- The check every 5 minutes ----------------------------------------------------------


def _ssd(status):
    for candidate in (settings.LOCAL_DIR, settings.BACKUPS_DIR, settings.DATA_DIR):
        if Path(candidate).is_dir():
            usage = shutil.disk_usage(candidate)
            status.ssd_used, status.ssd_total = usage.used, usage.total
            return
    status.ssd_used = status.ssd_total = None


def _mount(status, now):
    archive.reset()
    status.mounted = archive.available(force=True)
    storage_alerts.set_state(storage_alerts.ARCHIVE_UNMOUNTED, not status.mounted)
    try:
        stats = rc("vfs/stats")
    except RcError as exc:
        status.rc_ok = False
        status.error = remote_backup.scrub(exc)
        logger.warning("event=storage_rc_failed error=%s", status.error)
        return
    status.rc_ok = True
    status.error = ""
    disk = stats.get("diskCache") or {}
    status.uploads_pending = int(disk.get("uploadsQueued") or 0) + int(
        disk.get("uploadsInProgress") or 0
    )
    status.upload_errors = int(disk.get("erroredFiles") or 0)
    status.cache_used = disk.get("bytesUsed")
    status.cache_max = parse_size(settings.STORAGE_CACHE_MAX_SIZE)
    if status.uploads_pending:
        status.pending_since = status.pending_since or now
    else:
        status.pending_since = None
    status.error_checks = status.error_checks + 1 if status.upload_errors else 0
    if disk.get("outOfSpace"):
        status.error = "the mount cache is out of space"


def _account(status, now):
    if status.account_checked_at and now - status.account_checked_at < ACCOUNT_EVERY:
        return
    try:
        status.account_used, status.account_total = account_usage()
        status.account_checked_at = now
    except (remote_backup.RcloneError, ValueError) as exc:
        logger.warning("event=storage_account_failed error=%s", remote_backup.scrub(exc))


def _local_copy_stale(now):
    if not settings.LOCAL_COPY_ENABLED:
        return False
    runs = LocalCopyRun.objects.exclude(status=LocalCopyRun.Status.RUNNING)
    last_ok = runs.filter(status=LocalCopyRun.Status.OK).first()
    since = last_ok.started_at if last_ok else getattr(runs.last(), "started_at", None)
    return since is not None and now - since > LOCAL_COPY_STALE


def _alerts(status, now):
    pending_long = bool(status.pending_since and now - status.pending_since > PENDING_ALERT_AFTER)
    storage_alerts.set_state(storage_alerts.UPLOADS_PENDING, pending_long)
    storage_alerts.set_state(
        storage_alerts.UPLOAD_ERRORS, status.error_checks >= ERROR_CHECKS_ALERT
    )
    account = percent(status.account_used, status.account_total)
    if account is not None:
        storage_alerts.set_state(storage_alerts.ACCOUNT_80, account >= ACCOUNT_WARN)
        storage_alerts.set_state(storage_alerts.ACCOUNT_95, account >= ACCOUNT_FULL)
    ssd = percent(status.ssd_used, status.ssd_total) or 0
    cache = percent(status.cache_used, status.cache_max) or 0
    storage_alerts.set_state(storage_alerts.SSD_FULL, max(ssd, cache) >= settings.DISK_WARN_PERCENT)
    storage_alerts.set_state(storage_alerts.LOCAL_COPY_STALE, _local_copy_stale(now))


def check(now=None):
    """Worker job (every 5 minutes): state of the mount, the SSD and the account."""
    now = now or timezone.now()
    status = StorageStatus.load()
    status.checked_at = now
    status.local_copy_enabled = settings.LOCAL_COPY_ENABLED
    _ssd(status)
    if settings.STORAGE_ENABLED:
        _mount(status, now)
        _account(status, now)
    else:
        status.mounted = status.rc_ok = False
        status.uploads_pending = status.upload_errors = status.error_checks = 0
        status.pending_since = None
        for key in (
            storage_alerts.ARCHIVE_UNMOUNTED,
            storage_alerts.UPLOADS_PENDING,
            storage_alerts.UPLOAD_ERRORS,
        ):
            storage_alerts.resolve(key)
    status.save()
    _alerts(status, now)
    logger.info(
        "event=storage_checked enabled=%s mounted=%s pending=%d errors=%d",
        settings.STORAGE_ENABLED,
        status.mounted,
        status.uploads_pending,
        status.upload_errors,
    )
    return status


# --- Administration card ----------------------------------------------------------------


def summary(now=None):
    """What the «Archivo y copias» card shows of the archive (backups come apart)."""
    now = now or timezone.now()
    status = StorageStatus.objects.filter(pk=1).first()
    runs = LocalCopyRun.objects.all()
    checks = StorageCheckRun.objects.all()
    last_copy = runs.exclude(status=LocalCopyRun.Status.RUNNING).first()
    return {
        "enabled": settings.STORAGE_ENABLED,
        "status": status,
        "pending_long": bool(
            status and status.pending_since and now - status.pending_since > PENDING_ALERT_AFTER
        ),
        "account_percent": percent(status.account_used, status.account_total) if status else None,
        "account_warn": ACCOUNT_WARN,
        "cache_percent": percent(status.cache_used, status.cache_max) if status else None,
        "ssd_percent": percent(status.ssd_used, status.ssd_total) if status else None,
        "ssd_free": (status.ssd_total - status.ssd_used) if status and status.ssd_total else None,
        "disk_warn": settings.DISK_WARN_PERCENT,
        "local_copy_enabled": bool(status and status.local_copy_enabled),
        "last_copy": last_copy,
        "copy_running": runs.filter(status=LocalCopyRun.Status.RUNNING).exists(),
        "copy_stale": bool(last_copy and now - last_copy.started_at > LOCAL_COPY_STALE),
        "last_cryptcheck": checks.filter(kind=StorageCheckRun.Kind.CRYPTCHECK).first(),
        "last_restore_test": checks.filter(kind=StorageCheckRun.Kind.RESTORE).first(),
        "alerts": [storage_alerts.text(alert.key) for alert in storage_alerts.active()],
    }
