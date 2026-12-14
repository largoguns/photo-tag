"""Rounded corners with real scans (docs/spec/rounded-corners.md): scanning, «Volver a
recortar» and its mode, «Ver sin rellenar», «Recuperar bordes», the nightly fill of
pending corners, `corners_refill` and `corners_debug`. The corners are filled with a
stand-in for LaMa (tests/conftest.py); the last test uses LaMa if the model is there."""

import os
import time
from io import StringIO

import cv2
import numpy as np
import pytest
from django.core.management import CommandError, call_command
from django.urls import reverse

from catalog.models import CornerRecovery, Face, Photo, PhotoVariant
from scanner.services import corner_debug, corner_jobs, corners, cropping, images, pipeline, recrop
from tests.conftest import make_user
from tests.scanner.test_corners import lid_in_corners, print_image, scan_with

pytestmark = pytest.mark.image


# ---------------------------------------------------------------------------
# Scanning
# ---------------------------------------------------------------------------


def rounded_scan(angle=0.0):
    first = print_image(900, 600, 40, seed=1)
    second = print_image(700, 500, 35, seed=2)
    return scan_with([(*first, (200, 200)), (*second, (1300, 1000))], angle=angle)


def test_a_lid_scan_with_two_rounded_prints_gives_two_filled_photos(settings):
    processed, reasons = pipeline.analyse(rounded_scan())
    assert len(processed) == 2
    for item in processed:
        assert item.corners["rounded"] == 4
        assert item.corners["filled_with"] == "lama"
        assert lid_in_corners(item.crop.image, cropping.lid_reference(rounded_scan())) == 0
    assert {"code": "corners_large"} not in reasons


def test_phone_pages_and_single_photos_are_not_changed():
    scan = rounded_scan()
    for item in pipeline.analyse(scan, mobile_page=True)[0]:
        assert item.corners == {}
    (single,) = pipeline.analyse(scan, single=True)[0]
    assert single.corners == {}


@pytest.fixture
def rounded_photo(db, data_dirs, settings):
    path = settings.SCANS_INBOX_DIR / "rounded.png"
    cv2.imwrite(str(path), rounded_scan())
    old = time.time() - 60
    os.utime(path, (old, old))
    (scan,) = pipeline.process_inbox()
    return scan.photos.order_by("index").first()


def test_the_photo_keeps_its_corners_info(rounded_photo):
    assert rounded_photo.corners["rounded"] == 4
    assert rounded_photo.corners_mode == Photo.CornersMode.FILL
    stored = cv2.imread(str(images.photo_path(rounded_photo.file_name)))
    assert lid_in_corners(stored, cropping.lid_reference(rounded_scan())) < 20


# ---------------------------------------------------------------------------
# «Volver a recortar» and the mode
# ---------------------------------------------------------------------------


def whole_box(photo):
    return (0, 0, photo.width, photo.height), photo.crop_rect["angle"]


def test_recrop_in_crop_mode_shrinks_and_keeps_the_whole_print(rounded_photo, admin_user):
    box, angle = whole_box(rounded_photo)
    width = rounded_photo.width
    recrop.request_crop(admin_user, rounded_photo, box, angle, corners_mode="crop")
    assert recrop.apply_pending_crops() == 1
    rounded_photo.refresh_from_db()
    assert rounded_photo.corners_mode == "crop"
    shrink = rounded_photo.corners["shrink"]
    assert all(shrink[side] > 0 for side in ("left", "right", "top", "bottom"))
    assert rounded_photo.corners["full_rect"]["w"] > rounded_photo.crop_rect["w"]
    assert rounded_photo.width == width - shrink["left"] - shrink["right"]
    stored = cv2.imread(str(images.photo_path(rounded_photo.file_name)))
    assert lid_in_corners(stored, cropping.lid_reference(rounded_scan())) == 0


def test_back_to_filling_recovers_the_whole_print(rounded_photo, admin_user):
    box, angle = whole_box(rounded_photo)
    width = rounded_photo.width
    recrop.request_crop(admin_user, rounded_photo, box, angle, corners_mode="crop")
    recrop.apply_pending_crops()
    rounded_photo.refresh_from_db()
    recrop.request_corners_mode(admin_user, rounded_photo, "fill")
    recrop.apply_pending_crops()
    rounded_photo.refresh_from_db()
    assert rounded_photo.corners_mode == "fill"
    assert rounded_photo.width == pytest.approx(width, abs=1)
    assert rounded_photo.corners["filled_with"] == "lama"


def post_crop(client, photo, **extra):
    box, angle = whole_box(photo)
    data = dict(zip(("x0", "y0", "x1", "y1"), box, strict=True))
    return client.post(reverse("crop_photo", args=[photo.pk]), {**data, "angle": angle, **extra})


def test_the_crop_editor_has_the_corners_selector(client, rounded_photo, admin_user):
    client.force_login(admin_user)
    html = client.get(reverse("crop_photo", args=[rounded_photo.pk])).content.decode()
    assert "data-crop-corners" in html and 'name="corners_mode"' in html
    assert 'data-default="fill"' in html  # its current mode, it had rounded corners
    assert reverse("crop_corners_preview", args=[rounded_photo.pk]) in html
    post_crop(client, rounded_photo, corners_mode="keep")
    rounded_photo.refresh_from_db()
    assert rounded_photo.corners_mode == "keep"


@pytest.mark.parametrize(("extra", "mode"), [({"corners": "on"}, "fill"), ({}, "keep")])
def test_an_old_form_with_the_checkbox_still_works(client, rounded_photo, admin_user, extra, mode):
    client.force_login(admin_user)
    post_crop(client, rounded_photo, corners_shown="1", **extra)
    rounded_photo.refresh_from_db()
    assert rounded_photo.corners_mode == mode  # unticked is «Dejar», never «Recortar»


def test_keep_gives_a_photo_the_size_of_the_box(client, rounded_photo, admin_user):
    client.force_login(admin_user)
    width, height = rounded_photo.width, rounded_photo.height
    post_crop(client, rounded_photo, corners_mode="keep")
    assert recrop.apply_pending_crops() == 1
    rounded_photo.refresh_from_db()
    assert abs(rounded_photo.width - width) <= 1 and abs(rounded_photo.height - height) <= 1
    assert rounded_photo.corners["rounded"] == 4 and not rounded_photo.corners["filled_with"]


def test_the_preview_says_what_crop_takes_off_as_the_real_apply(client, rounded_photo, admin_user):
    client.force_login(admin_user)
    box, angle = whole_box(rounded_photo)
    data = dict(zip(("x0", "y0", "x1", "y1"), box, strict=True))
    url = reverse("crop_corners_preview", args=[rounded_photo.pk])
    preview = client.post(url, {**data, "angle": angle}).json()
    assert preview["rounded"] == 4 and not preview["too_much"]
    assert "por las esquinas redondeadas" in preview["text"]
    post_crop(client, rounded_photo, corners_mode="crop")
    recrop.apply_pending_crops()
    rounded_photo.refresh_from_db()
    real = rounded_photo.corners["shrink"]
    for side in ("left", "right", "top", "bottom"):
        assert abs(preview["shrink"][side[0]] - real[side]) <= 2, side
    assert client.post(url, {"x0": "a"}).status_code == 400


def test_the_preview_is_for_admins_only(client, rounded_photo, alice):
    client.force_login(alice)
    url = reverse("crop_corners_preview", args=[rounded_photo.pk])
    response = client.post(url, {"x0": 0, "y0": 0, "x1": 10, "y1": 10, "angle": 0})
    assert response.status_code in (302, 403)


def test_the_mode_switch_and_its_text(client, rounded_photo, admin_user):
    client.force_login(admin_user)
    url = reverse("photo_detail", args=[rounded_photo.pk])
    html = client.get(url, {"edit": "1"}).content.decode()
    assert "Esquinas redondeadas rellenadas" in html and "Radio " in html
    assert "Mantén pulsado para ver sin rellenar" in html
    assert "Recortar las esquinas" in html and "Dejar las esquinas como están" in html
    client.post(reverse("photo_corners_mode", args=[rounded_photo.pk]), {"mode": "crop"})
    rounded_photo.refresh_from_db()
    assert rounded_photo.corners_mode == "crop" and rounded_photo.pending_crop


def test_unfilled_is_made_from_the_scan_for_admins_only(client, rounded_photo, admin_user):
    url = reverse("photo_unfilled", args=[rounded_photo.pk])
    assert client.get(url).status_code == 302  # login
    client.force_login(make_user("colab"))
    assert client.get(url).status_code == 403
    client.force_login(admin_user)
    response = client.get(url)
    assert response.status_code == 200 and response["Content-Type"] == "image/jpeg"
    unfilled = cv2.imdecode(np.frombuffer(response.content, np.uint8), cv2.IMREAD_COLOR)
    corner = unfilled[:3, :3].astype(int).mean()
    assert corner > 235  # the lid is there again


def test_the_review_queue_shows_the_filled_corners(client, rounded_photo, admin_user):
    client.force_login(admin_user)
    html = client.get(reverse("admin_review_queue")).content.decode()
    assert "4 esquinas rellenadas" in html


# ---------------------------------------------------------------------------
# corners_recover
# ---------------------------------------------------------------------------


def cropped_inwards(photo, user, by=60):
    box = (by, by, photo.width - by, photo.height - by)
    recrop.request_crop(user, photo, box, photo.crop_rect["angle"], corners_mode="fill")
    recrop.apply_pending_crops()
    photo.refresh_from_db()
    return photo


def test_only_larger_crops_with_rounded_corners_are_proposed(rounded_photo, admin_user):
    cropped_inwards(rounded_photo, admin_user)
    looked, made = corner_jobs.find_candidates()
    assert (looked, made) == (1, 1)  # the other photo of the scan is already whole
    recovery = CornerRecovery.objects.get()
    assert recovery.photo == rounded_photo and recovery.gain > 0.1
    assert corner_jobs.preview_path(recovery.preview_key).is_file()
    assert corner_jobs.find_candidates() == (0, 0) or not CornerRecovery.objects.filter(
        status="pending"
    ).exclude(pk=recovery.pk)


def test_apply_uses_the_recrop_path(rounded_photo, admin_user, client):
    photo = cropped_inwards(rounded_photo, admin_user)
    face = Face.objects.create(photo=photo, x=200, y=150, w=60, h=60, source=Face.Source.MANUAL)
    corner_jobs.find_candidates()
    recovery = CornerRecovery.objects.get()
    client.force_login(admin_user)
    client.post(reverse("admin_corners"), {"action": "apply", "recovery": recovery.pk})
    assert recrop.apply_pending_crops() == 1
    photo.refresh_from_db()
    face.refresh_from_db()
    assert photo.width > 800 and photo.corners["rounded"] == 4
    assert face.x == pytest.approx(260, abs=4)  # moved with the new crop
    recovery.refresh_from_db()
    assert recovery.status == "applied"


def test_photos_with_versions_are_not_selected_and_ask_first(rounded_photo, admin_user, client):
    photo = cropped_inwards(rounded_photo, admin_user)
    PhotoVariant.objects.create(photo=photo, engine="gemini", image_key="v1.jpg")
    PhotoVariant.objects.create(photo=photo, engine="ai", kind="restored", image_key="v2.jpg")
    corner_jobs.find_candidates()
    recovery = CornerRecovery.objects.get()
    client.force_login(admin_user)
    html = client.get(reverse("admin_corners")).content.decode()
    assert "Tiene 2 versiones (1 de pago): se perderán" in html
    assert "data-has-versions" in html
    response = client.post(
        reverse("admin_corners"), {"action": "apply_selected", "selected": [recovery.pk]}
    )
    assert "Se perderán 2 versiones, 1 de ellas hechas con la IA de pago" in (
        response.content.decode()
    )
    photo.refresh_from_db()
    assert photo.pending_crop is None  # not yet
    client.post(
        reverse("admin_corners"),
        {"action": "apply_selected", "selected": [recovery.pk], "confirmed": "1"},
    )
    photo.refresh_from_db()
    assert photo.pending_crop


def test_discard_changes_nothing(rounded_photo, admin_user, client):
    photo = cropped_inwards(rounded_photo, admin_user)
    corner_jobs.find_candidates()
    recovery = CornerRecovery.objects.get()
    version = photo.image_version
    client.force_login(admin_user)
    client.post(reverse("admin_corners"), {"action": "discard", "recovery": recovery.pk})
    photo.refresh_from_db()
    recovery.refresh_from_db()
    assert recovery.status == "discarded"
    assert photo.image_version == version and photo.pending_crop is None
    assert corner_jobs.find_candidates()[1] == 0  # not proposed again


def test_the_admin_row_only_with_proposals(rounded_photo, admin_user, client):
    client.force_login(admin_user)
    assert "Recuperar bordes" not in client.get(reverse("admin_home")).content.decode()
    cropped_inwards(rounded_photo, admin_user)
    corner_jobs.find_candidates()
    assert "Recuperar bordes" in client.get(reverse("admin_home")).content.decode()


# ---------------------------------------------------------------------------
# Pending corners, filled at night
# ---------------------------------------------------------------------------


@pytest.fixture
def pending_photo(db, data_dirs, settings, monkeypatch):
    monkeypatch.setattr(corners, "lama_available", lambda: False)
    path = settings.SCANS_INBOX_DIR / "rounded.png"
    cv2.imwrite(str(path), rounded_scan())
    old = time.time() - 60
    os.utime(path, (old, old))
    (scan,) = pipeline.process_inbox()
    photo = scan.photos.order_by("index").first()
    monkeypatch.setattr(corners, "lama_available", lambda: True)
    return photo


def test_without_lama_the_photo_waits_with_its_corners_unfilled(pending_photo, client):
    assert pending_photo.corners["filled_with"] == corners.PENDING
    assert pending_photo.corners["pending"] is True
    stored = cv2.imread(str(images.photo_path(pending_photo.file_name)))
    assert lid_in_corners(stored, cropping.lid_reference(rounded_scan())) > 100
    client.force_login(make_user("admin_corners", role="admin"))
    url = reverse("photo_detail", args=[pending_photo.pk])
    html = client.get(url, {"edit": "1"}).content.decode()
    assert "Esquinas pendientes de rellenar: falta el modelo de la IA local" in html


def test_the_nightly_job_fills_the_pending_corners_with_lama(pending_photo):
    version = pending_photo.image_version
    size = (pending_photo.width, pending_photo.height)
    crop = dict(pending_photo.crop_rect)
    assert corner_jobs.refill_pending() >= 1
    pending_photo.refresh_from_db()
    assert pending_photo.corners["filled_with"] == "lama"
    assert "pending" not in pending_photo.corners
    assert pending_photo.image_version == version + 1
    assert (pending_photo.width, pending_photo.height) == size
    assert pending_photo.crop_rect == crop
    stored = cv2.imread(str(images.photo_path(pending_photo.file_name)))
    assert lid_in_corners(stored, cropping.lid_reference(rounded_scan())) < 20


def test_volver_a_rellenar_is_done_by_the_worker_same_crop(pending_photo, client):
    """«Volver a rellenar» from the photo's corners chip (change-photo-notices-chips.md)."""
    from catalog.services import photo_work

    client.force_login(make_user("admin_refill", role="admin"))
    crop, size = dict(pending_photo.crop_rect), (pending_photo.width, pending_photo.height)
    client.post(reverse("photo_corners_refill", args=[pending_photo.pk]))
    pending_photo.refresh_from_db()
    assert photo_work.pending(pending_photo) == photo_work.CORNERS
    assert corner_jobs.apply_pending_refills() == 1
    pending_photo.refresh_from_db()
    assert pending_photo.corners["filled_with"] == "lama"
    assert not photo_work.photo_busy(pending_photo)
    assert pending_photo.crop_rect == crop
    assert (pending_photo.width, pending_photo.height) == size


def test_the_nightly_job_waits_while_lama_is_missing(pending_photo, monkeypatch):
    monkeypatch.setattr(corners, "lama_available", lambda: False)
    assert corner_jobs.refill_pending() == 0
    pending_photo.refresh_from_db()
    assert pending_photo.corners["filled_with"] == corners.PENDING


# ---------------------------------------------------------------------------
# corners_refill and corners_debug
# ---------------------------------------------------------------------------


def as_older(photo):
    Photo.objects.filter(pk=photo.pk).update(corners={**photo.corners, "version": 1})
    photo.refresh_from_db()
    return photo


def test_refill_fills_older_corners_again_without_changing_the_crop(rounded_photo):
    photo = as_older(rounded_photo)
    variant = PhotoVariant.objects.create(photo=photo, engine="test", image_key="v/1.jpg")
    PhotoVariant.objects.create(photo=photo, engine="other", image_key="v/2.jpg")  # listed once
    crop, size, version = dict(photo.crop_rect), (photo.width, photo.height), photo.image_version
    out = StringIO()
    call_command("corners_refill", stdout=out)
    photo.refresh_from_db()
    assert photo.corners["version"] == corners.VERSION
    assert photo.crop_rect == crop and (photo.width, photo.height) == size
    assert photo.image_version == version + 1
    assert PhotoVariant.objects.filter(pk=variant.pk).exists()
    text = out.getvalue()
    assert "Filled again: 1" in text
    assert f"keep their old corners (make them again to update them): {photo.pk}" in text


def test_refill_dry_run_changes_nothing(rounded_photo):
    photo = as_older(rounded_photo)
    stored = images.photo_path(photo.file_name).read_bytes()
    out = StringIO()
    call_command("corners_refill", "--dry-run", stdout=out)
    photo.refresh_from_db()
    assert "Photos with older corners: 1" in out.getvalue()
    assert photo.corners["version"] == 1
    assert images.photo_path(photo.file_name).read_bytes() == stored


def test_refill_only_the_photo_asked_and_not_without_lama(rounded_photo, monkeypatch):
    as_older(rounded_photo)
    out = StringIO()
    call_command("corners_refill", "--dry-run", "--photo", rounded_photo.pk + 999, stdout=out)
    assert "Photos with older corners: 0" in out.getvalue()
    monkeypatch.setattr(corners, "lama_available", lambda: False)
    with pytest.raises(CommandError):
        call_command("corners_refill")


def test_the_debug_sheet_is_written_and_only_admins_see_it(rounded_photo, client, settings):
    out = StringIO()
    call_command("corners_debug", rounded_photo.pk, stdout=out)
    path = corner_debug.sheet_path(rounded_photo.pk)
    sheet = cv2.imread(str(path))
    assert sheet is not None and sheet.shape[1] == 3 * corner_debug.PANEL
    assert "filled_with: lama" in out.getvalue()
    url = reverse("admin_corners_debug", args=[rounded_photo.pk])
    assert client.get(url).status_code == 302  # login first
    client.force_login(make_user("someone"))
    assert client.get(url).status_code == 403
    client.force_login(make_user("admin_debug", role="admin"))
    response = client.get(url)
    assert response.status_code == 200 and response["Content-Type"] == "image/jpeg"
    html = client.get(reverse("admin_corners")).content.decode()
    assert url in html and "Ver diagnóstico" in html
    assert client.get(reverse("admin_corners_debug", args=[999999])).status_code == 404


def test_the_debug_sheet_goes_where_asked(rounded_photo, tmp_path):
    target = tmp_path / "sheet.jpg"
    call_command("corners_debug", rounded_photo.pk, str(target), stdout=StringIO())
    assert cv2.imread(str(target)) is not None


def test_lama_fills_the_corners_of_a_real_scan(monkeypatch):
    """With the real model (skipped without it): no lid left, under a few seconds."""
    from scanner.services import restore_ai

    if not restore_ai.LAMA.available():
        pytest.skip("LaMa is not in REMOTE_MODELS_DIR")
    monkeypatch.setattr(corners, "lama_available", restore_ai.LAMA.available)
    scan = rounded_scan()
    started = time.monotonic()
    processed, _reasons = pipeline.analyse(scan)
    seconds = time.monotonic() - started
    lid = cropping.lid_reference(scan)
    for item in processed:
        assert item.corners["filled_with"] == "lama"
        assert lid_in_corners(item.crop.image, lid) == 0
    print(f"LaMa: {seconds:.1f} s for {len(processed)} photos (model loaded once)")


# ---------------------------------------------------------------------------
# Square corners and the box on the edge (fix-recrop-corner-shrink.md)
# ---------------------------------------------------------------------------


@pytest.fixture
def square_photo(db, data_dirs, settings):
    """The «pool» case: a print with square corners, cropped by the scanner."""
    first = print_image(900, 600, 0, seed=3)
    second = print_image(700, 500, 0, seed=4)
    path = settings.SCANS_INBOX_DIR / "square.png"
    cv2.imwrite(str(path), scan_with([(*first, (200, 200)), (*second, (1300, 1000))]))
    old = time.time() - 60
    os.utime(path, (old, old))
    (scan,) = pipeline.process_inbox()
    return scan.photos.order_by("index").first()


@pytest.mark.parametrize("mode", ["fill", "crop", "keep"])
def test_square_corners_with_the_box_on_the_edge_are_cut_as_the_box(square_photo, admin_user, mode):
    """The box enlarged to the real edge of the print: nothing shrinks it back."""
    photo = square_photo
    assert photo.corners.get("rounded", 0) == 0
    grow = 6  # a few px past the print's edge, into the lid
    box = (-grow, -grow, photo.width + grow, photo.height + grow)
    rect = recrop.new_rect(photo, box, photo.crop_rect["angle"])
    recrop.request_crop(admin_user, photo, box, photo.crop_rect["angle"], corners_mode=mode)
    assert recrop.apply_pending_crops() == 1
    photo.refresh_from_db()
    assert abs(photo.crop_rect["w"] - rect["w"]) <= 1 and abs(photo.crop_rect["h"] - rect["h"]) <= 1
    assert photo.corners == {"rounded": 0}
    assert photo.corners_mode == "keep"  # with square corners the mode is stored as «Dejar»
    assert "shrink" not in photo.corners and "pending" not in photo.corners


def test_unshrink_gives_back_the_whole_box_in_keep_mode(rounded_photo, admin_user):
    box, angle = whole_box(rounded_photo)
    recrop.request_crop(admin_user, rounded_photo, box, angle, corners_mode="crop")
    recrop.apply_pending_crops()
    rounded_photo.refresh_from_db()
    full = rounded_photo.corners["full_rect"]
    out = StringIO()
    call_command("corners_unshrink", "--dry-run", stdout=out)
    assert f"photo {rounded_photo.pk}: would be queued" in out.getvalue()
    rounded_photo.refresh_from_db()
    assert rounded_photo.pending_crop is None
    call_command("corners_unshrink", "--since", "2000-01-01", stdout=StringIO())
    rounded_photo.refresh_from_db()
    assert rounded_photo.corners_mode == "keep" and rounded_photo.pending_crop == full
    recrop.apply_pending_crops()
    rounded_photo.refresh_from_db()
    assert rounded_photo.crop_rect["w"] == full["w"]
    with pytest.raises(CommandError):
        call_command("corners_unshrink", "--since", "ayer")
