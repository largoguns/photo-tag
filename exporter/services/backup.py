"""Daily PostgreSQL dump with retention, copied outside the NAS (docs/spec/remote-backup.md)."""

import logging
import os
import subprocess
import time
from pathlib import Path

from django.conf import settings
from django.db import connection
from django.utils import timezone

from exporter.models import BackupRun
from exporter.services import remote_backup

logger = logging.getLogger("backup")

BACKUP_PREFIX = "phototag-"
BACKUP_SUFFIX = ".dump"


def _pg_env():
    db = settings.DATABASES["default"]
    env = os.environ.copy()
    env.update(
        {
            "PGHOST": str(db.get("HOST") or "localhost"),
            "PGPORT": str(db.get("PORT") or 5432),
            "PGUSER": str(db.get("USER") or ""),
            "PGPASSWORD": str(db.get("PASSWORD") or ""),
            "PGDATABASE": str(db.get("NAME") or ""),
        }
    )
    return env


def prune_backups(directory=None, retention_days=None, now=None):
    """Delete dumps older than the retention period. Returns the deleted paths."""
    directory = Path(directory or settings.BACKUPS_DIR)
    retention_days = retention_days or settings.BACKUP_RETENTION_DAYS
    cutoff = (now or time.time()) - retention_days * 86400
    deleted = []
    for path in directory.glob(f"{BACKUP_PREFIX}*{BACKUP_SUFFIX}"):
        if path.stat().st_mtime < cutoff:
            path.unlink()
            deleted.append(path)
    return deleted


def is_postgres():
    return connection.vendor == "postgresql"


def _dump(target):
    tmp = target.with_suffix(".tmp")
    try:
        subprocess.run(
            ["pg_dump", "--format=custom", "--no-owner", f"--file={tmp}"],
            env=_pg_env(),
            check=True,
            capture_output=True,
            timeout=3600,
        )
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)


def _error_text(exc):
    stderr = getattr(exc, "stderr", None)
    if isinstance(stderr, bytes):
        stderr = stderr.decode(errors="replace")
    return f"{exc}: {stderr}" if stderr else str(exc)


def backup_database(trigger=BackupRun.Trigger.SCHEDULED):
    """Dump the database, prune old dumps and copy the new one outside the NAS.

    Returns the BackupRun, or None when the database is not PostgreSQL.
    """
    if not is_postgres():
        logger.warning("event=backup_skipped reason=not_postgresql")
        return None
    directory = Path(settings.BACKUPS_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = timezone.localtime().strftime("%Y%m%d-%H%M%S")
    target = directory / f"{BACKUP_PREFIX}{stamp}{BACKUP_SUFFIX}"
    run = BackupRun(trigger=trigger, file_name=target.name)
    try:
        _dump(target)
    except Exception as exc:
        run.local_status = BackupRun.Result.FAILED
        run.error = remote_backup.scrub(_error_text(exc))
        run.save()
        BackupRun.prune()
        raise
    run.size = target.stat().st_size
    deleted = prune_backups(directory)
    logger.info(
        "event=backup_done file=%s bytes=%d pruned=%d",
        target.name,
        run.size,
        len(deleted),
    )
    remote_backup.upload(run, target)  # a failure here never touches the local dump
    BackupRun.prune()
    return run
