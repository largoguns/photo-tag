"""The origin stored when a scan is processed, and the camera safeguard for files uploaded
as scans (fix-photo-origin-detection.md, 1 and 4)."""

import os
import time

import cv2
import pytest

from catalog.models import Upload
from catalog.services import photo_origin
from scanner.services import pipeline
from tests.catalog.test_scan_origin import jpeg
from tests.conftest import FOUR_PHOTOS, make_user, synthetic_scan

pytestmark = pytest.mark.image


def queue(settings, data, kind, name="upload-x.jpg"):
    """A web upload of `data` in the inbox, as uploads.save_upload leaves it."""
    path = settings.SCANS_INBOX_DIR / name
    path.write_bytes(data)
    old = time.time() - 60
    os.utime(path, (old, old))
    return Upload.objects.create(
        user=make_user("uploader"),
        original_name="boats.jpg",
        stored_name=name,
        kind=kind,
        sha256=pipeline.sha256_of(data),
        size=len(data),
    )


def test_a_camera_file_uploaded_as_a_scan_is_a_single_photo_with_its_notice(
    db, data_dirs, settings
):
    upload = queue(settings, jpeg((1600, 900), make="DJI", model="FC3582"), Upload.Kind.SCAN)
    (scan,) = pipeline.process_inbox()
    upload.refresh_from_db()
    assert (scan.origin, scan.origin_reason) == ("single", "exif:DJI FC3582")
    assert upload.kind == Upload.Kind.SINGLE and upload.notice == "camera_single"
    assert scan.photos.count() == 1  # whole, not cropped
    assert "viene de una cámara" in str(upload.notice_text())


def test_a_small_file_with_no_exif_uploaded_as_a_scan_is_a_single_photo(db, data_dirs, settings):
    """Rule 4b: 1200 × 1600 with no EXIF, as WhatsApp or a browser leaves it."""
    upload = queue(settings, jpeg((1200, 1600)), Upload.Kind.SCAN)
    (scan,) = pipeline.process_inbox()
    upload.refresh_from_db()
    assert (scan.origin, scan.origin_reason) == ("single", "size:1200x1600")
    assert upload.kind == Upload.Kind.SINGLE and upload.notice == "small_single"
    assert "demasiado pequeña" in str(upload.notice_text())


def test_a_camera_file_with_the_shape_of_a_page_is_still_cropped(db, data_dirs, settings):
    page = jpeg((2480, 3508), make="Canon", model="CanoScan")  # an A4 page from a camera
    upload = queue(settings, page, Upload.Kind.SCAN)
    (scan,) = pipeline.process_inbox()
    upload.refresh_from_db()
    assert upload.kind == Upload.Kind.SCAN and not upload.notice
    assert scan.origin == "single"  # rule 3: it has a camera EXIF


def test_a_scan_with_no_exif_and_the_scanner_folder_are_scans(db, data_dirs, settings):
    ok, data = cv2.imencode(".png", synthetic_scan(FOUR_PHOTOS))
    queue(settings, data.tobytes(), Upload.Kind.SCAN, name="upload-y.png")
    (uploaded,) = pipeline.process_inbox()
    assert (uploaded.origin, uploaded.origin_reason) == ("scan", "kind:scan")
    cv2.imwrite(str(settings.SCANS_INBOX_DIR / "scan02.png"), synthetic_scan(FOUR_PHOTOS, seed=3))
    old = time.time() - 60
    os.utime(settings.SCANS_INBOX_DIR / "scan02.png", (old, old))
    (folder,) = pipeline.process_inbox()
    assert (folder.origin, folder.origin_reason) == ("scan", "scanner")


def test_reprocessing_keeps_a_manual_origin(db, data_dirs, settings, admin_user):
    queue(settings, jpeg((1600, 900), make="DJI", model="FC3582"), Upload.Kind.SINGLE)
    (scan,) = pipeline.process_inbox()
    photo_origin.set_manual(admin_user, scan, "scan")
    pipeline.reprocess(scan)
    scan.refresh_from_db()
    assert (scan.origin, scan.origin_reason) == ("scan", "manual")
