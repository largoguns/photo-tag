"""Is the archive there? (docs/spec/drive-storage.md, «Salvaguardas»).

With STORAGE_ENABLED the photos and the original scans live in the rclone mount of Google
Drive (ARCHIVE_DIR). If the mount is not there, ARCHIVE_DIR is an empty folder of the SSD:
writing in it would hide files under the mount when it comes back. So every write in the
archive first checks that the marker file at its root exists and can be read (cached for
30 s), and nothing is written without it. Without STORAGE_ENABLED the archive is the NAS
folders, always there.
"""

import logging
import threading
import time
from pathlib import Path

from django.conf import settings

logger = logging.getLogger("storage")

CACHE_SECONDS = 30
_lock = threading.Lock()
_cache = {"key": None, "at": 0.0, "ok": True}


class ArchiveUnavailable(OSError):
    """The archive is not mounted: nothing may be written in it."""


def marker_path():
    return Path(settings.ARCHIVE_DIR) / settings.ARCHIVE_MARKER


def probe():
    """The marker exists and can be read. A broken FUSE mount raises ENOTCONN: False."""
    try:
        with open(marker_path(), "rb") as marker:
            marker.read(64)
        return True
    except OSError:
        return False


def available(force=False):
    if not settings.STORAGE_ENABLED:
        return True
    key = str(marker_path())
    now = time.monotonic()
    with _lock:
        if not force and _cache["key"] == key and now - _cache["at"] < CACHE_SECONDS:
            return _cache["ok"]
    ok = probe()
    with _lock:
        _cache.update(key=key, at=now, ok=ok)
    if not ok:
        logger.warning("event=archive_unavailable marker=%s", key)
    return ok


def reset():
    """Forget the cached answer (tests, and after the worker checks the mount)."""
    with _lock:
        _cache.update(key=None, at=0.0, ok=True)


def ensure_writable():
    """Raise ArchiveUnavailable (and alert the superadmins) when the archive is not there."""
    if available():
        return
    from exporter.services import storage_alerts

    try:
        storage_alerts.raise_alert(storage_alerts.ARCHIVE_UNMOUNTED)
    except Exception:  # the alert must never hide the real error
        logger.exception("event=archive_alert_failed")
    raise ArchiveUnavailable("the archive is not mounted: nothing is written in it")
