"""«← Galería» from a photo goes back to where you were (fix-gallery-return-position)."""

import datetime
import re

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
def many(photo, monkeypatch):
    """Eight photos of one year, newest first: blocks of two. Even ones pending, odd ones
    cataloged."""
    monkeypatch.setattr(gallery, "BLOCK_SIZE", 2)
    items = [photo] + [another_photo(photo, index) for index in range(1, 8)]
    for index, item in enumerate(items):
        Photo.objects.filter(pk=item.pk).update(
            date_value=datetime.date(2000, 12 - index, 1),
            date_precision=Photo.DatePrecision.EXACT,
            status=Photo.Status.PENDING if index % 2 == 0 else Photo.Status.CATALOGED,
        )
    return items


def _page(client, **params):
    response = client.get(reverse("gallery"), params)
    assert response.status_code == 200
    return response


def _root(html):
    return re.search(r'<div id="gallery-results"[^>]*>', html).group(0)


def _loaded_ids(html):
    return [int(pk) for pk in re.findall(r'class="jitem"[^>]*data-photo-id="(\d+)"', html)]


def test_focus_renders_the_block_of_that_photo(client, alice, many):
    client.force_login(alice)
    target = many[6]  # block 3
    html = _page(client, focus=target.pk).content.decode()
    root = _root(html)
    assert f'data-focus="{target.pk}"' in root
    assert 'data-anchor="3"' in root
    ids = _loaded_ids(html)
    assert target.pk in ids and many[0].pk not in ids  # blocks 2–4, not the first


def test_focus_out_of_the_filter_opens_the_nearest_block(client, alice, many):
    client.force_login(alice)
    cataloged = many[5]  # between pending many[4] (block 2) and many[6] (block 3)
    html = _page(client, status="pending", focus=cataloged.pk).content.decode()
    root = _root(html)
    assert f'data-focus="{cataloged.pk}"' in root
    # Pending photos: [0, 2] [4, 6]: many[5] would go after many[4], in block 1.
    assert 'data-anchor="1"' in root
    assert many[4].pk in _loaded_ids(html)


def test_focus_is_not_a_filter(client, alice, many):
    client.force_login(alice)
    response = _page(client, focus=many[3].pk)
    assert not response.context["has_filters"]
    assert "focus" not in response.context["query"]
    assert not response.context["origin_chips"]
    html = response.content.decode()
    assert "Borrar filtros" not in html
    assert "focus=" not in _root(html).split("data-block-url=", 1)[1].split('"', 2)[1]


def test_an_unknown_focus_is_ignored(client, alice, many):
    client.force_login(alice)
    html = _page(client, focus=999999).content.decode()
    assert "data-focus" not in _root(html)


def _back_href(html, attribute):
    match = re.search(rf'<a [^>]*href="([^"]+)"[^>]*{attribute}', html)
    return match.group(1).replace("&amp;", "&")


def test_the_gallery_link_of_the_photo_carries_focus(client, alice, many):
    client.force_login(alice)
    photo = many[2]
    query = "status=pending"
    edit = client.get(reverse("photo_detail", args=[photo.pk]), {"edit": "1", "g": query})
    href = _back_href(edit.content.decode(), "data-gallery-back")
    assert href == f"{reverse('gallery')}?status=pending&focus={photo.pk}"

    view = client.get(reverse("photo_detail", args=[photo.pk]), {"g": query}).content.decode()
    if 'id="photo-immersive"' in view:
        expected = f"{reverse('gallery')}?status=pending&amp;focus={photo.pk}"
        assert f'data-gallery-url="{expected}"' in view
        assert f"focus={photo.pk}" in _back_href(view, "data-immersive-back")
    else:
        assert f"focus={photo.pk}" in _back_href(view, "data-gallery-back")


def test_after_the_arrows_the_link_carries_the_new_photo(client, alice, many):
    client.force_login(alice)
    first = client.get(reverse("photo_detail", args=[many[0].pk]), {"edit": "1"}).content.decode()
    following = re.search(r'data-next-url="([^"]+)"', first).group(1).replace("&amp;", "&")
    second = client.get(following).content.decode()
    assert _back_href(second, "data-gallery-back").endswith(f"focus={many[1].pk}")


def test_the_gallery_allows_the_back_forward_cache(client, alice, many):
    client.force_login(alice)
    response = _page(client)
    assert "no-store" not in response.get("Cache-Control", "")
