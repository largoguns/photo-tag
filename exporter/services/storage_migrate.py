"""Moving the archive to Google Drive and bringing it back (docs/spec/drive-storage.md).

- `storage_migrate`: uploads the current folders to the encrypted archive, checks them with
  `cryptcheck` and only then creates the marker the mount needs. It can be repeated.
- `restore_archive`: copies back from Drive or from the copy on the disks, never deleting
  nor overwriting anything (`rclone copy --ignore-existing`), and checks the files.
"""

import logging
import subprocess
import tempfile
from pathlib import Path

from django.conf import settings

from catalog.services import thumbnails
from exporter.services import remote_backup, storage, storage_checks

logger = logging.getLogger("storage")

COPY_TIMEOUT_SECONDS = 24 * 3600
PHOTO_EXCLUDES = ["--exclude", "/thumbs/**", "--exclude", "/previews/**"]
TEMPORARY = ["--exclude", "*.tmp", "--exclude", ".*.partial"]
PARTS = ("photos", "scans", "backups", "videos")


class MigrationError(Exception):
    pass


def _stream(*args, out=None):
    """Run a long rclone command, its progress lines (without secrets) to the log."""
    command = [
        "rclone",
        "--config",
        "/dev/null",
        *map(str, args),
        "--stats",
        "30s",
        "--stats-one-line",
        "-v",
    ]
    say = out or (lambda text: None)
    try:
        process = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
        )
    except FileNotFoundError as exc:
        raise remote_backup.RcloneError("rclone not installed") from exc
    last = []
    for line in process.stdout:
        line = remote_backup.scrub(line)
        if line:
            logger.info("event=rclone_progress %s", line)
            say(line)
            last = [*last[-4:], line]
    if process.wait(timeout=COPY_TIMEOUT_SECONDS):
        raise remote_backup.RcloneError(" ".join(last) or f"exit {process.returncode}")


def archive_parts():
    """(local folder, path in the archive, extra filters) uploaded by the migration."""
    return [
        (Path(settings.PHOTOS_DIR), "photos", PHOTO_EXCLUDES),
        (Path(settings.SCANS_PROCESSED_DIR), "scans/processed", []),
        (Path(settings.SCANS_DELETED_DIR), "scans/deleted", []),
    ]


def _cryptcheck(local, path, filters):
    """Differences between a local folder and its encrypted copy (0 = identical)."""
    with tempfile.TemporaryDirectory() as work:
        combined = Path(work) / "combined.txt"
        try:
            remote_backup._rclone(
                "cryptcheck",
                local,
                storage_checks.remote(path),
                "--one-way",
                "--combined",
                combined,
                *filters,
                *TEMPORARY,
                timeout=COPY_TIMEOUT_SECONDS,
            )
        except remote_backup.RcloneError as exc:
            if not combined.exists():
                raise
            logger.warning("event=migrate_cryptcheck_differences error=%s", exc)
        lines = combined.read_text().splitlines() if combined.exists() else []
    return [line for line in lines if line and not line.startswith("= ")]


def write_marker():
    with tempfile.TemporaryDirectory() as work:
        marker = Path(work) / settings.ARCHIVE_MARKER
        marker.write_text("PhotoTag archive: the mount is there when this file is.\n")
        remote_backup._rclone("copyto", marker, storage_checks.remote(settings.ARCHIVE_MARKER))


def migrate(out=None):
    """`storage_migrate`. Returns a dict with what it did; raises MigrationError."""
    say = out or (lambda text: None)
    if settings.STORAGE_ENABLED:
        raise MigrationError(
            "STORAGE_ENABLED is already on: the migration runs with the local folders "
            "(see docs/deployment.md, 9.2)."
        )
    parts = [(local, path, f) for local, path, f in archive_parts() if local.is_dir()]
    for local, path, filters in parts:
        say(f"Uploading {local} to {storage_checks.remote(path)}…")
        _stream("copy", local, storage_checks.remote(path), *filters, *TEMPORARY, out=say)
    differences = []
    for local, path, filters in parts:
        say(f"Checking {path}…")
        differences += [f"{path}: {line}" for line in _cryptcheck(local, path, filters)]
    if differences:
        for line in differences[:50]:
            say(line)
        raise MigrationError(
            f"{len(differences)} differences between the NAS and Drive: the marker is not "
            "created. Run the migration again."
        )
    write_marker()
    say("Marker created: the archive is ready to be mounted.")
    copied = thumbnails.copy_legacy()
    say(f"Thumbnails copied to {settings.THUMBS_DIR}: {copied[0]}; previews: {copied[1]}.")
    logger.info("event=storage_migrated parts=%d thumbs=%d previews=%d", len(parts), *copied)
    return {"parts": [path for _local, path, _f in parts], "copied": copied}


# --- restore_archive --------------------------------------------------------------------


def _local_parts():
    copy = Path(settings.LOCAL_COPY_DIR)
    return {
        "photos": [(copy / "archive" / "photos", "photos", Path(settings.PHOTOS_DIR))],
        "scans": [
            (
                copy / "archive" / "scans" / "processed",
                "scans/processed",
                Path(settings.SCANS_PROCESSED_DIR),
            ),
            (
                copy / "archive" / "scans" / "deleted",
                "scans/deleted",
                Path(settings.SCANS_DELETED_DIR),
            ),
        ],
        "backups": [(copy / "backups", None, Path(settings.BACKUPS_DIR))],
        "videos": [(copy / "videos", None, Path(settings.VIDEOS_DIR))],
    }


def plan(source, only=None):
    """(from, to) pairs of the restore. `source` is "drive" or "local"."""
    only = only or PARTS
    pairs = []
    for part, entries in _local_parts().items():
        if part not in only:
            continue
        for home, archive_path, app_folder in entries:
            if source == "drive":
                if part == "backups" and remote_backup.configured():
                    pairs.append((settings.BACKUP_REMOTE, app_folder))
                elif archive_path:
                    pairs.append((storage_checks.remote(archive_path), app_folder))
                # Videos are not in Drive: only in the copy on the disks.
            elif archive_path and settings.STORAGE_ENABLED:
                # The archive goes straight to Drive, not through the mount's cache.
                pairs.append((home, storage_checks.remote(archive_path)))
            else:
                pairs.append((home, app_folder))
    return pairs


def restore(source, only=None, dry_run=False, out=None):
    """`restore_archive`. Copies what is missing, never deletes nor overwrites.

    Returns (pairs, checked, problems) — the last two from check_files (None on dry runs).
    """
    say = out or (lambda text: None)
    if source not in ("drive", "local"):
        raise MigrationError("--from must be drive or local")
    unknown = set(only or ()) - set(PARTS)
    if unknown:
        raise MigrationError(f"Unknown parts: {', '.join(sorted(unknown))}")
    if source == "local" and not Path(settings.LOCAL_COPY_DIR).is_dir():
        raise MigrationError(f"There is no copy on the disks in {settings.LOCAL_COPY_DIR}")
    pairs = plan(source, only)
    for origin, target in pairs:
        if not str(origin).count(":") and not Path(origin).is_dir():
            say(f"Skipped (does not exist): {origin}")
            continue
        say(f"{'[dry run] ' if dry_run else ''}{origin} → {target}")
        filters = PHOTO_EXCLUDES if str(origin).rstrip("/").endswith("photos") else []
        extra = ["--dry-run"] if dry_run else []
        try:
            _stream(
                "copy", "--ignore-existing", *extra, origin, target, *filters, *TEMPORARY, out=say
            )
        except remote_backup.RcloneError as exc:
            if "directory not found" not in str(exc):
                raise
            say(f"Skipped (not in Drive): {origin}")
    if dry_run:
        return pairs, None, None
    if (
        source == "local"
        and settings.STORAGE_ENABLED
        and any(str(target).startswith(settings.STORAGE_REMOTE) for _o, target in pairs)
    ):
        try:
            remote_backup._rclone("lsf", storage_checks.remote(settings.ARCHIVE_MARKER))
        except remote_backup.RcloneError:
            write_marker()
            say("Marker created in the new archive.")
        storage.refresh_listing()
    checked, problems = storage_checks.check_files(out=say)
    return pairs, checked, problems
