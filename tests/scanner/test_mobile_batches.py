"""Batches of phone shots (docs/spec/mobile-scan.md): the upload view, the worker's fusion
into the inbox, the normal processing afterwards, the review reasons and the purge."""

import os
import time
from datetime import timedelta
from pathlib import Path

import cv2
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditLog
from catalog.models import MobileScanBatch, Scan, Upload
from gamification.models import ScoreEvent
from scanner.services import faces, mobile_batches, mobile_scan, pipeline
from tests.scanner import mobile_synthetic as ms

pytestmark = [pytest.mark.django_db, pytest.mark.image]


@pytest.fixture(autouse=True)
def no_faces(monkeypatch):
    monkeypatch.setattr(faces, "detect_faces", lambda image, model, threshold: [])


@pytest.fixture(scope="module")
def shot_bytes():
    _print_img, shots = ms.batch()
    quality = [cv2.IMWRITE_JPEG_QUALITY, 92]
    return [cv2.imencode(".jpg", shot, quality)[1].tobytes() for shot in shots]


def files(datas):
    return [
        SimpleUploadedFile(f"toma-{i}.jpg", data, content_type="image/jpeg")
        for i, data in enumerate(datas)
    ]


def settle_inbox(settings):
    old = time.time() - 60
    for path in Path(settings.SCANS_INBOX_DIR).iterdir():
        os.utime(path, (old, old))


def post(client, datas, kind="mobile_single"):
    return client.post(reverse("upload_mobile"), {"kind": kind, "shots": files(datas)})


def test_the_capture_screen_needs_a_session(client, db):
    response = client.get(reverse("upload_mobile"))
    assert response.status_code == 302 and response.url.startswith(reverse("login"))


def test_the_capture_screen_renders(client, alice, data_dirs):
    client.force_login(alice)
    content = client.get(reverse("upload_mobile")).content.decode()
    assert "data-mobile-scan" in content and "mobile-scan-texts" in content
    assert 'capture="environment"' in content


def test_the_upload_page_offers_it(client, alice, data_dirs):
    client.force_login(alice)
    content = client.get(reverse("upload")).content.decode()
    assert reverse("upload_mobile") in content
    # The phone's kinds are not offered as normal uploads.
    assert 'value="mobile_single"' not in content


def test_a_batch_is_received(client, alice, data_dirs, settings, shot_bytes):
    client.force_login(alice)
    response = post(client, shot_bytes)
    assert response.status_code == 200 and response.json()["ok"] is True
    batch = MobileScanBatch.objects.get()
    assert batch.user == alice and batch.shots_received == 5
    assert batch.upload.kind == Upload.Kind.MOBILE_SINGLE
    assert batch.upload.status == Upload.Status.PENDING
    folder = Path(batch.shots_path)
    assert folder.parent == Path(settings.MOBILE_INCOMING_DIR)
    assert sorted(p.name for p in folder.iterdir()) == [f"shot-{i}.jpg" for i in range(1, 6)]
    assert not list(Path(settings.SCANS_INBOX_DIR).iterdir())  # the worker fuses them first
    assert AuditLog.objects.filter(action="upload.mobile").exists()


@pytest.mark.parametrize("count", [2, 6])
def test_three_to_five_shots(client, alice, data_dirs, shot_bytes, count):
    client.force_login(alice)
    datas = (shot_bytes * 2)[:count]
    response = post(client, datas)
    assert response.status_code == 400 and response.json()["ok"] is False
    assert not MobileScanBatch.objects.exists()


def test_only_jpeg_or_png(client, alice, data_dirs, shot_bytes):
    client.force_login(alice)
    response = post(client, [*shot_bytes[:2], b"GIF89a not really"])
    assert response.status_code == 400
    assert not Upload.objects.exists()


def test_too_big_shots_are_refused(client, alice, data_dirs, settings, shot_bytes):
    settings.UPLOAD_MAX_MB = 0
    client.force_login(alice)
    assert post(client, shot_bytes[:3]).status_code == 400


def test_a_wrong_kind_is_refused(client, alice, data_dirs, shot_bytes):
    client.force_login(alice)
    assert post(client, shot_bytes[:3], kind="single").status_code == 400


def test_the_same_batch_twice_is_received_once(client, alice, data_dirs, shot_bytes):
    client.force_login(alice)
    post(client, shot_bytes[:3])
    again = post(client, shot_bytes[:3])
    # A retry after a lost answer: fine for the phone's queue, but nothing new.
    assert again.status_code == 200 and again.json()["duplicate"] is True
    assert MobileScanBatch.objects.count() == 1 and Upload.objects.count() == 1


def test_the_worker_fuses_and_the_pipeline_processes(
    client, alice, data_dirs, settings, shot_bytes
):
    client.force_login(alice)
    post(client, shot_bytes)
    batch = mobile_batches.run_next()

    assert batch.status == MobileScanBatch.Status.FUSED and batch.shots_used == 5
    assert Path(batch.shots_path) == Path(settings.MOBILE_SHOTS_DIR) / batch.sha256
    assert len(mobile_batches.shot_files(batch)) == 5
    upload = Upload.objects.get()
    inbox = Path(settings.SCANS_INBOX_DIR) / upload.stored_name
    assert inbox.is_file() and pipeline.sha256_of(inbox.read_bytes()) == upload.sha256

    settle_inbox(settings)
    scan = pipeline.process_inbox()[0]
    upload.refresh_from_db()
    assert upload.status == Upload.Status.PROCESSED and upload.scan == scan
    assert scan.source == "mobile" and scan.shots == 5
    photo = scan.photos.get()  # a loose print: the whole image is the photo
    assert (photo.width, photo.height) == (scan.width, scan.height)
    assert not scan.needs_review
    # 5 points per photo, like any upload.
    assert sum(ScoreEvent.objects.filter(user=alice).values_list("points", flat=True)) == 5


def test_the_origin_panel_says_it(client, admin_user, data_dirs, settings, shot_bytes):
    client.force_login(admin_user)
    post(client, shot_bytes)
    mobile_batches.run_next()
    settle_inbox(settings)
    photo = pipeline.process_inbox()[0].photos.get()
    content = client.get(reverse("photo_detail", args=[photo.pk])).content.decode()
    assert "Escaneada con el móvil · 5 tomas" in content


def test_no_edges_fails_with_its_advice(
    client, alice, data_dirs, settings, monkeypatch, shot_bytes
):
    client.force_login(alice)
    post(client, shot_bytes[:3])

    def no_edges(*args, **kwargs):
        raise mobile_scan.MobileScanError(mobile_scan.NO_EDGES)

    monkeypatch.setattr(mobile_scan, "fuse_files", no_edges)
    batch = mobile_batches.run_next()
    assert batch.status == MobileScanBatch.Status.FAILED and batch.error == mobile_scan.NO_EDGES
    assert Upload.objects.get().status == Upload.Status.FAILED
    content = client.get(reverse("upload")).content.decode()
    assert "Ponla sobre una superficie oscura" in content


def test_glare_left_goes_to_review(client, alice, data_dirs, settings, monkeypatch, shot_bytes):
    client.force_login(alice)
    post(client, shot_bytes[:3])
    original = mobile_scan.fuse_files

    def glary(paths, kind):
        result = original(paths, kind)
        result.glare_percent = 14.0
        result.warnings = [mobile_scan.GLARE_LEFT]
        return result

    monkeypatch.setattr(mobile_scan, "fuse_files", glary)
    mobile_batches.run_next()
    settle_inbox(settings)
    scan = pipeline.process_inbox()[0]
    assert scan.needs_review
    assert {"code": "mobile_glare", "percent": 14} in scan.review_reasons
    content = client.get(reverse("upload")).content.decode()
    assert "Prueba con la luz de lado" in content


def test_an_album_page_is_split(client, alice, data_dirs, settings, monkeypatch, shot_bytes):
    page, _slots = ms.album_page(3, "colour")
    monkeypatch.setattr(
        mobile_scan,
        "fuse_files",
        lambda paths, kind: mobile_scan.Result(image=page, shots_used=3),
    )
    client.force_login(alice)
    post(client, shot_bytes[:3], kind="mobile_page")
    mobile_batches.run_next()
    settle_inbox(settings)
    scan = pipeline.process_inbox()[0]
    assert scan.photos.count() == 3 and not scan.needs_review


def test_a_page_without_photos_is_kept_whole_for_review(
    client, alice, data_dirs, settings, monkeypatch, shot_bytes
):
    page, _slots = ms.album_page(0, "black")
    monkeypatch.setattr(
        mobile_scan,
        "fuse_files",
        lambda paths, kind: mobile_scan.Result(image=page, shots_used=3),
    )
    client.force_login(alice)
    post(client, shot_bytes[:3], kind="mobile_page")
    mobile_batches.run_next()
    settle_inbox(settings)
    scan = pipeline.process_inbox()[0]
    assert scan.photos.count() == 1 and scan.needs_review
    assert scan.review_reasons == [{"code": "mobile_unsplit"}]


def test_shots_are_purged_after_the_days(client, alice, data_dirs, settings, shot_bytes):
    client.force_login(alice)
    post(client, shot_bytes[:3])
    batch = mobile_batches.run_next()
    settle_inbox(settings)
    scan = pipeline.process_inbox()[0]
    folder = Path(batch.shots_path)

    assert mobile_batches.purge_shots() == 0  # still within the days
    later = timezone.now() + timedelta(days=settings.MOBILE_SCAN_KEEP_SHOTS_DAYS + 1)
    assert mobile_batches.purge_shots(now=later) == 1

    batch.refresh_from_db()
    assert not folder.exists() and batch.shots_path == "" and batch.shots_deleted_at
    # The fused image, the scan's original, stays.
    assert (Path(settings.SCANS_PROCESSED_DIR) / scan.file_name).is_file()


def test_reprocessing_fuses_the_kept_shots_again(
    client, alice, data_dirs, settings, monkeypatch, shot_bytes
):
    client.force_login(alice)
    post(client, shot_bytes[:3])
    mobile_batches.run_next()
    settle_inbox(settings)
    scan = pipeline.process_inbox()[0]
    calls = []
    original = mobile_scan.fuse_files

    def counted(paths, kind):
        calls.append(len(paths))
        return original(paths, kind)

    monkeypatch.setattr(mobile_scan, "fuse_files", counted)

    pipeline.reprocess(scan)
    assert calls == [3]
    assert scan.photos.count() == 1

    later = timezone.now() + timedelta(days=settings.MOBILE_SCAN_KEEP_SHOTS_DAYS + 1)
    mobile_batches.purge_shots(now=later)
    pipeline.reprocess(Scan.objects.get(pk=scan.pk))  # with the fused image only
    assert calls == [3]


def test_an_interrupted_batch_is_taken_up_again(client, alice, data_dirs, shot_bytes):
    client.force_login(alice)
    post(client, shot_bytes[:3])
    MobileScanBatch.objects.update(status=MobileScanBatch.Status.RUNNING)
    assert mobile_batches.recover() == 1
    assert mobile_batches.run_next().status == MobileScanBatch.Status.FUSED


def test_my_uploads_show_the_batches(client, alice, data_dirs, shot_bytes):
    client.force_login(alice)
    post(client, shot_bytes[:3], kind="mobile_page")
    content = client.get(reverse("upload")).content.decode()
    assert "Página de álbum con el móvil" in content and "3 tomas" in content
    assert "Recibida" in content


def test_failed_batches_can_be_retried(client, alice, data_dirs, monkeypatch, shot_bytes):
    from django.core.management import call_command

    client.force_login(alice)
    post(client, shot_bytes[:3])
    original = mobile_scan.fuse_files

    def no_edges(*args, **kwargs):
        raise mobile_scan.MobileScanError(mobile_scan.NO_EDGES)

    monkeypatch.setattr(mobile_scan, "fuse_files", no_edges)
    assert mobile_batches.run_next().status == MobileScanBatch.Status.FAILED

    monkeypatch.setattr(mobile_scan, "fuse_files", original)
    call_command("retry_mobile_scans")
    assert Upload.objects.get().status == Upload.Status.PENDING
    assert mobile_batches.run_next().status == MobileScanBatch.Status.FUSED
