"""The photo's notices as icons of the editing toolbar, each with a panel
(change-photo-notices-chips.md): rounded corners, «Cubre la foto N» and «Posible duplicado»,
and «Volver a rellenar» left for the worker."""

import re

import pytest
from django.urls import reverse

from catalog.models import Photo, PhotoVariant
from catalog.services import photo_work
from scanner.services import corners as corners_service

CROP = {"cx": 400, "cy": 300, "w": 800, "h": 600, "angle": 0}
PENDING = {"filled_with": "pending", "pending": True, "version": corners_service.VERSION}
FILLED = {"radius": 110, "rounded": 4, "filled_with": "lama", "version": corners_service.VERSION}


def with_corners(photo, mode=Photo.CornersMode.FILL, **info):
    Photo.objects.filter(pk=photo.pk).update(crop_rect=CROP, corners=info, corners_mode=mode)
    photo.refresh_from_db()
    return photo


def edit_page(client, photo):
    return client.get(reverse("photo_detail", args=[photo.pk]), {"edit": "1"}).content.decode()


def view_page(client, photo):
    return client.get(reverse("photo_detail", args=[photo.pk])).content.decode()


def chip(html, panel="corners-panel"):
    """The toolbar icon's classes and name (its aria-label)."""
    found = re.search(
        rf'class="tool icon-only photo-notice ([^"]*)" id="{panel}-chip" '
        r'[^>]*?aria-label="([^"]*)"',
        html,
    )
    assert found, f"no #{panel}-chip"
    return found.group(1).split(), found.group(2)


@pytest.fixture
def lama(monkeypatch):
    monkeypatch.setattr(corners_service, "lama_available", lambda: True)


# --- The corners chip ------------------------------------------------------------------------


def test_filled_corners_are_a_chip_with_its_panel_and_no_banner(client, photo, admin_user, lama):
    client.force_login(admin_user)
    html = edit_page(client, with_corners(photo, **FILLED))
    assert "photo-corners" not in html
    classes, text = chip(html)
    assert "info" in classes and "Esquinas rellenadas" in text
    assert 'aria-haspopup="dialog"' in html and 'aria-expanded="false"' in html
    assert '<dialog class="sheet photo-chip-panel info" id="corners-panel"' in html
    assert "Esquinas redondeadas rellenadas" in html
    assert "Radio 110 px · rellenadas con la IA del NAS" in html
    assert "Mantén pulsado para ver sin rellenar" in html
    assert "Quitar relleno" in html and "Recortar las esquinas" not in html
    assert 'value="fill"' not in html.split('id="corners-panel"')[1].split("</dialog>")[0]
    assert "Volver a rellenar" not in html  # current detection, filled with LaMa


@pytest.mark.parametrize(
    ("info", "label"),
    [
        ({**FILLED, "large": True}, "Revisa el recorte"),
        ({**FILLED, "face": True}, "Esquina sobre una cara"),
        (PENDING, "Esquinas sin rellenar"),
    ],
)
def test_the_states_that_ask_for_something_are_amber(client, photo, admin_user, lama, info, label):
    client.force_login(admin_user)
    html = edit_page(client, with_corners(photo, **info))
    classes, text = chip(html)
    assert "warn" in classes and label in text


def test_a_face_under_a_corner_is_warned_in_the_panel(client, photo, admin_user, lama):
    client.force_login(admin_user)
    html = edit_page(client, with_corners(photo, **FILLED, face=True))
    assert "Una esquina rellenada toca una cara: revísala" in html


def test_old_cropped_corners_only_offer_filling_them(client, photo, admin_user, lama):
    client.force_login(admin_user)
    shrink = {"left": 12, "right": 0, "top": 12, "bottom": 0}
    html = edit_page(
        client,
        with_corners(photo, Photo.CornersMode.CROP, shrink=shrink, radius=40, rounded=1),
    )
    classes, text = chip(html)
    assert "info" in classes and "Parece que tiene esquinas redondeadas" in text
    assert "Rellenar con IA" in html and "Recortar las esquinas" not in html
    assert "Mantén pulsado para ver sin rellenar" not in html  # nothing filled


def test_nothing_to_say_no_chip(client, photo, admin_user, lama):
    client.force_login(admin_user)
    assert 'id="corners-panel-chip"' not in edit_page(client, with_corners(photo))


@pytest.mark.parametrize("mode", list(Photo.CornersMode))
def test_square_corners_no_chip_whatever_the_mode(client, photo, admin_user, lama, mode):
    client.force_login(admin_user)
    html = edit_page(client, with_corners(photo, mode, rounded=0))
    assert 'id="corners-panel-chip"' not in html


def test_detected_rounded_corners_only_offer_filling_with_ai(client, photo, admin_user, lama):
    """fix-corners-on-demand-checkbox.md, 3: information, with a single action."""
    client.force_login(admin_user)
    html = edit_page(client, with_corners(photo, Photo.CornersMode.KEEP, radius=40, rounded=4))
    classes, text = chip(html)
    assert "info" in classes and "Parece que tiene esquinas redondeadas" in text
    panel = html.split('id="corners-panel"')[1].split("</dialog>")[0]
    assert panel.count('type="submit"') == 1 and 'value="fill"' in panel
    assert "Rellenar con IA" in panel and "Quitar relleno" not in panel


def test_an_old_crop_notice_is_just_rounded_corners(client, photo, admin_user, lama):
    client.force_login(admin_user)
    info = {"radius": 90, "rounded": 4, "notice": corners_service.NOTICE_TOO_MUCH}
    html = edit_page(client, with_corners(photo, Photo.CornersMode.KEEP, **info))
    classes, text = chip(html)
    assert "info" in classes and "Parece que tiene esquinas redondeadas" in text


def test_only_admins_see_it_and_only_when_editing(client, photo, alice, admin_user, lama):
    with_corners(photo, **FILLED)
    client.force_login(alice)
    assert 'id="corners-panel-chip"' not in edit_page(client, photo)
    client.force_login(admin_user)
    html = view_page(client, photo)
    assert 'id="corners-panel-chip"' not in html and "Esquinas redondeadas rellenadas" not in html


# --- «Volver a rellenar» ----------------------------------------------------------------------


def test_refill_is_offered_for_old_or_pending_corners_only(client, photo, admin_user, monkeypatch):
    client.force_login(admin_user)
    monkeypatch.setattr(corners_service, "lama_available", lambda: True)
    assert "Volver a rellenar" in edit_page(client, with_corners(photo, **{**FILLED, "version": 1}))
    assert "Volver a rellenar" in edit_page(client, with_corners(photo, **PENDING))
    monkeypatch.setattr(corners_service, "lama_available", lambda: False)
    assert "Volver a rellenar" not in edit_page(client, photo)


def test_refill_asks_first_when_the_photo_has_versions(client, photo, admin_user, lama):
    client.force_login(admin_user)
    with_corners(photo, **{**FILLED, "version": 1})
    assert "mantienen las esquinas antiguas" not in edit_page(client, photo)
    PhotoVariant.objects.create(photo=photo, engine="ai", kind="restored", image_key="r.jpg")
    assert "Las versiones restauradas o coloreadas mantienen las esquinas antiguas" in edit_page(
        client, photo
    )


def test_refill_marks_the_photo_for_the_worker_and_locks_it(client, photo, admin_user, lama):
    client.force_login(admin_user)
    with_corners(photo, **{**FILLED, "version": 1})
    response = client.post(reverse("photo_corners_refill", args=[photo.pk]))
    assert response.status_code == 302
    photo.refresh_from_db()
    assert photo.corners[photo_work.REFILL_KEY] is True
    assert photo_work.pending(photo) == photo_work.CORNERS and photo_work.photo_busy(photo)
    html = edit_page(client, photo)
    classes, text = chip(html)
    assert "busy" in classes and "Rellenando esquinas…" in text
    assert "Rellenando las esquinas…" in html  # the work message, with the lock
    assert 'class="photo-frame locked' in html
    from accounts.models import AuditLog

    assert AuditLog.objects.filter(action="photo.corners_refill", target_id=str(photo.pk)).exists()


def test_refill_is_refused_where_it_is_not_offered(client, photo, admin_user, lama):
    client.force_login(admin_user)
    with_corners(photo, **FILLED)  # current detection
    response = client.post(reverse("photo_corners_refill", args=[photo.pk]))
    assert response.status_code == 400


def test_refill_is_for_admins_only(client, photo, alice, lama):
    client.force_login(alice)
    with_corners(photo, **{**FILLED, "version": 1})
    response = client.post(reverse("photo_corners_refill", args=[photo.pk]))
    assert response.status_code == 403
    photo.refresh_from_db()
    assert photo_work.REFILL_KEY not in photo.corners


def test_the_worker_drops_the_mark_of_a_photo_it_cannot_fill(photo, monkeypatch):
    from scanner.services import corner_jobs

    with_corners(photo, **{**FILLED, "version": 1, photo_work.REFILL_KEY: True})
    monkeypatch.setattr(corner_jobs, "_refill", lambda photo, filler: None)
    assert corner_jobs.apply_pending_refills() == 0
    photo.refresh_from_db()
    assert photo_work.REFILL_KEY not in photo.corners and not photo_work.photo_busy(photo)


# --- The other notices ------------------------------------------------------------------------


def test_crop_covers_is_an_amber_chip_and_can_be_dismissed(client, photo, admin_user):
    other = Photo.objects.create(scan=photo.scan, file_name="o.jpg", index=1, width=10, height=10)
    Photo.objects.filter(pk=photo.pk).update(crop_covers=other)
    client.force_login(admin_user)
    html = edit_page(client, photo)
    classes, text = chip(html, "crop-covers-panel")
    assert "warn" in classes and f"Cubre la foto {other.pk}" in text
    assert "Este recorte incluye casi entera la" in html and "Cerrar el aviso" in html
    client.post(reverse("dismiss_crop_covers", args=[photo.pk]))
    photo.refresh_from_db()
    assert photo.crop_covers is None
    assert 'id="crop-covers-panel-chip"' not in edit_page(client, photo)


def test_a_possible_duplicate_is_an_amber_chip(client, photo, alice):
    other = Photo.objects.create(scan=photo.scan, file_name="o.jpg", index=1, width=10, height=10)
    Photo.objects.filter(pk=photo.pk).update(duplicate_of=other)
    client.force_login(alice)
    html = edit_page(client, photo)
    classes, text = chip(html, "duplicate-panel")
    assert "warn" in classes and "Posible duplicado" in text
    assert reverse("photo_detail", args=[other.pk]) in html
