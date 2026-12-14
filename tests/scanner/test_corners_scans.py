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


def test_a_lid_scan_with_rounded_prints_is_only_measured_never_filled(settings):
    """fix-corners-on-demand-checkbox.md, 3: the corners are information, not action."""
    processed, reasons = pipeline.analyse(rounded_scan())
    assert len(processed) == 2
    for item in processed:
        assert item.corners["rounded"] == 4
        assert not item.corners["filled_with"]
        assert lid_in_corners(item.crop.image, cropping.lid_reference(rounded_scan())) > 100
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


def fill_on_demand(photo, user):
    """«Rellenar con IA», applied by the worker."""
    recrop.request_corners_mode(user, photo, "fill")
    assert recrop.apply_pending_crops() == 1
    photo.refresh_from_db()
    return photo


@pytest.fixture
def filled_photo(rounded_photo, admin_user):
    return fill_on_demand(rounded_photo, admin_user)


def test_a_new_scan_is_kept_with_its_corners_as_information(rounded_photo):
    assert rounded_photo.corners["rounded"] == 4 and rounded_photo.corners["radius"]
    assert rounded_photo.corners_mode == Photo.CornersMode.KEEP
    assert not rounded_photo.corners["filled_with"]
    stored = cv2.imread(str(images.photo_path(rounded_photo.file_name)))
    assert lid_in_corners(stored, cropping.lid_reference(rounded_scan())) > 100


def test_filling_on_demand_fills_and_reprocessing_keeps_it(filled_photo):
    assert filled_photo.corners_mode == "fill" and filled_photo.corners["filled_with"] == "lama"
    stored = cv2.imread(str(images.photo_path(filled_photo.file_name)))
    assert lid_in_corners(stored, cropping.lid_reference(rounded_scan())) < 20
    Photo.objects.filter(pk=filled_photo.pk).update(crop_manual=False)
    pipeline.reprocess(filled_photo.scan)
    filled_photo.refresh_from_db()
    assert filled_photo.corners_mode == "fill" and filled_photo.corners["filled_with"] == "lama"
    other = filled_photo.scan.photos.exclude(pk=filled_photo.pk).get()
    assert other.corners_mode == "keep" and not other.corners["filled_with"]


# ---------------------------------------------------------------------------
# «Volver a recortar» and the mode
# ---------------------------------------------------------------------------


def whole_box(photo):
    return (0, 0, photo.width, photo.height), photo.crop_rect["angle"]


def post_crop(client, photo, **extra):
    box, angle = whole_box(photo)
    data = dict(zip(("x0", "y0", "x1", "y1"), box, strict=True))
    return client.post(reverse("crop_photo", args=[photo.pk]), {**data, "angle": angle, **extra})


def test_the_crop_editor_always_has_the_checkbox_unticked(client, rounded_photo, admin_user):
    """fix-corners-on-demand-checkbox.md, 1: rendered visible, without any JS."""
    client.force_login(admin_user)
    html = client.get(reverse("crop_photo", args=[rounded_photo.pk])).content.decode()
    tag = html[html.index('name="corners"') - 30 : html.index("Rellenar esquinas redondeadas")]
    assert 'type="checkbox"' in tag and "checked" not in tag
    block = html[html.index('class="crop-corners') : html.index('name="corners"')]
    assert "hidden" not in block
    assert "corners-preview" not in html and 'name="corners_mode"' not in html


def test_the_checkbox_is_ticked_only_when_filled(client, filled_photo, admin_user):
    client.force_login(admin_user)
    html = client.get(reverse("crop_photo", args=[filled_photo.pk])).content.decode()
    tag = html[html.index('name="corners"') : html.index("Rellenar esquinas redondeadas")]
    assert "checked" in tag


def test_without_the_checkbox_the_photo_is_exactly_the_box(client, filled_photo, admin_user):
    """Unticked → keep: the fill is undone by cutting again from the scan."""
    client.force_login(admin_user)
    width, height = filled_photo.width, filled_photo.height
    post_crop(client, filled_photo)
    assert recrop.apply_pending_crops() == 1
    filled_photo.refresh_from_db()
    assert filled_photo.corners_mode == "keep"
    assert abs(filled_photo.width - width) <= 1 and abs(filled_photo.height - height) <= 1
    assert filled_photo.corners["rounded"] == 4 and not filled_photo.corners["filled_with"]
    assert "full_rect" not in filled_photo.corners


def test_with_the_checkbox_the_rounded_corners_are_filled(client, rounded_photo, admin_user):
    client.force_login(admin_user)
    response = post_crop(client, rounded_photo, corners="fill")
    assert response.status_code == 302
    rounded_photo.refresh_from_db()
    assert rounded_photo.corners_mode == "fill"
    assert recrop.apply_pending_crops() == 1
    rounded_photo.refresh_from_db()
    assert rounded_photo.corners["filled_with"] == "lama"


def test_old_values_are_not_crop_any_more(client, rounded_photo, admin_user):
    client.force_login(admin_user)
    post_crop(client, rounded_photo, corners_mode="crop", corners="crop")
    rounded_photo.refresh_from_db()
    assert rounded_photo.corners_mode == "keep"
    recrop.apply_pending_crops()
    url = reverse("photo_corners_mode", args=[rounded_photo.pk])
    assert client.post(url, {"mode": "crop"}).status_code == 400


def test_the_chip_offers_filling_and_then_removing_it(client, rounded_photo, admin_user):
    client.force_login(admin_user)
    url = reverse("photo_detail", args=[rounded_photo.pk])
    html = client.get(url, {"edit": "1"}).content.decode()
    assert "Parece que tiene esquinas redondeadas" in html and "Rellenar con IA" in html
    assert "Quitar relleno" not in html and "Recortar las esquinas" not in html
    client.post(reverse("photo_corners_mode", args=[rounded_photo.pk]), {"mode": "fill"})
    rounded_photo.refresh_from_db()
    assert rounded_photo.corners_mode == "fill" and rounded_photo.pending_crop
    recrop.apply_pending_crops()
    html = client.get(url, {"edit": "1"}).content.decode()
    assert "Esquinas rellenadas" in html and "Quitar relleno" in html and "Radio " in html
    assert "Mantén pulsado para ver sin rellenar" in html and "Rellenar con IA" not in html
    client.post(reverse("photo_corners_mode", args=[rounded_photo.pk]), {"mode": "keep"})
    rounded_photo.refresh_from_db()
    assert rounded_photo.corners_mode == "keep" and rounded_photo.pending_crop


def test_the_chip_is_not_for_collaborators(client, rounded_photo):
    client.force_login(make_user("colab_chip"))
    html = client.get(reverse("photo_detail", args=[rounded_photo.pk])).content.decode()
    assert "Parece que tiene esquinas redondeadas" not in html
    url = reverse("photo_corners_mode", args=[rounded_photo.pk])
    assert client.post(url, {"mode": "fill"}).status_code == 403


def test_unfilled_is_made_from_the_scan_for_admins_only(client, filled_photo, admin_user):
    url = reverse("photo_unfilled", args=[filled_photo.pk])
    assert client.get(url).status_code == 302  # login
    client.force_login(make_user("colab"))
    assert client.get(url).status_code == 403
    client.force_login(admin_user)
    response = client.get(url)
    assert response.status_code == 200 and response["Content-Type"] == "image/jpeg"
    unfilled = cv2.imdecode(np.frombuffer(response.content, np.uint8), cv2.IMREAD_COLOR)
    corner = unfilled[:3, :3].astype(int).mean()
    assert corner > 235  # the lid is there again


def test_the_review_queue_shows_the_filled_corners(client, filled_photo, admin_user):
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
    photo = fill_on_demand(scan.photos.order_by("index").first(), None)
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


def test_refill_fills_older_corners_again_without_changing_the_crop(filled_photo):
    photo = as_older(filled_photo)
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


def test_refill_dry_run_changes_nothing(filled_photo):
    photo = as_older(filled_photo)
    stored = images.photo_path(photo.file_name).read_bytes()
    out = StringIO()
    call_command("corners_refill", "--dry-run", stdout=out)
    photo.refresh_from_db()
    assert "Photos with older corners: 1" in out.getvalue()
    assert photo.corners["version"] == 1
    assert images.photo_path(photo.file_name).read_bytes() == stored


def test_refill_only_the_photo_asked_and_not_without_lama(filled_photo, monkeypatch):
    as_older(filled_photo)
    out = StringIO()
    call_command("corners_refill", "--dry-run", "--photo", filled_photo.pk + 999, stdout=out)
    assert "Photos with older corners: 0" in out.getvalue()
    monkeypatch.setattr(corners, "lama_available", lambda: False)
    with pytest.raises(CommandError):
        call_command("corners_refill")


def test_the_debug_sheet_is_written_and_only_admins_see_it(filled_photo, client, settings):
    out = StringIO()
    call_command("corners_debug", filled_photo.pk, stdout=out)
    path = corner_debug.sheet_path(filled_photo.pk)
    sheet = cv2.imread(str(path))
    assert sheet is not None and sheet.shape[1] == 3 * corner_debug.PANEL
    assert "filled_with: lama" in out.getvalue()
    url = reverse("admin_corners_debug", args=[filled_photo.pk])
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
    result = cropping.split_scan(scan, min_area_ratio=0.01, inset=2)
    started = time.monotonic()
    with corners.Filler() as filler:
        treated = [corners.treat(c.raw, 2, result.lid, filler=filler) for c in result.crops]
    seconds = time.monotonic() - started
    for item in treated:
        assert item.corners["filled_with"] == "lama"
        assert lid_in_corners(item.image, result.lid) == 0
    print(f"LaMa: {seconds:.1f} s for {len(treated)} photos (model loaded once)")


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


def test_a_ticked_box_on_square_corners_fills_nothing_and_says_so(client, square_photo, admin_user):
    client.force_login(admin_user)
    response = post_crop(client, square_photo, corners="fill")
    square_photo.refresh_from_db()
    assert square_photo.corners_mode == "keep"
    assert "No se han encontrado esquinas redondeadas: no se ha rellenado nada." in [
        str(m) for m in response.wsgi_request._messages
    ]
    recrop.apply_pending_crops()
    square_photo.refresh_from_db()
    assert square_photo.corners == {"rounded": 0} and square_photo.corners_mode == "keep"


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
