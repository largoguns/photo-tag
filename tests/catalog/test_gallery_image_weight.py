"""Right-sized gallery thumbnails and cached colour/restored tiles (fix-gallery-image-weight)."""

import io
import re
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from django.conf import settings
from django.core.management import call_command
from django.urls import reverse
from PIL import Image

from catalog.models import MissingThumbnail, PhotoVariant
from catalog.services import thumbnails, variant_storage
from catalog.templatetags.catalog_tags import tile_sizes
from scanner.services import geo_match, images, scene, scene_v2

pytestmark = pytest.mark.django_db

LONG = "private, max-age=31536000, immutable"
SHORT = "private, max-age=300"


def _jpeg(width=800, height=600, colour=(30, 120, 200)):
    ok, buffer = cv2.imencode(".jpg", np.full((height, width, 3), colour, np.uint8))
    assert ok
    return buffer.tobytes()


def _variant(photo, kind, user=None):
    prefix = "restored" if kind == PhotoVariant.Kind.RESTORED else variant_storage.PREFIX
    key, _size = variant_storage.store(_jpeg(colour=(10, 20, 30 + len(kind))), prefix)
    return PhotoVariant.objects.create(photo=photo, kind=kind, engine="classic", image_key=key)


def _block(client):
    response = client.get(reverse("gallery"), {"block": "0"}, HTTP_HX_REQUEST="true")
    assert response.status_code == 200
    return response.content.decode()


def _imgs(html):
    return re.findall(r"<img\b[^>]*>", html)


def _attr(tag, name):
    match = re.search(rf'\s{name}="([^"]*)"', tag)
    return match.group(1) if match else None


def _body(response):
    return b"".join(response.streaming_content) if response.streaming else response.content


# --- tile_sizes ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("width", "height", "expected"),
    [
        (600, 900, "(min-width: 840px) 173px, (min-width: 600px) 139px, 90px"),
        (900, 600, "(min-width: 840px) 390px, (min-width: 600px) 312px, 203px"),
        (5000, 500, "(min-width: 840px) 1440px, (min-width: 600px) 1440px, 1352px"),
    ],
)
def test_tile_sizes_follow_the_row_heights_and_cap_at_1440(width, height, expected):
    assert tile_sizes(SimpleNamespace(width=width, height=height)) == expected


# --- Gallery block ------------------------------------------------------------------------


def test_gallery_tiles_offer_three_sizes_and_sizes_auto(client, photo, alice):
    client.force_login(alice)
    [tag] = [t for t in _imgs(_block(client)) if "photo_image" in t or "/image/" in t]
    assert _attr(tag, "sizes").startswith("auto, (min-width: 840px) ")
    srcset = _attr(tag, "srcset")
    for size in (400, 800, 1600):
        assert f"/image/{size}/" in srcset
    assert _attr(tag, "loading") == "lazy"


@pytest.mark.parametrize(
    ("kind", "choice", "view"),
    [
        (PhotoVariant.Kind.COLORIZED, "gallery_colorized", "color_image"),
        (PhotoVariant.Kind.RESTORED, "gallery_restored", "restored_image"),
    ],
)
def test_colour_and_restored_tiles_are_immutable(client, photo, alice, kind, choice, view):
    _variant(photo, kind)
    setattr(alice, choice, True)
    alice.save(update_fields=[choice])
    client.force_login(alice)
    prefix = reverse(view, args=[photo.pk, "400"])
    [tag] = [t for t in _imgs(_block(client)) if prefix in (_attr(t, "src") or "")]
    srcset = _attr(tag, "srcset")
    for size in ("400", "800", "1600"):
        assert reverse(view, args=[photo.pk, size]) in srcset
    assert _attr(tag, "sizes").startswith("auto,")
    response = client.get(_attr(tag, "src").replace("&amp;", "&"))
    assert response.status_code == 200
    assert response["Cache-Control"] == LONG  # was SHORT: the 304s seen in DevTools


# --- Size 800 in the views ----------------------------------------------------------------


def test_photo_image_800_is_served_and_a_missing_one_is_a_stand_in(client, photo, alice):
    from catalog import presenters

    client.force_login(alice)
    url = f"{reverse('photo_image', args=[photo.pk, '800'])}?v="
    url += presenters.image_version(photo, alice)
    response = client.get(url)
    assert response.status_code == 200 and response["Cache-Control"] == LONG

    images.thumb_path(photo.file_name, 800).unlink()
    response = client.get(url)
    assert response.status_code == 200 and response["Cache-Control"] == SHORT
    assert MissingThumbnail.objects.filter(photo=photo).exists()


@pytest.mark.parametrize(
    ("kind", "view"),
    [(PhotoVariant.Kind.COLORIZED, "color_image"), (PhotoVariant.Kind.RESTORED, "restored_image")],
)
def test_variant_image_800(client, photo, alice, kind, view):
    from catalog import presenters

    variant = _variant(photo, kind)
    client.force_login(alice)
    url = f"{reverse(view, args=[photo.pk, '800'])}?v="
    url += presenters.image_version(photo, alice, variant)
    assert client.get(url)["Cache-Control"] == LONG
    variant_storage.thumb_path(variant.image_key, 800).unlink()
    response = client.get(url)
    assert response.status_code == 200 and response["Cache-Control"] == SHORT
    assert MissingThumbnail.objects.filter(variant=variant).exists()


def test_a_missing_800_is_logged_once_and_as_info(client, photo, alice, caplog):
    from catalog import presenters

    images.thumb_path(photo.file_name, 800).unlink()
    client.force_login(alice)
    url = f"{reverse('photo_image', args=[photo.pk, '800'])}?v="
    url += presenters.image_version(photo, alice)
    with caplog.at_level("INFO", logger="catalog"):
        client.get(url)
        client.get(url)
    missing = [r for r in caplog.records if "thumbnail_missing" in r.getMessage()]
    assert len(missing) == 1 and missing[0].levelname == "INFO"


def test_the_worker_makes_a_missing_800_from_the_1600(photo, monkeypatch):
    images.thumb_path(photo.file_name, 800).unlink()
    thumbnails.queue(photo=photo)
    monkeypatch.setattr(images, "make_thumbnails", _never)
    assert thumbnails.regenerate_pending() == 1
    assert images.thumb_path(photo.file_name, 800).exists()


# --- Backfill -----------------------------------------------------------------------------


def _never(*args, **kwargs):
    raise AssertionError("the original must not be read")


def test_backfill_makes_the_800_from_the_1600_without_the_original(photo, monkeypatch):
    colour = _variant(photo, PhotoVariant.Kind.COLORIZED)
    for key in (photo.file_name, colour.image_key):
        images.thumb_path(key, 800).unlink()
    monkeypatch.setattr(images, "make_thumbnails", _never)
    opened = []
    real_open = Image.open

    def spy(path, *args, **kwargs):
        opened.append(str(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(Image, "open", spy)
    out = io.StringIO()
    call_command("regenerate_thumbs", "--missing", "--size", "800", stdout=out)

    assert "Made from the 1600 thumbnail: 2." in out.getvalue()
    assert all(path.endswith("_1600.jpg") for path in opened)
    for key in (photo.file_name, colour.image_key):
        with real_open(images.thumb_path(key, 800)) as thumb:
            assert thumb.width == 800  # the photo is 800 px wide


def test_backfill_skips_existing_ones_and_falls_back_to_the_original(photo):
    out = io.StringIO()
    call_command("regenerate_thumbs", "--missing", "--size", "800", stdout=out)
    assert "Already there: 1." in out.getvalue()

    for size in (800, 1600):
        images.thumb_path(photo.file_name, size).unlink()
    counts = thumbnails.add_size(800)
    assert counts["from_original"] == 1
    assert images.thumb_path(photo.file_name, 800).exists()


# --- Readers keep their size --------------------------------------------------------------


@pytest.fixture
def read_paths(monkeypatch):
    paths = []

    def fake_imread(path, *args):
        paths.append(path)
        return np.zeros((10, 10, 3), np.uint8)

    monkeypatch.setattr(cv2, "imread", fake_imread)
    return paths


def test_scene_readers_keep_the_thumbnail_they_read_before(photo, read_paths):
    assert settings.THUMBNAIL_SIZES == (400, 800, 1600)
    scene._read(photo)
    scene_v2._read(photo)
    geo_match.photo_image(photo)
    assert read_paths[0].endswith("_400.jpg")  # scene: the 400
    assert read_paths[1].endswith("_1600.jpg")  # scene_v2: the 1600, not the 800
    assert read_paths[2].endswith("_1600.jpg")  # geo_match: the 1600, not the 800
