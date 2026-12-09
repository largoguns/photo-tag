"""Archive in Google Drive with a cache on the SSD and a nightly copy to the USB disks
(docs/spec/drive-storage.md).

rclone is the fake script of the remote backup tests (gcrypt "encrypts" with the identity),
the mount is a temporary folder with the marker, rsync and the remote control are stand-ins.
"""

import datetime
import json
import logging
import os
import shutil
import subprocess
from pathlib import Path

import cv2
import numpy as np
import pytest
from django.core.management import CommandError, call_command
from django.urls import reverse
from django.utils import timezone

from catalog.models import Photo, Scan
from catalog.services import archive, thumbnails, variant_storage
from exporter.models import (
    BackupRequest,
    LocalCopyRun,
    StorageAlert,
    StorageCheckRun,
    StorageStatus,
)
from exporter.services import (
    local_copy,
    remote_backup,
    storage,
    storage_alerts,
    storage_checks,
    storage_migrate,
)
from scanner.services import images, pipeline
from tests.exporter.test_remote_backup import TOKEN, FakeRclone, sent, subscribe  # noqa: F401
from tests.scanner.test_pipeline import put_scan

pytestmark = pytest.mark.django_db

PASSWORD = "crypt-password-very-secret-1"
RC_PASS = "rc-password-very-secret-2"
MORNING = datetime.datetime(2026, 12, 8, 10, 0, tzinfo=datetime.UTC)


# --- Fixtures ---------------------------------------------------------------------------


@pytest.fixture
def mounted(data_dirs, settings):
    """STORAGE_ENABLED with the archive «mounted»: a folder with the marker."""
    root = data_dirs / "archive"
    settings.STORAGE_ENABLED = True
    settings.ARCHIVE_DIR = root
    settings.PHOTOS_DIR = root / "photos"
    settings.SCANS_PROCESSED_DIR = root / "scans" / "processed"
    settings.SCANS_DELETED_DIR = root / "scans" / "deleted"
    for folder in (settings.PHOTOS_DIR, settings.SCANS_PROCESSED_DIR):
        folder.mkdir(parents=True, exist_ok=True)
    (root / settings.ARCHIVE_MARKER).write_text("PhotoTag archive\n")
    return root


def unmount(settings):
    """The mount went away: the folder is empty underneath."""
    shutil.rmtree(settings.ARCHIVE_DIR)
    Path(settings.ARCHIVE_DIR).mkdir()
    archive.reset()


@pytest.fixture
def drive(tmp_path, monkeypatch, settings):
    """Fake rclone with the Google account and the encrypted archive over it."""
    settings.BACKUP_REMOTE_ENABLED = True
    settings.BACKUP_REMOTE = "gcrypt:backups"
    settings.STORAGE_REMOTE = "gcrypt:archive"
    fake = FakeRclone(tmp_path, monkeypatch)
    monkeypatch.setenv("RCLONE_CONFIG_GCRYPT_TYPE", "crypt")
    monkeypatch.setenv("RCLONE_CONFIG_GCRYPT_REMOTE", "gdrive:PhotoTag")
    monkeypatch.setenv("RCLONE_CONFIG_GCRYPT_PASSWORD", PASSWORD)
    fake.archive = fake.root / "gcrypt" / "archive"
    fake.backups = fake.root / "gcrypt" / "backups"
    fake.archive.mkdir(parents=True)
    fake.backups.mkdir(parents=True)
    return fake


@pytest.fixture
def copy_folder(settings, data_dirs):
    settings.LOCAL_COPY_ENABLED = True
    settings.LOCAL_COPY_DIR = data_dirs / "local-copy"
    settings.VIDEOS_DIR = data_dirs / "videos"
    return settings.LOCAL_COPY_DIR


@pytest.fixture
def rsync(monkeypatch):
    """rsync stand-in: records the command and copies like `rsync -a --delete` would."""
    calls = []
    real_run = subprocess.run

    def fake(command, **kwargs):
        if command[0] != "rsync":
            return real_run(command, **kwargs)
        calls.append(command)
        source, target = Path(command[-2]), Path(command[-1])
        copied = 0
        for path in source.rglob("*"):
            relative = path.relative_to(source)
            if path.is_file() and relative.parts[0] not in ("thumbs", "previews"):
                (target / relative).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target / relative)
                copied += 1
        stats = (
            f"Number of regular files transferred: {copied:,}\n"
            f"Total transferred file size: {copied * 1000:,} bytes\n"
        )
        return subprocess.CompletedProcess(command, 0, stdout=stats, stderr="")

    monkeypatch.setattr(local_copy.subprocess, "run", fake)
    return calls


def photo_with_file(name="p1.jpg", scan_name="scan1.png"):
    sha = (name.encode().hex() * 64)[:64]
    scan = Scan.objects.create(reviewed=True, sha256=sha, file_name=scan_name)
    photo = Photo.objects.create(scan=scan, file_name=name, index=0, width=80, height=60)
    image = np.full((60, 80, 3), 128, np.uint8)
    images.save_photo(image, name)
    cv2.imwrite(str(Path(settings_value("SCANS_PROCESSED_DIR")) / scan_name), image)
    return photo


def settings_value(name):
    from django.conf import settings

    return getattr(settings, name)


# --- Safeguards: nothing is written without the archive ---------------------------------


def test_without_storage_the_archive_is_always_there(settings, data_dirs):
    settings.STORAGE_ENABLED = False
    assert archive.available()
    archive.ensure_writable()
    assert StorageAlert.objects.count() == 0


def test_without_the_marker_nothing_is_written_and_scans_wait(mounted, settings):
    unmount(settings)
    path = put_scan(settings.SCANS_INBOX_DIR)
    assert pipeline.process_inbox() == []
    assert path.exists()  # waits in the inbox
    assert not any(Path(settings.ARCHIVE_DIR).iterdir())  # nothing under the mount
    with pytest.raises(archive.ArchiveUnavailable):
        images.save_photo(np.zeros((10, 10, 3), np.uint8), "x.jpg")
    with pytest.raises(archive.ArchiveUnavailable):
        pipeline.process_file(path)
    assert not any(Path(settings.ARCHIVE_DIR).iterdir())
    alerts = StorageAlert.objects.filter(key=storage_alerts.ARCHIVE_UNMOUNTED)
    assert alerts.count() == 1  # told once, however many writes are refused


@pytest.mark.image
def test_scans_are_processed_again_when_the_archive_is_back(mounted, settings):
    marker = Path(settings.ARCHIVE_DIR) / settings.ARCHIVE_MARKER
    content = marker.read_text()
    marker.unlink()
    path = put_scan(settings.SCANS_INBOX_DIR)
    assert pipeline.process_inbox() == []
    marker.write_text(content)
    archive.reset()
    assert len(pipeline.process_inbox()) == 1
    assert not path.exists()
    assert (Path(settings.SCANS_PROCESSED_DIR) / path.name).exists()


def test_a_web_upload_stays_in_the_inbox(mounted, settings, client, alice):
    from catalog.models import Upload
    from tests.scanner.test_uploads import image_file

    unmount(settings)
    client.force_login(alice)
    response = client.post(
        reverse("upload"),
        {"kind": "single", "files": [image_file()]},
        HTTP_ACCEPT="application/json",
    )
    assert response.json()["results"][0]["ok"] is True
    assert pipeline.process_inbox() == []
    upload = Upload.objects.get()
    assert upload.status == Upload.Status.PENDING  # never marked as failed
    assert [p.name for p in Path(settings.SCANS_INBOX_DIR).iterdir()] == [upload.stored_name]


def test_the_photo_view_says_the_archive_is_not_there(mounted, settings, client, alice):
    photo = photo_with_file()
    client.force_login(alice)
    assert (
        "El archivo no está disponible"
        not in client.get(reverse("photo_detail", args=[photo.pk])).content.decode()
    )
    unmount(settings)
    content = client.get(reverse("photo_detail", args=[photo.pk])).content.decode()
    assert "El archivo no está disponible ahora mismo" in content


def test_the_worker_pauses_the_jobs_that_need_the_archive(mounted, settings):
    from scanner.management.commands import run_worker

    calls = []
    unmount(settings)
    run_worker.job(lambda: calls.append("archive"), needs_archive=True)()
    run_worker.job(lambda: calls.append("other"))()
    assert calls == ["other"]


def test_the_alert_is_pushed_once_outside_the_quiet_hours(sent, superadmin, mounted, settings):  # noqa: F811
    subscribe(superadmin)
    unmount(settings)
    for _ in range(3):
        with pytest.raises(archive.ArchiveUnavailable):
            archive.ensure_writable()
    night = datetime.datetime(2026, 12, 8, 2, 0, tzinfo=datetime.UTC)
    assert storage_alerts.send_pending(night) == 0
    assert storage_alerts.send_pending(MORNING) == 1
    assert storage_alerts.send_pending(MORNING) == 0
    assert "El archivo en Drive no está montado" in sent[0]["body"] or "montado" in json.dumps(
        sent[0], ensure_ascii=False
    )
    storage_alerts.resolve(storage_alerts.ARCHIVE_UNMOUNTED)  # back, then gone again
    storage_alerts.raise_alert(storage_alerts.ARCHIVE_UNMOUNTED)
    assert storage_alerts.send_pending(MORNING) == 1


# --- Thumbnails and previews on the local SSD -------------------------------------------


def test_thumbnails_and_previews_never_go_to_the_archive(mounted, settings):
    path = put_scan(settings.SCANS_INBOX_DIR)
    scan = pipeline.process_inbox()[0]
    photo = scan.photos.first()
    assert images.thumb_path(photo.file_name, 400).is_relative_to(settings.THUMBS_DIR)
    assert images.thumb_path(photo.file_name, 400).exists()
    assert images.preview_path(scan.sha256).is_relative_to(settings.PREVIEWS_DIR)
    assert images.preview_path(scan.sha256).exists()
    in_archive = [p.name for p in Path(settings.ARCHIVE_DIR).rglob("*") if p.is_file()]
    assert not any(name.endswith(("_400.jpg", "_1600.jpg")) for name in in_archive)
    assert f"{scan.sha256}.jpg" not in in_archive
    assert not path.exists()


def test_restore_sheet_previews_stay_on_the_ssd(mounted, settings):
    ok, data = cv2.imencode(".jpg", np.full((50, 50, 3), 90, np.uint8))
    key, _size = variant_storage.store(data.tobytes(), "previews")
    assert variant_storage.path(key).is_relative_to(settings.PREVIEWS_DIR)
    assert variant_storage.thumb_path(key, 400).exists()
    unmount(settings)  # temporary previews are still made without the archive
    ok, other = cv2.imencode(".jpg", np.full((50, 50, 3), 30, np.uint8))
    variant_storage.store(other.tobytes(), "previews")
    with pytest.raises(archive.ArchiveUnavailable):
        variant_storage.store(other.tobytes(), "restored")


def test_regenerate_thumbs_missing_makes_only_what_is_missing(mounted, settings, capsys):
    photo = photo_with_file()
    images.make_thumbnails(photo.file_name)
    images.thumb_path(photo.file_name, 400).unlink()
    kept = images.thumb_path(photo.file_name, 1600)
    before = kept.stat().st_mtime_ns
    os.utime(kept, ns=(before - 10**9, before - 10**9))
    call_command("regenerate_thumbs", "--missing")
    assert images.thumb_path(photo.file_name, 400).exists()
    assert images.preview_path(photo.scan.sha256).exists()
    out = capsys.readouterr().out
    assert "Thumbnails made: 1" in out and "Previews made: 1" in out


def test_regenerate_thumbs_copies_the_old_ones_first(data_dirs, settings):
    old_thumbs, old_previews = thumbnails.legacy_dirs()
    old_thumbs.mkdir(parents=True)
    old_previews.mkdir(parents=True)
    (old_thumbs / "a_400.jpg").write_bytes(b"thumb")
    (old_previews / "abc.jpg").write_bytes(b"preview")
    counts = thumbnails.regenerate(missing_only=True)
    assert counts["copied"] == 2
    assert (Path(settings.THUMBS_DIR) / "a_400.jpg").read_bytes() == b"thumb"
    assert (Path(settings.PREVIEWS_DIR) / "abc.jpg").read_bytes() == b"preview"


# --- Nightly copy to the disks ----------------------------------------------------------


def test_local_copy_does_nothing_without_a_folder(settings, data_dirs, rsync):
    settings.LOCAL_COPY_ENABLED = False
    assert local_copy.run() is None
    assert rsync == [] and LocalCopyRun.objects.count() == 0
    with pytest.raises(CommandError, match="HOST_LOCAL_COPY_DIR"):
        call_command("local_copy")


def test_local_copy_mirrors_with_trash_and_a_delete_limit(mounted, copy_folder, rsync, settings):
    photo_with_file()
    (Path(settings.BACKUPS_DIR) / "phototag-20261208-030000.dump").write_bytes(b"PGDMP")
    record = local_copy.run()
    assert record.status == LocalCopyRun.Status.OK and record.files == 3
    archive_call = rsync[0]
    assert archive_call[:2] == ["rsync", "-a"] and "--delete" in archive_call
    assert any(arg.startswith(f"--backup-dir={copy_folder}/.trash/") for arg in archive_call)
    assert f"--max-delete={settings.LOCAL_COPY_MAX_DELETE}" in archive_call
    assert "--exclude=/thumbs/" in archive_call
    assert (copy_folder / "archive" / "photos" / "p1.jpg").exists()
    assert (copy_folder / "archive" / "scans" / "processed" / "scan1.png").exists()
    assert (copy_folder / "backups" / "phototag-20261208-030000.dump").exists()
    assert StorageAlert.objects.filter(active=True).count() == 0


def test_local_copy_refuses_without_the_marker(mounted, copy_folder, rsync, settings):
    unmount(settings)
    record = local_copy.run()
    assert record.status == LocalCopyRun.Status.REFUSED and rsync == []
    assert "no está montado" in record.error
    assert StorageAlert.objects.filter(key=storage_alerts.LOCAL_COPY_FAILED, active=True).exists()


def test_local_copy_refuses_when_a_source_is_empty_and_its_copy_is_not(
    mounted, copy_folder, rsync, settings
):
    copied = copy_folder / "archive" / "photos"
    copied.mkdir(parents=True)
    (copied / "p1.jpg").write_bytes(b"photo")
    record = local_copy.run()  # PHOTOS_DIR is empty: a mount half there
    assert record.status == LocalCopyRun.Status.REFUSED and rsync == []
    assert (copied / "p1.jpg").exists()


def test_local_copy_stopped_by_max_delete_fails(mounted, copy_folder, monkeypatch, settings):
    photo_with_file()

    def stopped(command, **kwargs):
        return subprocess.CompletedProcess(command, 25, stdout="", stderr="Deletions stopped")

    monkeypatch.setattr(local_copy.subprocess, "run", stopped)
    record = local_copy.run()
    assert record.status == LocalCopyRun.Status.FAILED and "LOCAL_COPY_MAX_DELETE" in record.error


def test_local_copy_cleans_the_old_trash(mounted, copy_folder, rsync, settings):
    photo_with_file()
    trash = copy_folder / ".trash"
    today = timezone.localdate()
    old = trash / f"{today - datetime.timedelta(days=31):%Y-%m-%d}-040000"
    recent = trash / f"{today - datetime.timedelta(days=5):%Y-%m-%d}-040000"
    for folder in (old, recent):
        (folder / "archive").mkdir(parents=True)
    record = local_copy.run()
    assert record.trash_removed == 1
    assert not old.exists() and recent.exists()


# --- Migration --------------------------------------------------------------------------


def local_archive(settings):
    settings.STORAGE_ENABLED = False
    photos = Path(settings.PHOTOS_DIR)
    (photos / "thumbs").mkdir(parents=True, exist_ok=True)
    (photos / "previews").mkdir(parents=True, exist_ok=True)
    (photos / "a.jpg").write_bytes(b"photo a")
    (photos / "stories").mkdir(exist_ok=True)
    (photos / "stories" / "s.m4a").write_bytes(b"audio")
    (photos / "thumbs" / "a_400.jpg").write_bytes(b"thumb")
    (photos / "previews" / "sha.jpg").write_bytes(b"preview")
    Path(settings.SCANS_PROCESSED_DIR).mkdir(parents=True, exist_ok=True)
    (Path(settings.SCANS_PROCESSED_DIR) / "scan.png").write_bytes(b"scan")


def test_migrate_uploads_checks_and_creates_the_marker(data_dirs, drive, settings, capsys):
    local_archive(settings)
    call_command("storage_migrate")
    files = sorted(
        p.relative_to(drive.archive).as_posix() for p in drive.archive.rglob("*") if p.is_file()
    )
    assert files == [
        ".phototag-archive",
        "photos/a.jpg",
        "photos/stories/s.m4a",
        "scans/processed/scan.png",
    ]
    commands = drive.calls()
    assert "cryptcheck" in commands and commands.index("cryptcheck") > commands.index("copy")
    assert (Path(settings.THUMBS_DIR) / "a_400.jpg").exists()
    assert (Path(settings.PREVIEWS_DIR) / "sha.jpg").exists()
    call_command("storage_migrate")  # can be repeated
    assert "Migration done" in capsys.readouterr().out


def test_migrate_creates_no_marker_with_differences(data_dirs, drive, settings, monkeypatch):
    local_archive(settings)
    monkeypatch.setattr(storage_migrate, "_cryptcheck", lambda *a: ["* photos/a.jpg"])
    with pytest.raises(CommandError, match="differences"):
        call_command("storage_migrate")
    assert not (drive.archive / ".phototag-archive").exists()


def test_migrate_refuses_once_storage_is_on(mounted, drive):
    with pytest.raises(CommandError, match="STORAGE_ENABLED"):
        call_command("storage_migrate")


# --- Restore ----------------------------------------------------------------------------


def test_restore_from_drive_never_overwrites_and_checks_the_files(data_dirs, drive, settings):
    settings.STORAGE_ENABLED = False
    photo = photo_with_file()
    (drive.archive / "photos").mkdir(parents=True)
    (drive.archive / "photos" / "p1.jpg").write_bytes(b"other bytes")
    (drive.archive / "photos" / "lost.jpg").write_bytes(b"lost")
    (drive.backups / "phototag-20261208-030000.dump").write_bytes(b"PGDMP")
    call_command("restore_archive", "--from", "drive", "--only", "photos,backups")
    assert images.photo_path(photo.file_name).read_bytes() != b"other bytes"  # kept
    assert images.photo_path("lost.jpg").read_bytes() == b"lost"
    assert (Path(settings.BACKUPS_DIR) / "phototag-20261208-030000.dump").exists()
    logged = [json.loads(line) for line in drive.log.read_text().splitlines()]
    copies = [args for args in logged if args[2] == "copy"]
    assert copies and all("--ignore-existing" in args for args in copies)
    assert not any(args[2] == "sync" for args in logged)


def test_restore_dry_run_copies_nothing(data_dirs, drive, settings, capsys):
    settings.STORAGE_ENABLED = False
    (drive.archive / "photos").mkdir(parents=True)
    (drive.archive / "photos" / "lost.jpg").write_bytes(b"lost")
    call_command("restore_archive", "--from", "drive", "--dry-run")
    assert not images.photo_path("lost.jpg").exists()
    assert "Dry run" in capsys.readouterr().out


def test_restore_from_the_disks_goes_straight_to_drive(mounted, drive, copy_folder, settings):
    home = copy_folder / "archive" / "photos"
    home.mkdir(parents=True)
    (home / "p9.jpg").write_bytes(b"from the disks")
    monkey_rc = []
    storage_rc = storage.rc
    try:
        storage.rc = lambda command, **params: monkey_rc.append(command) or {}
        call_command("restore_archive", "--from", "local", "--only", "photos")
    finally:
        storage.rc = storage_rc
    assert (drive.archive / "photos" / "p9.jpg").read_bytes() == b"from the disks"
    assert (drive.archive / ".phototag-archive").exists()  # a new, empty archive
    assert monkey_rc == ["vfs/refresh"]


def test_restore_rejects_unknown_parts(data_dirs, drive):
    with pytest.raises(CommandError, match="Unknown parts"):
        call_command("restore_archive", "--from", "drive", "--only", "music")


# --- check_files ------------------------------------------------------------------------


def test_check_files_finds_a_missing_and_a_corrupt_file(data_dirs, settings):
    settings.STORAGE_ENABLED = False
    good = photo_with_file("good.jpg", "s1.png")
    photo_with_file("gone.jpg", "s2.png")
    broken = photo_with_file("broken.jpg", "s3.png")
    images.photo_path("gone.jpg").unlink()
    images.photo_path(broken.file_name).write_bytes(b"\xff\xd8 not a jpeg")
    checked, problems = storage_checks.check_files()
    assert checked == 6
    assert len(problems) == 1 and "gone.jpg: missing" in problems[0]
    checked, problems = storage_checks.check_files(deep=True)
    assert len(problems) == 2 and any("broken.jpg" in line for line in problems)
    with pytest.raises(CommandError, match="2 problems"):
        call_command("check_files", "--deep")
    assert images.photo_path(good.file_name).exists()


# --- Weekly cryptcheck and monthly restore test -----------------------------------------


def home_and_drive(copy_folder, drive):
    home = copy_folder / "archive" / "photos"
    home.mkdir(parents=True, exist_ok=True)
    (drive.archive / "photos").mkdir(parents=True, exist_ok=True)
    for index in range(5):
        (home / f"{index}.jpg").write_bytes(f"photo {index}".encode())
        (drive.archive / "photos" / f"{index}.jpg").write_bytes(f"photo {index}".encode())
    (drive.archive / ".phototag-archive").write_text("marker")
    (copy_folder / "backups").mkdir(exist_ok=True)
    for folder in (copy_folder / "backups", drive.backups):
        (folder / "phototag-20261208-030000.dump").write_bytes(b"PGDMP dump")
    return home


def test_weekly_check_matches_drive_with_the_disks(mounted, drive, copy_folder):
    home_and_drive(copy_folder, drive)
    run = storage_checks.cryptcheck()
    assert run.ok and run.checked == 5 and run.differences == 0
    (drive.archive / "photos" / "3.jpg").write_bytes(b"changed in drive")
    run = storage_checks.cryptcheck()
    assert not run.ok and run.differences == 1 and run.details == ["* photos/3.jpg"]
    assert StorageAlert.objects.filter(key=storage_alerts.CRYPTCHECK, active=True).exists()


def test_restore_test_passes_with_equal_files(mounted, drive, copy_folder, monkeypatch, capsys):
    home_and_drive(copy_folder, drive)
    listed = []
    monkeypatch.setattr(
        storage_checks, "pg_restore_list", lambda path: listed.append(path) or (True, "")
    )
    call_command("storage_restore_test", "--sample", "3")
    run = StorageCheckRun.objects.get(kind=StorageCheckRun.Kind.RESTORE)
    assert run.ok and run.checked == 4  # 3 files and the dump
    assert len(listed) == 1
    assert "Restore test passed" in capsys.readouterr().out
    # Straight from Drive: never through the mount.
    logged = [json.loads(line) for line in drive.log.read_text().splitlines()]
    assert all(args[3].startswith("gcrypt:") for args in logged if args[2] == "copyto")


def test_restore_test_fails_with_a_different_file(mounted, drive, copy_folder, monkeypatch):
    home = home_and_drive(copy_folder, drive)
    for path in home.iterdir():
        path.write_bytes(b"rotten at home")
    monkeypatch.setattr(storage_checks, "pg_restore_list", lambda path: (True, ""))
    with pytest.raises(CommandError, match="Restore test failed"):
        call_command("storage_restore_test")
    assert StorageAlert.objects.filter(key=storage_alerts.RESTORE_TEST, active=True).exists()


def test_restore_test_fails_with_an_unreadable_dump(mounted, drive, copy_folder, monkeypatch):
    home_and_drive(copy_folder, drive)
    monkeypatch.setattr(storage_checks, "pg_restore_list", lambda path: (False, "bad header"))
    run = storage_checks.restore_test()
    assert not run.ok and any("pg_restore" in line for line in run.details)


# --- State of the mount -----------------------------------------------------------------


def vfs(queued=0, errors=0, used=1024**3):
    return {
        "diskCache": {
            "bytesUsed": used,
            "erroredFiles": errors,
            "uploadsInProgress": 0,
            "uploadsQueued": queued,
        }
    }


@pytest.fixture
def remote_control(monkeypatch):
    answer = {"vfs/stats": vfs()}

    def fake(command, **params):
        value = answer[command]
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(storage, "rc", fake)
    return answer


def active_keys():
    return sorted(StorageAlert.objects.filter(active=True).values_list("key", flat=True))


def test_uploads_pending_more_than_an_hour_alert(mounted, drive, remote_control):
    now = timezone.now()
    remote_control["vfs/stats"] = vfs(queued=4)
    status = storage.check(now)
    assert status.mounted and status.uploads_pending == 4 and status.pending_since == now
    assert storage_alerts.UPLOADS_PENDING not in active_keys()
    storage.check(now + datetime.timedelta(minutes=65))
    assert storage_alerts.UPLOADS_PENDING in active_keys()
    remote_control["vfs/stats"] = vfs()
    storage.check(now + datetime.timedelta(minutes=70))
    assert storage_alerts.UPLOADS_PENDING not in active_keys()


def test_repeated_upload_errors_alert(mounted, drive, remote_control):
    remote_control["vfs/stats"] = vfs(errors=2)
    storage.check()
    assert storage_alerts.UPLOAD_ERRORS not in active_keys()
    storage.check()
    assert storage_alerts.UPLOAD_ERRORS in active_keys()


def test_the_mount_going_away_alerts(mounted, drive, remote_control, settings):
    storage.check()
    assert StorageStatus.load().mounted
    unmount(settings)
    storage.check()
    assert not StorageStatus.load().mounted
    assert storage_alerts.ARCHIVE_UNMOUNTED in active_keys()


@pytest.mark.parametrize(
    ("free", "expected"),
    [
        (int(15 * 1024**3 * 0.5), []),
        (int(15 * 1024**3 * 0.18), [storage_alerts.ACCOUNT_80]),
        (int(15 * 1024**3 * 0.03), [storage_alerts.ACCOUNT_80, storage_alerts.ACCOUNT_95]),
    ],
)
def test_account_space_alerts(mounted, drive, remote_control, monkeypatch, free, expected):
    total = 15 * 1024**3
    monkeypatch.setenv("FAKE_RCLONE_ABOUT", json.dumps({"total": total, "free": free}))
    status = storage.check()
    assert status.account_total == total and status.account_used == total - free
    assert [key for key in active_keys() if key.startswith("account")] == sorted(expected)


def test_ssd_alert_at_the_threshold(mounted, drive, remote_control, monkeypatch, settings):
    settings.DISK_WARN_PERCENT = 85
    usage = shutil._ntuple_diskusage(total=100, used=84, free=16)
    monkeypatch.setattr(storage.shutil, "disk_usage", lambda path: usage)
    storage.check()
    assert storage_alerts.SSD_FULL not in active_keys()
    usage = shutil._ntuple_diskusage(total=100, used=86, free=14)
    storage.check()
    assert storage_alerts.SSD_FULL in active_keys()


def test_a_cache_near_its_limit_alerts(mounted, drive, remote_control, settings):
    settings.STORAGE_CACHE_MAX_SIZE = "10G"
    remote_control["vfs/stats"] = vfs(used=9 * 1024**3)
    storage.check()
    assert storage_alerts.SSD_FULL in active_keys()


def test_the_remote_control_not_answering_is_shown(mounted, drive, remote_control):
    remote_control["vfs/stats"] = storage.RcError("the storage service does not answer")
    status = storage.check()
    assert not status.rc_ok and "does not answer" in status.error


def test_with_storage_off_nothing_is_asked(settings, data_dirs, remote_control, drive):
    settings.STORAGE_ENABLED = False
    remote_control["vfs/stats"] = AssertionError("not asked")
    status = storage.check()
    assert not status.mounted and drive.calls() == []
    assert settings.PHOTOS_DIR == data_dirs / "photos"


def test_parse_size():
    assert storage.parse_size("25G") == 25 * 1024**3
    assert storage.parse_size("512M") == 512 * 1024**2
    assert storage.parse_size("nonsense") is None


# --- Connection check -------------------------------------------------------------------


def test_connection_check_tries_the_account_and_the_archive(drive):
    (drive.backups / "phototag-20261208-030000.dump").write_bytes(b"PGDMP")
    ok, message = remote_backup.check_connection()
    assert ok, message
    assert "1 copia en gcrypt:backups" in message and "Archivo en Drive correcto" in message
    assert "about" in drive.calls()


def test_connection_check_explains_a_broken_archive(drive, monkeypatch):
    monkeypatch.delenv("RCLONE_CONFIG_GDRIVE_TYPE")
    ok, message = remote_backup.check_connection()
    assert not ok and "no está configurado" in message


# --- Secrets ----------------------------------------------------------------------------


def test_secrets_never_reach_messages_logs_or_the_card(
    mounted, drive, copy_folder, remote_control, client, superadmin, caplog, monkeypatch, settings
):
    settings.STORAGE_RC_PASS = RC_PASS
    monkeypatch.setenv("RCLONE_CONFIG_GCRYPT_PASSWORD2", RC_PASS)
    drive.mode("revoked")  # rclone's error carries the token
    caplog.set_level(logging.INFO)
    remote_control["vfs/stats"] = storage.RcError(f"refused with {RC_PASS}")
    storage.check()
    storage_checks.cryptcheck()
    storage_checks.restore_test()
    ok, message = remote_backup.check_connection()
    client.force_login(superadmin)
    content = client.get(reverse("admin_archive")).content.decode()
    home = client.get(reverse("admin_home")).content.decode()
    texts = [
        message,
        content,
        home,
        caplog.text,
        json.dumps(list(StorageCheckRun.objects.values()), default=str),
    ]
    texts.append(StorageStatus.load().error)
    for secret in (PASSWORD, RC_PASS, json.loads(TOKEN)["access_token"]):
        assert all(secret not in text for text in texts), secret


# --- Administration ---------------------------------------------------------------------


def test_card_shows_the_archive_and_the_copies(mounted, client, superadmin, settings):
    now = timezone.now()
    StorageStatus.objects.create(
        pk=1,
        checked_at=now,
        mounted=True,
        rc_ok=True,
        uploads_pending=3,
        account_used=13 * 1024**3,
        account_total=15 * 1024**3,
        cache_used=2 * 1024**3,
        cache_max=25 * 1024**3,
        ssd_used=50,
        ssd_total=100,
        local_copy_enabled=True,
    )
    LocalCopyRun.objects.create(status=LocalCopyRun.Status.OK, files=12, bytes=4096)
    StorageCheckRun.objects.create(kind=StorageCheckRun.Kind.CRYPTCHECK, ok=True, checked=40)
    storage_alerts.raise_alert(storage_alerts.ACCOUNT_80)
    client.force_login(superadmin)
    content = client.get(reverse("admin_archive")).content.decode()
    for text in (
        "Archivo y copias",
        "Archivo en Drive",
        "Montado",
        "3 ficheros pendientes de subir",
        "Cuenta de Google: 13,0",
        "(87 %)",
        "Pronto hará falta ampliar el plan",
        "Caché del SSD",
        "Copia nocturna en los discos",
        "12 ficheros copiados",
        "40 ficheros iguales",
        "La cuenta de Google está al 80 %",
        "Copiar a los discos ahora",
        "Probar restauración",
        "Comprobar conexión",
    ):
        assert text in content, text


def test_card_says_when_there_is_no_folder_for_the_copy(client, superadmin, settings):
    settings.STORAGE_ENABLED = False
    StorageStatus.objects.create(pk=1, checked_at=timezone.now(), local_copy_enabled=False)
    client.force_login(superadmin)
    content = client.get(reverse("admin_archive")).content.decode()
    assert "Desactivado: las fotos y los escaneos están en los discos del NAS" in content
    assert "Sin carpeta para la copia (HOST_LOCAL_COPY_DIR)" in content
    assert "Copiar a los discos ahora" not in content


def test_the_buttons_queue_requests_for_the_worker(
    mounted, drive, copy_folder, rsync, client, superadmin, admin_user, monkeypatch
):
    client.force_login(admin_user)
    assert client.post(reverse("backup_local_copy")).status_code == 403
    client.force_login(superadmin)
    client.post(reverse("backup_local_copy"))
    client.post(reverse("backup_restore_test"))
    photo_with_file()
    copy = remote_backup.run_pending_requests()
    assert copy.kind == BackupRequest.Kind.LOCAL_COPY and copy.status == BackupRequest.Status.DONE
    assert "Copia a los discos hecha" in copy.message
    home_and_drive(copy_folder, drive)
    monkeypatch.setattr(storage_checks, "pg_restore_list", lambda path: (True, ""))
    test = remote_backup.run_pending_requests()
    assert test.kind == BackupRequest.Kind.RESTORE_TEST
    assert "Prueba de restauración" in test.message
