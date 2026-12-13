"""Every scan waits in the review queue: its photos are not catalogued until an
administrator marks it as correct (docs/spec/administration.md, «Cola de revisión»)."""

import pytest
from django.urls import reverse

from catalog import presenters
from catalog.models import Photo, Scan, Upload
from scanner.services import pipeline
from scanner.services.uploads import save_upload
from tests.scanner.test_uploads import image_file, settle_inbox

pytestmark = pytest.mark.django_db


@pytest.fixture
def uploaded(alice, data_dirs, settings):
    """A clean single photo uploaded by a collaborator and processed by the worker."""
    save_upload(alice, image_file(size=(800, 600)), Upload.Kind.SINGLE)
    settle_inbox(settings)
    return pipeline.process_inbox()[0]


def test_a_new_scan_waits_in_the_queue_even_without_doubts(client, admin_user, uploaded):
    assert not uploaded.needs_review and not uploaded.reviewed
    client.force_login(admin_user)

    content = client.get(reverse("admin_review_queue")).content.decode()

    assert f'id="review-scan-{uploaded.pk}"' in content
    assert "Sin dudas en la detección" in content


def test_its_photos_are_hidden_until_marked_as_correct(client, alice, admin_user, uploaded):
    photo = uploaded.photos.get()
    assert not Photo.objects.visible().filter(pk=photo.pk).exists()
    assert Photo.objects.active().filter(pk=photo.pk).exists()
    assert presenters.next_uncataloged() is None
    client.force_login(alice)
    assert client.get(reverse("photo_detail", args=[photo.pk])).status_code == 404
    thumbnail = reverse("photo_image", args=[photo.pk, 400])
    assert thumbnail not in client.get(reverse("gallery")).content.decode()

    client.force_login(admin_user)
    assert client.get(reverse("photo_detail", args=[photo.pk])).status_code == 200
    client.post(reverse("admin_review_ok", args=[uploaded.pk]))

    assert Photo.objects.visible().filter(pk=photo.pk).exists()
    assert presenters.next_uncataloged() == photo
    client.force_login(alice)
    assert client.get(reverse("photo_detail", args=[photo.pk])).status_code == 200
    assert thumbnail in client.get(reverse("gallery")).content.decode()


def test_reprocessing_sends_the_scan_back_to_the_queue(uploaded):
    Scan.objects.filter(pk=uploaded.pk).update(reviewed=True)
    uploaded.refresh_from_db()

    pipeline.reprocess(uploaded)

    uploaded.refresh_from_db()
    assert not uploaded.reviewed
    assert not Photo.objects.visible().filter(scan=uploaded).exists()


def test_the_uploader_sees_it_is_pending_review(client, alice, uploaded):
    client.force_login(alice)

    content = client.get(reverse("upload")).content.decode()

    assert "Pendiente de revisión" in content
    assert "Ver fotos" not in content


def test_desktop_queue_shows_one_scan_with_its_numbered_crops(
    client, admin_user, alice, data_dirs, settings
):
    """Desktop review queue (docs/spec/desktop-layout.md, 4.2): the pending scans on the
    left, the chosen one (the first by default) with its crops numbered over the scan."""
    for size in ((800, 600), (640, 480)):
        save_upload(alice, image_file(size=size), Upload.Kind.SINGLE)
    settle_inbox(settings)
    first, second = sorted(pipeline.process_inbox(), key=lambda s: s.processed_at, reverse=True)
    Scan.objects.filter(pk__in=[first.pk, second.pk]).update(width=800, height=600)
    Photo.objects.filter(scan=second).update(
        crop_rect={"cx": 400, "cy": 300, "w": 400, "h": 300, "angle": 2.5}
    )
    client.force_login(admin_user)
    url = reverse("admin_review_queue")
    content = client.get(url).content.decode()
    assert "2 escaneos · 2 recortes" in content and "data-review-keys" in content
    assert f'class="card stack review-scan current" id="review-scan-{first.pk}"' in content
    assert f'href="?scan={second.pk}" data-review-next' in content
    assert "nav-compact" not in content.split("<body", 1)[1].split(">", 1)[0]

    content = client.get(url, {"scan": second.pk}).content.decode()
    assert f'class="card stack review-scan current" id="review-scan-{second.pk}"' in content
    assert "Aceptar el recorte" in content
    photo = second.photos.get()
    assert (
        'data-review-card="1"' in content
        and f'href="#review-photo-{photo.pk}" data-review-crop="1"' in content
    )
    mark = client.get(url, {"scan": second.pk}).context["current"].marks[0]
    assert (mark["left"], mark["top"], mark["width"], mark["height"]) == (25, 25, 50, 50)
    assert mark["number"] == 1 and mark["angle"] == 2.5

    # Discarding from it keeps the chosen scan.
    back = f"{url}?scan={second.pk}"
    response = client.post(reverse("admin_photo_toggle_discard", args=[photo.pk]), {"next": back})
    assert response.url == back


def test_the_queue_fits_the_scan_by_its_own_ratio_and_lines_up_the_card_tools(
    client, admin_user, uploaded
):
    """The scan box gets its real ratio (no fixed 0.72) and each crop card has one row of
    tools: rotate, crop, Descartar and Borrar; the warnings are chips with the full text."""
    Scan.objects.filter(pk=uploaded.pk).update(
        width=600, height=1000, needs_review=True, review_reasons=[{"code": "orientation"}]
    )
    client.force_login(admin_user)

    content = client.get(reverse("admin_review_queue")).content.decode()

    assert 'class="review-scan-image" style="--ratio: calc(600 / 1000)"' in content
    assert "0.72" not in content
    tools = content.split('class="review-card-tools"', 1)[1].split("</li>", 1)[0]
    rotate = reverse("rotate_photo", args=[uploaded.photos.get().pk])
    for part in (rotate, "Ajustar el recorte", "Descartar", "Borrar"):
        assert part in tools
    assert content.count('class="review-card-tools"') == uploaded.photos.count()
    assert 'title="Orientación dudosa: comprueba si alguna foto está girada"' in content
    assert '<span class="reason-short">Orientación dudosa</span>' in content
    assert 'popovertarget="review-help-pop"' in content
