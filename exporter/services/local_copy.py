"""Nightly copy of the archive to the USB disks, in clear (docs/spec/drive-storage.md).

rsync from the folders the application sees (the archive is read from the mount's cache
on the SSD, not downloaded) to HOST_LOCAL_COPY_DIR, writing only what changed. What is
deleted or overwritten goes to `.trash/<date>` for LOCAL_COPY_TRASH_DAYS days. Nothing is
copied when the archive is not mounted or a source folder is empty while its copy is not,
so a mount that went away never empties the copy.
"""

import logging
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

from django.conf import settings
from django.utils import timezone
from django.utils.translation import gettext

from catalog.services import archive
from exporter.models import LocalCopyRun
from exporter.services import remote_backup, storage_alerts

logger = logging.getLogger("storage")

TRASH = ".trash"
RSYNC_TIMEOUT_SECONDS = 6 * 3600
# rsync exit codes: 24 = files vanished while copying (a photo deleted meanwhile), fine;
# 25 = stopped by --max-delete.
VANISHED, MAX_DELETE = 24, 25
_FILES = re.compile(r"Number of regular files transferred:\s*([\d,.]+)")
_BYTES = re.compile(r"Total transferred file size:\s*([\d,.]+)")


def sources():
    """(source folder, place in the copy, excludes). The archive keeps its Drive layout."""
    temporary = ["--exclude=*.tmp", "--exclude=.*.partial"]
    return [
        (
            Path(settings.PHOTOS_DIR),
            "archive/photos",
            [*temporary, "--exclude=/thumbs/", "--exclude=/previews/"],
        ),
        (Path(settings.SCANS_PROCESSED_DIR), "archive/scans/processed", temporary),
        (Path(settings.SCANS_DELETED_DIR), "archive/scans/deleted", temporary),
        (Path(settings.BACKUPS_DIR), "backups", temporary),
        (Path(settings.VIDEOS_DIR), "videos", temporary),
    ]


def _empty(folder):
    try:
        return not any(Path(folder).iterdir())
    except OSError:  # missing, or a broken mount
        return True


def refusal():
    """Why copying now could empty the copy, or "" when it is safe."""
    if settings.STORAGE_ENABLED and not archive.available(force=True):
        return gettext("El archivo en Drive no está montado: no se copia nada.")
    for source, place, _excludes in sources():
        target = Path(settings.LOCAL_COPY_DIR) / place
        if _empty(source) and target.is_dir() and not _empty(target):
            return gettext("La carpeta %(folder)s está vacía y su copia no: no se copia nada.") % {
                "folder": place
            }
    return ""


def _number(pattern, text):
    match = pattern.search(text or "")
    return int(re.sub(r"[^\d]", "", match.group(1))) if match else 0


def _rsync(source, target, excludes, stamp, place):
    target.mkdir(parents=True, exist_ok=True)
    backup_dir = Path(settings.LOCAL_COPY_DIR) / TRASH / stamp / place
    command = [
        "rsync",
        "-a",
        "--delete",
        "--stats",
        "--backup",
        f"--backup-dir={backup_dir}",
        f"--max-delete={settings.LOCAL_COPY_MAX_DELETE}",
        *excludes,
        f"{source}/",
        f"{target}/",
    ]
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=RSYNC_TIMEOUT_SECONDS
        )
    except FileNotFoundError as exc:
        raise RuntimeError("rsync is not installed") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"rsync took longer than {RSYNC_TIMEOUT_SECONDS} s") from exc
    if result.returncode == MAX_DELETE:
        raise RuntimeError(
            f"{place}: more than {settings.LOCAL_COPY_MAX_DELETE} deletions, stopped "
            "(LOCAL_COPY_MAX_DELETE)"
        )
    if result.returncode not in (0, VANISHED):
        detail = (result.stderr or result.stdout or "").strip().splitlines()
        raise RuntimeError(f"{place}: rsync exit {result.returncode}: {' '.join(detail[-3:])}")
    return _number(_FILES, result.stdout), _number(_BYTES, result.stdout)


def clean_trash(now=None):
    """Delete the `.trash/<date>` folders older than LOCAL_COPY_TRASH_DAYS. Returns how many."""
    trash = Path(settings.LOCAL_COPY_DIR) / TRASH
    if not trash.is_dir():
        return 0
    today = timezone.localdate(now or timezone.now())
    limit = today - timedelta(days=settings.LOCAL_COPY_TRASH_DAYS)
    removed = 0
    for folder in trash.iterdir():
        try:
            day = datetime.strptime(folder.name[:10], "%Y-%m-%d").date()
        except ValueError:
            continue
        if folder.is_dir() and day < limit:
            shutil.rmtree(folder, ignore_errors=True)
            removed += 1
    return removed


def run(now=None):
    """Worker job at LOCAL_COPY_HOUR and `local_copy`. Returns the LocalCopyRun, or None
    when there is no folder for the copy (HOST_LOCAL_COPY_DIR)."""
    if not settings.LOCAL_COPY_ENABLED:
        logger.info("event=local_copy_skipped reason=no_folder")
        return None
    now = now or timezone.now()
    record = LocalCopyRun.objects.create(started_at=now)
    reason = refusal()
    if reason:
        return _finish(record, LocalCopyRun.Status.REFUSED, reason)
    stamp = timezone.localtime(now).strftime("%Y-%m-%d-%H%M%S")
    try:
        for source, place, excludes in sources():
            if not source.is_dir():
                continue
            files, size = _rsync(
                source, Path(settings.LOCAL_COPY_DIR) / place, excludes, stamp, place
            )
            record.files += files
            record.bytes += size
        record.trash_removed = clean_trash(now)
    except Exception as exc:
        return _finish(record, LocalCopyRun.Status.FAILED, remote_backup.scrub(exc))
    return _finish(record, LocalCopyRun.Status.OK)


def _finish(record, status, error=""):
    record.status = status
    record.error = error
    record.finished_at = timezone.now()
    record.save()
    LocalCopyRun.prune()
    failed = status != LocalCopyRun.Status.OK
    storage_alerts.set_state(storage_alerts.LOCAL_COPY_FAILED, failed)
    if not failed:
        storage_alerts.resolve(storage_alerts.LOCAL_COPY_STALE)
    log = logger.error if failed else logger.info
    log(
        "event=local_copy_done status=%s files=%d bytes=%d trash_removed=%d error=%s",
        status,
        record.files,
        record.bytes,
        record.trash_removed,
        error,
    )
    return record


def summary_text(record):
    """One line for the result of «Copiar a los discos ahora»."""
    if record is None:
        return False, gettext("No hay carpeta para la copia en los discos (HOST_LOCAL_COPY_DIR).")
    if record.status == LocalCopyRun.Status.OK:
        return True, gettext("Copia a los discos hecha: %(files)d ficheros nuevos o cambiados.") % {
            "files": record.files
        }
    return False, gettext("La copia a los discos no se ha hecho: %(reason)s") % {
        "reason": record.error
    }
