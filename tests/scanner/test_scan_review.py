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
