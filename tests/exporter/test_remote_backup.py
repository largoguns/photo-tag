"""Copy of the database dump outside the NAS with rclone (docs/spec/remote-backup.md).

rclone is a fake script on the PATH (fake_rclone.py): no network, a folder per remote.
"""

import datetime
import json
import logging
import os
import sys
from pathlib import Path

import pytest
from django.core.management import CommandError, call_command
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditLog
from exporter.models import BackupRequest, BackupRun
from exporter.services import backup, remote_backup
from notifications.models import PushSubscription
from notifications.services import push

pytestmark = pytest.mark.django_db

SECRET = "ya29.a0-very-secret-access"
REFRESH = "1//refresh-very-secret-token"
TOKEN = json.dumps(
    {"access_token": SECRET, "token_type": "Bearer", "refresh_token": REFRESH, "expiry": "x"}
)
REMOTE = "gdrive:PhotoTag/backups"
# Local time 2026-11-11 (Europe/Madrid, UTC+1): 03:30 is inside the quiet hours 22-9.
NIGHT = datetime.datetime(2026, 11, 11, 2, 30, tzinfo=datetime.UTC)
MORNING = datetime.datetime(2026, 11, 11, 9, 0, tzinfo=datetime.UTC)


class FakeRclone:
    def __init__(self, tmp_path, monkeypatch):
        self.monkeypatch = monkeypatch
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        script = bin_dir / "rclone"
        source = Path(__file__).with_name("fake_rclone.py").read_text()
        script.write_text(f"#!{sys.executable}\n{source}")
        script.chmod(0o755)
        self.root = tmp_path / "remotes"
        self.log = tmp_path / "rclone.log"
        self.folder = self.root / "gdrive" / "PhotoTag" / "backups"
        self.folder.mkdir(parents=True)
        monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
        monkeypatch.setenv("FAKE_RCLONE_ROOT", str(self.root))
        monkeypatch.setenv("FAKE_RCLONE_LOG", str(self.log))
        monkeypatch.setenv("RCLONE_CONFIG_GDRIVE_TYPE", "drive")
        monkeypatch.setenv("RCLONE_CONFIG_GDRIVE_SCOPE", "drive.file")
        monkeypatch.setenv("RCLONE_CONFIG_GDRIVE_TOKEN", TOKEN)

    def mode(self, value):
        self.monkeypatch.setenv("FAKE_RCLONE_MODE", value)

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line)[2] for line in self.log.read_text().splitlines()]

    def files(self):
        return sorted(p.name for p in self.folder.iterdir())

    def put(self, *names):
        for name in names:
            (self.folder / name).write_bytes(b"old")


@pytest.fixture
def rclone(tmp_path, monkeypatch, settings):
    settings.BACKUP_REMOTE_ENABLED = True
    settings.BACKUP_REMOTE = REMOTE
    settings.BACKUP_REMOTE_KEEP = 2
    return FakeRclone(tmp_path, monkeypatch)


@pytest.fixture
def waits(monkeypatch):
    calls = []
    monkeypatch.setattr(remote_backup, "_wait", calls.append)
    return calls


@pytest.fixture
def dump(monkeypatch, data_dirs):
    """pg_dump stand-in: the tests run on SQLite."""
    monkeypatch.setattr(backup, "is_postgres", lambda: True)
    monkeypatch.setattr(backup, "_dump", lambda target: target.write_bytes(b"PGDMP" + b"x" * 100))


@pytest.fixture
def sent(monkeypatch, settings):
    settings.VAPID_PUBLIC_KEY, settings.VAPID_PRIVATE_KEY = push.generate_vapid_keys()
    settings.VAPID_SUBJECT = "mailto:test@example.com"
    settings.NOTIFY_QUIET_HOURS = "22-9"
    calls = []
    monkeypatch.setattr(push, "send", lambda subscription, payload: calls.append(payload) or True)
    return calls


def subscribe(user):
    return PushSubscription.objects.create(
        user=user, endpoint=f"https://push.example.com/{user.username}", p256dh="k", auth="a"
    )


# --- Upload and retention ---------------------------------------------------------------


def test_without_a_remote_rclone_is_never_called(dump, rclone, settings, waits):
    settings.BACKUP_REMOTE = ""
    run = backup.backup_database()
    assert run.remote_status == BackupRun.Result.SKIPPED
    assert run.local_status == BackupRun.Result.OK and run.size == 105
    assert (Path(settings.BACKUPS_DIR) / run.file_name).exists()
    assert rclone.calls() == []


def test_while_the_switch_is_off_only_local_copies_are_made(dump, rclone, settings, waits):
    # Destination and token already set, upload not turned on yet.
    settings.BACKUP_REMOTE_ENABLED = False
    run = backup.backup_database()
    assert run.remote_status == BackupRun.Result.SKIPPED and run.remote == ""
    assert (Path(settings.BACKUPS_DIR) / run.file_name).exists()
    assert rclone.calls() == [] and rclone.files() == []
    with pytest.raises(CommandError, match="BACKUP_REMOTE_ENABLED"):
        call_command("backup_db", "--remote-only")


def test_the_connection_can_be_tested_before_turning_the_switch_on(rclone, settings, capsys):
    settings.BACKUP_REMOTE_ENABLED = False
    call_command("backup_remote_check")
    assert "Conexión correcta: 0 copias" in capsys.readouterr().out


def test_upload_keeps_the_two_newest_and_leaves_other_files(dump, rclone, waits):
    rclone.put(
        "phototag-20261101-030000.dump",
        "phototag-20261102-030000.dump",
        "phototag-20261103-030000.dump",
        "notes.txt",
        "phototag-manual.dump",
    )
    run = backup.backup_database()

    assert run.remote_status == BackupRun.Result.OK and run.attempts == 1
    assert run.remote == REMOTE and run.remote_count == 2
    assert run.remote_deleted == ["phototag-20261101-030000.dump", "phototag-20261102-030000.dump"]
    assert rclone.files() == sorted(
        [run.file_name, "phototag-20261103-030000.dump", "notes.txt", "phototag-manual.dump"]
    )
    assert (rclone.folder / run.file_name).stat().st_size == run.size
    assert rclone.calls()[:2] == ["copyto", "lsjson"]
    assert waits == []


def test_with_fewer_than_two_copies_nothing_is_deleted(dump, rclone, waits):
    run = backup.backup_database()
    assert rclone.files() == [run.file_name]
    assert "deletefile" not in rclone.calls()
    assert run.remote_deleted == [] and run.remote_count == 1


def test_a_failed_upload_deletes_nothing_retries_once_and_keeps_the_local_dump(
    dump, rclone, waits, settings
):
    rclone.put("phototag-20261101-030000.dump", "phototag-20261102-030000.dump")
    rclone.mode("fail")
    run = backup.backup_database()

    assert run.remote_status == BackupRun.Result.FAILED and run.attempts == 2
    assert waits == [remote_backup.RETRY_DELAY_SECONDS]
    assert rclone.calls().count("copyto") == 2 and "deletefile" not in rclone.calls()
    assert rclone.files() == ["phototag-20261101-030000.dump", "phototag-20261102-030000.dump"]
    assert (Path(settings.BACKUPS_DIR) / run.file_name).exists()
    assert "Error 500" in run.error
    entry = AuditLog.objects.get(action="backup.remote_failed")
    assert entry.user is None and entry.target_id == str(run.pk)


def test_the_retry_can_save_the_night(dump, rclone, waits):
    rclone.mode("fail-once")
    run = backup.backup_database()
    assert run.remote_status == BackupRun.Result.OK and run.attempts == 2
    assert rclone.files() == [run.file_name]


def test_a_different_size_counts_as_a_failure(dump, rclone, waits):
    rclone.put("phototag-20261101-030000.dump", "phototag-20261102-030000.dump")
    rclone.mode("short")
    run = backup.backup_database()
    assert run.remote_status == BackupRun.Result.FAILED
    assert "size mismatch" in run.error
    assert "deletefile" not in rclone.calls()


def test_a_failed_cleanup_keeps_the_new_copy_as_good(dump, rclone, waits):
    rclone.put(*[f"phototag-2026110{day}-030000.dump" for day in (1, 2, 3)])
    rclone.mode("fail-delete")
    run = backup.backup_database()
    assert run.remote_status == BackupRun.Result.OK
    assert run.error.startswith("retention:")


def test_secrets_never_reach_the_errors_or_the_logs(dump, rclone, waits, caplog):
    caplog.set_level(logging.DEBUG)
    for mode in ("fail", "revoked"):
        rclone.mode(mode)
        run = backup.backup_database()
        assert run.remote_status == BackupRun.Result.FAILED
        details = json.dumps(list(AuditLog.objects.values_list("details", flat=True)))
        for secret in (SECRET, REFRESH, TOKEN):
            assert secret not in run.error
            assert secret not in caplog.text
            assert secret not in details


def test_a_failed_dump_is_recorded_and_raised(monkeypatch, rclone, data_dirs, waits):
    monkeypatch.setattr(backup, "is_postgres", lambda: True)

    def broken(target):
        raise OSError("disk full")

    monkeypatch.setattr(backup, "_dump", broken)
    with pytest.raises(OSError):
        backup.backup_database()
    run = BackupRun.objects.get()
    assert run.local_status == BackupRun.Result.FAILED and "disk full" in run.error
    assert rclone.calls() == []


def test_only_the_last_sixty_runs_are_kept(dump, settings, waits):
    settings.BACKUP_REMOTE = ""
    BackupRun.objects.bulk_create(BackupRun(file_name=f"old-{i}") for i in range(BackupRun.KEEP))
    backup.backup_database()
    assert BackupRun.objects.count() == BackupRun.KEEP
    assert not BackupRun.objects.filter(file_name="old-0").exists()


# --- Alert to the superadmins -----------------------------------------------------------


def failed_run(when):
    return BackupRun.objects.create(
        created_at=when, file_name="x", remote_status=BackupRun.Result.FAILED, error="boom"
    )


def test_a_failure_alerts_the_superadmins_after_the_quiet_hours_once_a_day(
    sent, superadmin, admin_user
):
    subscribe(superadmin)
    subscribe(admin_user)
    run = failed_run(NIGHT)

    assert remote_backup.send_failure_alert(NIGHT) == 0  # 03:30: quiet hours
    assert sent == []
    assert remote_backup.send_failure_alert(MORNING) == 1  # 10:00
    assert sent == [
        {
            "kind": "backup",
            "title": "🛟 Copia de seguridad",
            "body": "La copia de seguridad externa ha fallado",
            "url": reverse("admin_archive"),
            "tag": "backup",
        }
    ]
    run.refresh_from_db()
    assert run.alerted_at == MORNING
    assert remote_backup.send_failure_alert(MORNING + datetime.timedelta(hours=1)) == 0

    failed_run(MORNING + datetime.timedelta(hours=2))  # failed again the same day
    assert remote_backup.send_failure_alert(MORNING + datetime.timedelta(hours=3)) == 0
    failed_run(MORNING + datetime.timedelta(hours=20))
    assert remote_backup.send_failure_alert(MORNING + datetime.timedelta(hours=25)) == 1
    assert len(sent) == 2


def test_no_alert_once_a_later_copy_worked(sent, superadmin):
    subscribe(superadmin)
    failed_run(NIGHT)
    BackupRun.objects.create(created_at=NIGHT + datetime.timedelta(minutes=5), file_name="y")
    BackupRun.objects.filter(file_name="y").update(remote_status=BackupRun.Result.OK)
    assert remote_backup.send_failure_alert(MORNING) == 0
    assert sent == []


# --- Commands ---------------------------------------------------------------------------


def test_remote_check_reports_the_copies(rclone, capsys):
    rclone.put("phototag-20261101-030000.dump", "notes.txt")
    call_command("backup_remote_check")
    assert "Conexión correcta: 1 copia en gdrive:PhotoTag/backups" in capsys.readouterr().out
    assert rclone.calls() == ["copyto", "cat", "deletefile", "lsf"]
    assert ".phototag-check" not in rclone.files()


@pytest.mark.parametrize(
    ("mode", "message"),
    [
        ("revoked", "El token de Google ha caducado o se ha revocado"),
        ("offline", "Sin conexión con el destino"),
    ],
)
def test_remote_check_explains_the_errors(rclone, mode, message):
    rclone.mode(mode)
    with pytest.raises(CommandError, match=message):
        call_command("backup_remote_check")


def test_remote_check_without_configuration(rclone, settings, monkeypatch):
    settings.BACKUP_REMOTE = ""
    with pytest.raises(CommandError, match="BACKUP_REMOTE está vacía"):
        call_command("backup_remote_check")
    settings.BACKUP_REMOTE = "other:backups"  # no RCLONE_CONFIG_OTHER_* variables
    with pytest.raises(CommandError, match="no está configurado"):
        call_command("backup_remote_check")


def test_backup_db_remote_only_uploads_the_newest_local_dump(rclone, data_dirs, settings, waits):
    directory = Path(settings.BACKUPS_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    for name in ("phototag-20261101-030000.dump", "phototag-20261102-030000.dump"):
        (directory / name).write_bytes(b"dump " + name.encode())
    call_command("backup_db", "--remote-only")
    assert rclone.files() == ["phototag-20261102-030000.dump"]
    run = BackupRun.objects.get()
    assert run.trigger == BackupRun.Trigger.COMMAND and run.remote_status == BackupRun.Result.OK


def test_backup_db_makes_and_uploads_a_dump(dump, rclone, waits, capsys):
    call_command("backup_db")
    run = BackupRun.objects.get()
    assert run.trigger == BackupRun.Trigger.COMMAND
    assert rclone.files() == [run.file_name]
    assert "subida a gdrive:PhotoTag/backups" in capsys.readouterr().out


# --- «Archivo y copias» page ------------------------------------------------------------


def home(client):
    return client.get(reverse("admin_archive")).content.decode()


def test_card_shows_the_last_copies(client, superadmin):
    now = timezone.now()
    BackupRun.objects.create(
        created_at=now - datetime.timedelta(hours=3),
        file_name="a",
        size=2048,
        remote=REMOTE,
        remote_count=2,
        remote_status=BackupRun.Result.OK,
    )
    client.force_login(superadmin)
    content = home(client)
    assert "Archivo y copias" in content and "Copia de la base de datos" in content
    assert "2 copias en gdrive:PhotoTag/backups" in content
    assert "ha fallado" not in content and "Hacer copia ahora" in content
    assert "Comprobar conexión" in content


def test_only_the_superadmin_sees_the_card(client, admin_user):
    client.force_login(admin_user)
    assert "Archivo y copias" not in client.get(reverse("admin_home")).content.decode()
    assert client.get(reverse("admin_archive")).status_code == 403
    assert client.get(reverse("backup_card")).status_code == 403
    assert client.post(reverse("backup_check")).status_code == 403


def test_card_warns_about_a_failure_or_an_old_copy(client, superadmin):
    now = timezone.now()
    BackupRun.objects.create(
        created_at=now - datetime.timedelta(hours=50),
        file_name="a",
        remote=REMOTE,
        remote_count=2,
        remote_status=BackupRun.Result.OK,
    )
    client.force_login(superadmin)
    assert "La última copia externa es de hace 2" in home(client)
    BackupRun.objects.create(
        file_name="b", remote=REMOTE, remote_status=BackupRun.Result.FAILED, error="dial tcp"
    )
    content = home(client)
    assert "La última copia externa ha fallado" in content and "Sin conexión" in content


def test_card_without_a_remote(client, superadmin):
    BackupRun.objects.create(file_name="a", remote_status=BackupRun.Result.SKIPPED)
    client.force_login(superadmin)
    assert "Copia externa desactivada" in home(client)


def test_only_the_superadmin_can_ask_for_a_backup(client, admin_user, superadmin):
    client.force_login(admin_user)
    assert client.post(reverse("backup_now")).status_code == 403
    client.force_login(superadmin)
    assert "Hacer copia ahora" in home(client)
    assert client.post(reverse("backup_now")).status_code == 302
    client.post(reverse("backup_now"))  # not queued twice
    queued = BackupRequest.objects.get()
    assert queued.kind == BackupRequest.Kind.BACKUP and queued.requested_by == superadmin
    assert AuditLog.objects.filter(action="backup.manual").count() == 1
    assert 'hx-trigger="every 3s"' in home(client)


def test_the_worker_runs_the_requests(client, superadmin, dump, rclone, waits):
    client.force_login(superadmin)
    client.post(reverse("backup_check"))
    client.post(reverse("backup_now"))

    check = remote_backup.run_pending_requests()
    assert check.kind == BackupRequest.Kind.CHECK and check.status == BackupRequest.Status.DONE
    assert check.message.startswith("Conexión correcta")
    manual = remote_backup.run_pending_requests()
    assert manual.status == BackupRequest.Status.DONE
    assert BackupRun.objects.get().trigger == BackupRun.Trigger.MANUAL
    assert remote_backup.run_pending_requests() is None

    content = client.get(reverse("backup_card")).content.decode()
    assert "Conexión correcta" in content and 'hx-trigger="every 3s"' not in content


def test_a_failed_check_is_shown(client, superadmin, rclone):
    rclone.mode("revoked")
    client.force_login(superadmin)
    client.post(reverse("backup_check"))
    assert remote_backup.run_pending_requests().status == BackupRequest.Status.FAILED
    assert "token de Google ha caducado" in home(client)
