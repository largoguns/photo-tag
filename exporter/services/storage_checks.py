"""Checks of the archive (docs/spec/drive-storage.md, «Comprobaciones»).

- Weekly: `rclone cryptcheck` of the copy on the disks against the encrypted archive.
- Monthly (`storage_restore_test`): files downloaded straight from Drive, without the
  mount, compared with the copy at home, and the newest database dump checked.
- `check_files`: every file the database points to exists and can be read.
"""

import hashlib
import logging
import random
import subprocess
import tempfile
from pathlib import Path

from django.conf import settings
from django.utils import timezone
from django.utils.translation import gettext

from exporter.models import StorageCheckRun
from exporter.services import remote_backup, storage_alerts

logger = logging.getLogger("storage")

CRYPTCHECK_TIMEOUT_SECONDS = 6 * 3600
DOWNLOAD_TIMEOUT_SECONDS = 1800
DETAILS = 20
SAMPLE = 20
# Never compared: the marker of the mount and what is made again on the SSD.
EXCLUDES = ["--exclude", f"/{settings.ARCHIVE_MARKER}", "--exclude", "*.partial"]


def remote(path=""):
    return (
        remote_backup.remote_path(path, settings.STORAGE_REMOTE)
        if path
        else (settings.STORAGE_REMOTE)
    )


def local_archive():
    """The archive at home to compare with Drive: the copy on the disks when there is one."""
    if settings.LOCAL_COPY_ENABLED:
        return Path(settings.LOCAL_COPY_DIR) / "archive"
    return Path(settings.ARCHIVE_DIR)


def _finish(run, kind_alert):
    run.finished_at = timezone.now()
    run.save()
    StorageCheckRun.prune()
    storage_alerts.set_state(kind_alert, not run.ok)
    logger.log(
        logging.INFO if run.ok else logging.ERROR,
        "event=storage_check kind=%s ok=%s checked=%d differences=%d error=%s",
        run.kind,
        run.ok,
        run.checked,
        run.differences,
        run.error,
    )
    return run


# --- Weekly cryptcheck ------------------------------------------------------------------


def cryptcheck():
    """Worker job (STORAGE_CHECK_WEEKDAY, 05:00): Drive decrypts and matches the copy at
    home. Returns the StorageCheckRun, or None when there is nothing to compare."""
    if not settings.STORAGE_ENABLED or not settings.LOCAL_COPY_ENABLED:
        logger.info("event=cryptcheck_skipped reason=disabled")
        return None
    run = StorageCheckRun.objects.create(kind=StorageCheckRun.Kind.CRYPTCHECK)
    with tempfile.TemporaryDirectory() as work:
        combined = Path(work) / "combined.txt"
        error = ""
        try:
            remote_backup._rclone(
                "cryptcheck",
                local_archive(),
                remote(),
                "--combined",
                combined,
                *EXCLUDES,
                timeout=CRYPTCHECK_TIMEOUT_SECONDS,
            )
        except remote_backup.RcloneError as exc:  # also when there are differences
            error = str(exc)
        lines = combined.read_text().splitlines() if combined.exists() else []
    same = [line for line in lines if line.startswith("= ")]
    different = [line for line in lines if line and not line.startswith("= ")]
    run.checked = len(same) + len(different)
    run.differences = len(different)
    run.details = different[:DETAILS]
    if error and not lines:  # rclone itself failed: nothing was compared
        run.error = remote_backup.explain(error)
    run.ok = not different and not run.error and bool(lines)
    if not lines and not run.error:
        run.error = gettext("No se ha comparado ningún fichero.")
    return _finish(run, storage_alerts.CRYPTCHECK)


# --- Monthly restore test ---------------------------------------------------------------


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def pg_restore_list(path):
    """The dump can be read by pg_restore (its table of contents)."""
    try:
        result = subprocess.run(
            ["pg_restore", "--list", str(path)], capture_output=True, text=True, timeout=600
        )
    except FileNotFoundError:
        return False, "pg_restore is not installed"
    return result.returncode == 0, (result.stderr or "").strip()[:300]


def _dump_reference(name):
    for folder in (Path(settings.LOCAL_COPY_DIR) / "backups", Path(settings.BACKUPS_DIR)):
        if settings.LOCAL_COPY_ENABLED or folder == Path(settings.BACKUPS_DIR):
            if (folder / name).is_file():
                return folder / name
    return None


def restore_test(sample=SAMPLE):
    """`storage_restore_test`: download SAMPLE random files and the newest dump straight
    from Drive and compare them with the copy at home. Returns the StorageCheckRun."""
    run = StorageCheckRun.objects.create(kind=StorageCheckRun.Kind.RESTORE)
    reference = local_archive()
    problems = []
    try:
        listing = remote_backup._rclone(
            "lsf", "-R", "--files-only", *EXCLUDES, remote(), timeout=DOWNLOAD_TIMEOUT_SECONDS
        )
        names = [line.strip() for line in listing.splitlines() if line.strip()]
        candidates = [name for name in names if (reference / name).is_file()]
        chosen = random.sample(candidates, min(sample, len(candidates)))
        with tempfile.TemporaryDirectory() as work:
            for name in chosen:
                target = Path(work) / "files" / name
                remote_backup._rclone(
                    "copyto", remote(name), target, timeout=DOWNLOAD_TIMEOUT_SECONDS
                )
                run.checked += 1
                if _sha256(target) != _sha256(reference / name):
                    problems.append(f"* {name}")
            problems += _check_dump(Path(work), run)
        if not chosen:
            run.error = gettext("No hay ficheros en Drive que también estén en casa.")
    except remote_backup.RcloneError as exc:
        run.error = remote_backup.explain(str(exc))
    run.differences = len(problems)
    run.details = problems[:DETAILS]
    run.ok = not problems and not run.error
    return _finish(run, storage_alerts.RESTORE_TEST)


def _check_dump(work, run):
    if not remote_backup.configured():
        return []
    dumps = remote_backup._remote_dumps()
    if not dumps:
        return [
            gettext("No hay copias de la base de datos en %(remote)s")
            % {"remote": settings.BACKUP_REMOTE}
        ]
    name = dumps[-1]
    target = work / "dump" / name
    remote_backup._rclone(
        "copyto", remote_backup.remote_path(name), target, timeout=DOWNLOAD_TIMEOUT_SECONDS
    )
    run.checked += 1
    problems = []
    home = _dump_reference(name)
    if home is not None and _sha256(home) != _sha256(target):
        problems.append(f"* backups/{name}")
    ok, detail = pg_restore_list(target)
    if not ok:
        problems.append(f"! backups/{name}: pg_restore --list: {detail}")
    return problems


def summary_text(run):
    """One line for the result of «Probar restauración»."""
    if run.ok:
        return True, gettext("Prueba de restauración correcta: %(count)d ficheros iguales.") % {
            "count": run.checked
        }
    return False, gettext(
        "Prueba de restauración fallida: %(differences)d diferencias. %(error)s"
    ) % {"differences": run.differences, "error": run.error}


# --- check_files ------------------------------------------------------------------------


def _read(path, deep):
    with open(path, "rb") as handle:
        if not deep:
            handle.read(65536)
            return
        while handle.read(1 << 20):
            pass


def _decode_image(path):
    from PIL import Image

    with Image.open(path) as image:
        image.load()


def files_to_check():
    """(what, path, is_image) of every file the database points to."""
    from catalog.models import NowPhoto, Photo, PhotoStory, PhotoVariant, Scan, Visit
    from catalog.services import story_storage, then_now, variant_storage, visit_storage
    from scanner.services import images
    from videos.models import VideoJob
    from videos.services import storage as video_storage

    for photo in Photo.objects.only("pk", "file_name").order_by("pk"):
        # original on purpose (best-version-everywhere.md)
        yield f"photo {photo.pk}", images.photo_path(photo.file_name), True
    for scan in Scan.objects.only("pk", "file_name").order_by("pk"):
        yield f"scan {scan.pk}", Path(settings.SCANS_PROCESSED_DIR) / scan.file_name, True
    for variant in PhotoVariant.objects.only("pk", "image_key").order_by("pk"):
        yield f"version {variant.pk}", variant_storage.path(variant.image_key), True
    for story in PhotoStory.objects.exclude(audio_key="").only("pk", "audio_key"):
        yield f"story {story.pk}", story_storage.path(story.audio_key), False
    for visit in Visit.objects.exclude(audio_key="").only("pk", "audio_key"):
        yield f"visit {visit.pk}", visit_storage.path(visit.audio_key), False
    for now in NowPhoto.objects.all():
        for key in (now.original_key, now.aligned_key, now.share_key, now.video_key):
            if key:
                yield f"then-now {now.pk}", then_now.path(key), key.endswith(".jpg")
    for job in VideoJob.objects.exclude(video_key="").only("pk", "video_key"):
        yield f"video {job.pk}", video_storage.path(job.video_key), False


def check_files(deep=False, out=None):
    """Every file of the database exists and can be read (and decoded, with `deep`).

    Returns (checked, problems) where problems are lines «what: path: reason».
    """
    say = out or (lambda text: None)
    checked, problems = 0, []
    for index, (what, path, is_image) in enumerate(files_to_check(), 1):
        checked += 1
        try:
            if not Path(path).is_file():
                problems.append(f"{what}: {path}: missing")
                continue
            _read(path, deep)
            if deep and is_image:
                _decode_image(path)
        except Exception as exc:  # unreadable or corrupt
            problems.append(f"{what}: {path}: {type(exc).__name__}: {exc}"[:300])
        if index % 500 == 0:
            say(f"{index} files checked, {len(problems)} problems")
    logger.info("event=check_files checked=%d problems=%d deep=%s", checked, len(problems), deep)
    return checked, problems
