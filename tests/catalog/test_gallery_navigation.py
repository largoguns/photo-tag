"""Anterior/siguiente of a photo follow the gallery's order and, when opened from the
gallery, its filters (docs/spec/screens.md)."""

import datetime

import pytest
from django.urls import reverse
from django.utils import translation

from catalog.models import Photo
from catalog.services import gallery
from tests.catalog.test_colorize_jobs import another_photo

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture
def photos(photo):
    """Four photos whose gallery order (newest first, undated last) is not their pk order:
    [2000, 1990, 1980s, undated] = [b, a, d, c]."""
    a, b, c, d = photo, another_photo(photo, 1), another_photo(photo, 2), another_photo(photo, 3)
    dates = {
        a: (datetime.date(1990, 5, 1), Photo.DatePrecision.EXACT),
        b: (datetime.date(2000, 1, 1), Photo.DatePrecision.YEAR),
        c: (None, ""),
        d: (datetime.date(1980, 1, 1), Photo.DatePrecision.DECADE),
    }
    for item, (value, precision) in dates.items():
        Photo.objects.filter(pk=item.pk).update(
            date_value=value, date_precision=precision, status=Photo.Status.PENDING
        )
    return a, b, c, d


def url(photo, **params):
    return reverse("photo_detail", args=[photo.pk]), params


def links(content):
    frame = content.split('id="photo-frame"', 1)[1].split(">", 1)[0].replace("&amp;", "&")
    prev = frame.split('data-prev-url="', 1)[1].split('"', 1)[0] if "data-prev-url" in frame else ""
    nxt = frame.split('data-next-url="', 1)[1].split('"', 1)[0] if "data-next-url" in frame else ""
    return prev, nxt


def test_neighbours_follow_the_gallery_order_not_the_ids(photos, alice):
    a, b, c, d = photos

    assert gallery.neighbours(a, "", alice) == (b.pk, d.pk)
    assert gallery.neighbours(b, "", alice) == (None, a.pk)
    assert gallery.neighbours(c, "", alice) == (d.pk, None)  # undated, last


def test_with_filters_only_their_photos(photos, alice):
    a, b, c, d = photos
    Photo.objects.filter(pk=d.pk).update(status=Photo.Status.CATALOGED)

    assert gallery.neighbours(a, "status=pending", alice) == (b.pk, c.pk)


def test_a_photo_that_no_longer_passes_the_filter_still_leads_on(photos, alice):
    a, b, c, d = photos
    Photo.objects.filter(pk=a.pk).update(status=Photo.Status.CATALOGED)  # just catalogued

    assert gallery.neighbours(a, "status=pending", alice) == (b.pk, d.pk)


def test_the_photo_page_carries_the_gallery_filters(client, photos, alice):
    a, b, c, d = photos
    Photo.objects.filter(pk=d.pk).update(status=Photo.Status.CATALOGED)
    client.force_login(alice)

    content = client.get(*url(a, g="status=pending", edit="1")).content.decode()

    prev, nxt = links(content)
    assert prev == f"{reverse('photo_detail', args=[b.pk])}?edit=1&g=status%3Dpending"
    assert nxt == f"{reverse('photo_detail', args=[c.pk])}?edit=1&g=status%3Dpending"
    # HTMX requests (polling, actions) keep them from the session.
    partial = client.get(*url(a), HTTP_HX_REQUEST="true").content.decode()
    assert links(partial)[1] == nxt
    # Opened from anywhere else: the whole gallery's order.
    content = client.get(*url(a, edit="1")).content.decode()
    assert links(content) == (
        f"{reverse('photo_detail', args=[b.pk])}?edit=1&g=",
        f"{reverse('photo_detail', args=[d.pk])}?edit=1&g=",
    )
    assert (
        client.get(*url(a), HTTP_HX_REQUEST="true").content.decode().count("status%3Dpending") == 0
    )


def test_actions_go_back_with_the_filters(client, photos, admin_user):
    a = photos[0]
    client.force_login(admin_user)
    client.get(*url(a, g="status=pending"))

    response = client.post(reverse("rotate_photo", args=[a.pk]), {"direction": "left"})

    assert response.status_code == 302
    # Back to the editor it came from (photo-view-edit-redesign.md 2).
    assert (
        response["Location"] == f"{reverse('photo_detail', args=[a.pk])}?edit=1&g=status%3Dpending"
    )


def test_gallery_photos_link_with_the_filters(client, photos, alice):
    a, b = photos[:2]
    client.force_login(alice)

    content = client.get(reverse("gallery"), {"status": "pending"}).content.decode()
    assert f'href="{reverse("photo_detail", args=[a.pk])}?g=status%3Dpending"' in content
    block = client.get(
        reverse("gallery"), {"status": "pending", "block": 0}, HTTP_HX_REQUEST="true"
    ).content.decode()
    assert f'href="{reverse("photo_detail", args=[b.pk])}?g=status%3Dpending"' in block  # newest
    content = client.get(reverse("gallery")).content.decode()
    assert f'href="{reverse("photo_detail", args=[a.pk])}?g="' in content


def test_the_immersive_view_carries_the_filters(client, photos, alice, monkeypatch):
    from catalog import presenters

    a, b, c, d = photos
    monkeypatch.setattr(presenters, "photo_is_complete", lambda *args: True)
    client.force_login(alice)

    content = client.get(*url(a, g="status=pending")).content.decode()

    root = content.split('id="photo-immersive"', 1)[1].split(">", 1)[0]
    assert f'data-next-url="{reverse("photo_detail", args=[d.pk])}?g=status%3Dpending"' in root
    assert f'data-gallery-url="{reverse("gallery")}?status=pending&amp;focus={a.pk}"' in root
    assert "?edit=1&amp;g=status%3Dpending" in content
