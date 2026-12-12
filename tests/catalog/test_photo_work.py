"""Waiting for a crop or a rotation (fix-crop-wait-and-return.md): only the status is
polled, the photo is locked meanwhile (in the page and on the server), and the crop comes
back to the mode it was opened from."""

import re
from urllib.parse import quote

import pytest
from django.urls import reverse

from catalog.models import Face, Photo
from catalog.services import photo_work
from tests.scanner.test_recrop import scanned  # noqa: F401

HTMX = {"HTTP_HX_REQUEST": "true"}


def busy(photo, **fields):
    Photo.objects.filter(pk=photo.pk).update(**(fields or {"pending_crop": {"angle": 1.0}}))
    photo.refresh_from_db()
    return photo


def edit_page(client, photo, **params):
    url = reverse("photo_detail", args=[photo.pk])
    return client.get(url, {"edit": "1", **params}).content.decode()


# --- The status, not the page --------------------------------------------------------------


def test_the_status_answers_204_while_busy_and_then_the_done_event(client, photo, alice):
    client.force_login(alice)
    url = reverse("photo_work_status", args=[photo.pk])
    busy(photo)
    response = client.get(url, {"kind": "crop"}, **HTMX)
    assert response.status_code == 204 and "HX-Trigger" not in response

    Photo.objects.filter(pk=photo.pk).update(pending_crop=None)
    response = client.get(url, {"kind": "crop"}, **HTMX)
    assert response.status_code == 200 and response["HX-Trigger"] == "photo-work-done"
    # The reload that follows says it, once.
    content = client.get(reverse("photo_detail", args=[photo.pk]), **HTMX).content.decode()
    assert "Recorte aplicado" in content


def test_the_status_needs_a_session(client, photo):
    response = client.get(reverse("photo_work_status", args=[photo.pk]))
    assert response.status_code == 302 and reverse("login") in response.url


def test_the_fill_crop_says_so(photo):
    busy(photo, pending_crop={"angle": 0}, corners_mode=Photo.CornersMode.FILL)
    assert photo_work.busy_text(photo) == "Aplicando el recorte y rellenando las esquinas…"
    assert photo_work.busy_text(busy(photo, pending_crop=None, pending_rotation=90)) == (
        "Aplicando el giro…"
    )


# --- Locked while busy ---------------------------------------------------------------------


def test_while_busy_the_photo_is_locked_and_only_the_status_is_polled(client, photo, admin_user):
    client.force_login(admin_user)
    busy(photo)
    content = edit_page(client, photo)

    toolbar = re.search(r'<div class="photo-toolbar[^>]*>', content).group(0)
    assert "inert" in toolbar and "is-busy" in toolbar
    panels = re.search(r'<aside class="photo-panels[^>]*>', content).group(0)
    assert "inert" in panels
    assert all(
        " inert " in box for box in re.findall(r'<button type="button"[^>]*face-box', content)
    )
    assert 'class="photo-busy"' in content and "No toques la foto" in content
    # The photo's frame, with its arrows, and the header stay usable.
    frame = re.search(r'<div class="photo-frame[^>]*>', content, re.S).group(0)
    assert "locked" in frame and "is-busy" not in frame and "inert" not in frame
    header = re.search(r'<div class="photo-edit-header[^>]*>', content).group(0)
    assert "inert" not in header
    # One poller, of the status; never the whole page every 3 s.
    status = reverse("photo_work_status", args=[photo.pk])
    assert content.count('hx-trigger="every 3s"') == 1
    assert f'hx-get="{status}?kind=crop" hx-trigger="every 3s" hx-swap="none"' in content
    assert 'data-photo-work="' + reverse("photo_detail", args=[photo.pk]) + "?edit=1" in content


def test_nothing_is_locked_when_nothing_is_pending(client, photo, admin_user):
    client.force_login(admin_user)
    content = edit_page(client, photo)
    assert " inert" not in content and "photo-busy" not in content
    assert reverse("photo_work_status", args=[photo.pk]) not in content


@pytest.mark.parametrize("how", ["htmx", "page"])
def test_actions_on_the_geometry_wait(client, photo, admin_user, how):
    client.force_login(admin_user)
    busy(photo)
    headers = HTMX if how == "htmx" else {}
    faces = Face.objects.filter(photo=photo).count()

    rotate = client.post(
        reverse("rotate_photo", args=[photo.pk]), {"direction": "right"}, **headers
    )
    face = client.post(
        reverse("propose_add_face", args=[photo.pk]),
        {"x": "10", "y": "10", "w": "80", "h": "80"},
        **headers,
    )
    delete = client.post(reverse("admin_photo_delete", args=[photo.pk]), **headers)

    for response in (rotate, face, delete):
        if how == "htmx":
            assert response.status_code == 409
            assert response["HX-Retarget"] == "#photo-workspace"
            assert "Espera a que termine de aplicarse el recorte" in response.content.decode()
        else:
            assert response.status_code == 302 and "edit=1" in response.url
    photo.refresh_from_db()
    assert photo.pending_rotation == 0 and Face.objects.filter(photo=photo).count() == faces


def test_actions_work_as_before_when_nothing_is_pending(client, photo, admin_user):
    client.force_login(admin_user)
    response = client.post(reverse("rotate_photo", args=[photo.pk]), {"direction": "right"}, **HTMX)
    assert response.status_code == 200
    photo.refresh_from_db()
    assert photo.pending_rotation == 90


def test_votes_and_the_panels_fields_are_not_refused_on_the_server(client, photo, alice):
    """They do not depend on the geometry: only the page locks them."""
    client.force_login(alice)
    busy(photo)
    response = client.post(
        reverse("propose_date", args=[photo.pk]), {"year": "1985", "precision": "year"}, **HTMX
    )
    assert response.status_code == 200


# --- Back to where it was -------------------------------------------------------------------


def test_the_crop_link_carries_the_editing_view(client, photo, admin_user):
    client.force_login(admin_user)
    content = edit_page(client, photo, g="status=pending")
    here = reverse("photo_detail", args=[photo.pk]) + "?edit=1&g=status%3Dpending"
    assert f"{reverse('crop_photo', args=[photo.pk])}?next={quote(here, safe='/')}" in content


def test_saving_a_crop_goes_back_to_editing(client, scanned, admin_user):  # noqa: F811
    client.force_login(admin_user)
    box = {"x0": "10", "y0": "10", "x1": scanned.width - 10, "y1": scanned.height - 10}
    url = reverse("crop_photo", args=[scanned.pk])

    response = client.post(url, {**box, "angle": "0"})
    assert response.status_code == 302
    assert response.url.startswith(reverse("photo_detail", args=[scanned.pk]) + "?edit=1")

    Photo.objects.filter(pk=scanned.pk).update(pending_crop=None)
    here = reverse("photo_detail", args=[scanned.pk]) + "?edit=1&g=decade%3D1980&v=color"
    response = client.post(f"{url}?next={quote(here, safe='')}", {**box, "angle": "0"})
    assert response.url == here

    Photo.objects.filter(pk=scanned.pk).update(pending_crop=None)
    queue = reverse("admin_review_queue") + "?scan=3"
    response = client.post(url, {**box, "angle": "0", "next": queue})
    assert response.url == queue


def test_a_crop_while_another_is_pending_waits_too(client, scanned, admin_user):  # noqa: F811
    client.force_login(admin_user)
    busy(scanned)
    box = {"x0": "10", "y0": "10", "x1": scanned.width - 10, "y1": scanned.height - 10}
    response = client.post(reverse("crop_photo", args=[scanned.pk]), {**box, "angle": "3"})
    assert response.status_code == 302
    scanned.refresh_from_db()
    assert scanned.pending_crop == {"angle": 1.0}


def test_then_and_now_comes_back_to_the_same_view(client, photo, alice):
    client.force_login(alice)
    here = reverse("photo_detail", args=[photo.pk]) + "?edit=1&g="
    content = edit_page(client, photo)
    assert f"{reverse('now_new', args=[photo.pk])}?next={quote(here, safe='/')}" in content
    page = client.get(reverse("now_new", args=[photo.pk]), {"next": here}).content.decode()
    assert f'href="{here.replace("&", "&amp;")}"' in page
