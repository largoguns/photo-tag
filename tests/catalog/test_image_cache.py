"""Image caching (fix-image-cache): versioned URLs, ETags, no Vary, the derived image
cache in /data/cache, missing thumbnails, signing out and the service worker."""

import io
import os
import re
import threading
import time
from pathlib import Path

import pytest
from django.core.management import call_command
from django.urls import reverse
from PIL import Image

from accounts.models import Role
from catalog import presenters
from catalog.middleware import versions_for
from catalog.models import Face, MissingThumbnail, Person, Photo
from catalog.services import display, image_cache, thumbnails, vetoes
from catalog.services.avatars import face_url
from scanner.services import images
from tests.conftest import make_user

pytestmark = pytest.mark.django_db

LONG = "private, max-age=31536000, immutable"
SHORT = "private, max-age=300"


def _body(response):
    return b"".join(response.streaming_content) if response.streaming else response.content


def _width(response):
    return Image.open(io.BytesIO(_body(response))).width


@pytest.fixture
def named(photo):
    """The first face of `photo` is Marta's, the second Pablo's."""
    marta, pablo = (Person.objects.create(display_name=name) for name in ("Marta", "Pablo"))
    first, second = photo.faces.order_by("pk")
    first.person, second.person = marta, pablo
    first.save(update_fields=["person"])
    second.save(update_fields=["person"])
    return marta, pablo


def _photo_url(photo, user, size="400", version=None):
    version = presenters.image_version(photo, user) if version is None else version
    return f"{reverse('photo_image', args=[photo.pk, size])}?v={version}"


def _face_url(face, user):
    version = versions_for([face.pk], user)[face.pk]
    return f"{reverse('face_image', args=[face.pk])}?v={version}"


# ---------------------------------------------------------------------------
# Headers
# ---------------------------------------------------------------------------


def test_the_current_version_is_immutable_and_any_other_is_short(client, alice, photo):
    client.force_login(alice)
    assert client.get(_photo_url(photo, alice))["Cache-Control"] == LONG
    assert client.get(_photo_url(photo, alice, version="stale"))["Cache-Control"] == SHORT
    plain = reverse("photo_image", args=[photo.pk, "400"])
    assert client.get(plain)["Cache-Control"] == SHORT


def test_images_have_no_vary_but_pages_keep_it(client, alice, photo):
    client.force_login(alice)
    face = photo.faces.first()
    for url in (_photo_url(photo, alice), _face_url(face, alice)):
        response = client.get(url, HTTP_ACCEPT_LANGUAGE="en")
        assert not response.has_header("Vary"), url
    page = client.get(reverse("photo_detail", args=[photo.pk]))
    assert "HX-Request" in page["Vary"] or "Cookie" in page["Vary"]


def test_etag_and_last_modified_give_a_304_without_reading_the_image(
    client, alice, photo, monkeypatch
):
    client.force_login(alice)
    url = _photo_url(photo, alice)
    first = client.get(url)
    assert first["ETag"] and first["Last-Modified"]

    def no_reading(*args, **kwargs):
        raise AssertionError("the image was read")

    monkeypatch.setattr(Path, "open", no_reading)
    again = client.get(url, HTTP_IF_NONE_MATCH=first["ETag"])
    assert again.status_code == 304
    assert again["Cache-Control"] == LONG and not again.has_header("Vary")
    since = client.get(url, HTTP_IF_MODIFIED_SINCE=first["Last-Modified"])
    assert since.status_code == 304


def test_a_face_avatar_304_does_not_crop_the_photo(client, alice, photo, monkeypatch):
    client.force_login(alice)
    url = _face_url(photo.faces.first(), alice)
    first = client.get(url)
    assert first.status_code == 200 and first["Cache-Control"] == LONG
    monkeypatch.setattr(image_cache, "render_face", lambda *a, **k: pytest.fail("cropped"))
    assert client.get(url, HTTP_IF_NONE_MATCH=first["ETag"]).status_code == 304


# ---------------------------------------------------------------------------
# Face avatars
# ---------------------------------------------------------------------------


def test_avatar_urls_are_filled_in_with_one_query(client, alice, named, django_assert_num_queries):
    client.force_login(alice)
    html = client.get(reverse("persons")).content.decode()
    assert "__fv" not in html
    marta, _pablo = named
    face = marta.faces.get()
    assert _face_url(face, alice) in html.replace("&amp;", "&")
    ids = list(Face.objects.values_list("pk", flat=True))
    with django_assert_num_queries(1):
        assert len(versions_for(ids, None)) == len(ids)


def test_the_avatar_url_changes_with_the_box_the_photo_and_the_vetoes(alice, photo, named):
    marta, pablo = named
    face = marta.faces.get()

    def version():
        return versions_for([face.pk], alice)[face.pk]

    seen = {version()}
    Face.objects.filter(pk=face.pk).update(x=face.x + 5)
    seen.add(version())
    Photo.objects.filter(pk=photo.pk).update(image_version=photo.image_version + 1)
    seen.add(version())
    vetoes.veto(alice, pablo)
    alice.refresh_from_db()
    seen.add(version())
    assert len(seen) == 4


def test_the_avatar_is_made_once_then_served_from_the_cache(client, alice, photo, monkeypatch):
    client.force_login(alice)
    face = photo.faces.first()
    url = _face_url(face, alice)
    made = client.get(url)
    assert made.status_code == 200
    assert list((image_cache.root() / "faces").iterdir())
    monkeypatch.setattr(image_cache, "render_face", lambda *a, **k: pytest.fail("made again"))
    assert _body(client.get(url)) == _body(made)


def test_the_worker_warms_the_avatars_of_a_photo(photo):
    image_cache.warm_faces(photo)
    assert len(list((image_cache.root() / "faces").iterdir())) == photo.faces.count()


def test_templates_and_lists_use_versioned_avatars():
    assert face_url(None) == ""
    assert face_url(7) == f"{reverse('face_image', args=[7])}?v=__fv7__"


# ---------------------------------------------------------------------------
# Vetoed faces
# ---------------------------------------------------------------------------


def test_a_blurred_photo_is_made_once(client, alice, bob, photo, named, monkeypatch):
    marta, _pablo = named
    vetoes.veto(alice, marta)
    alice.refresh_from_db()
    calls = []
    real = vetoes.blurred_jpeg
    monkeypatch.setattr(vetoes, "blurred_jpeg", lambda *a, **k: calls.append(1) or real(*a, **k))
    client.force_login(alice)
    url = _photo_url(photo, alice)
    first, second = _body(client.get(url)), _body(client.get(url))
    assert first == second and len(calls) == 1
    assert len(list((image_cache.root() / "vetoed").iterdir())) == 1

    client.force_login(bob)  # no vetoes: the file itself, the vetoed folder is not used
    client.get(_photo_url(photo, bob, size="1600"))
    assert len(calls) == 1
    assert len(list((image_cache.root() / "vetoed").iterdir())) == 1


def test_two_users_never_share_a_blurred_copy(alice, bob, photo, named):
    marta, _pablo = named
    for user in (alice, bob):
        vetoes.veto(user, marta)
        user.refresh_from_db()
    boxes = vetoes.faces_to_blur(alice, photo)
    names = {image_cache.vetoed_name("1-1", boxes, user, "400") for user in (alice, bob)}
    assert len(names) == 2


# ---------------------------------------------------------------------------
# Writing and cleaning the cache
# ---------------------------------------------------------------------------


def test_concurrent_writes_never_leave_half_a_file():
    payloads = [bytes([index]) * 200_000 for index in range(8)]
    threads = [
        threading.Thread(target=image_cache.get_or_create, args=("faces/race.jpg", lambda p=p: p))
        for p in payloads
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert (image_cache.root() / "faces" / "race.jpg").read_bytes() in payloads
    assert [p.name for p in (image_cache.root() / "faces").iterdir()] == ["race.jpg"]


def test_an_unwritable_cache_still_serves_the_image(settings, tmp_path):
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("x")
    settings.CACHE_DIR = blocker
    assert image_cache.get_or_create("faces/a.jpg", lambda: b"jpeg") == b"jpeg"


def test_cleanup_deletes_old_versions_and_keeps_the_size(settings, alice, photo, named):
    marta, _pablo = named
    face = photo.faces.first()
    image_cache.face_avatar(face)
    faces = image_cache.root() / "faces"
    old = faces / f"{face.pk}-0.1.2.3.4.jpg"
    old.write_bytes(b"old")
    gone = faces / "99999-1.1.1.1.1.jpg"
    gone.write_bytes(b"gone")
    leftover = faces / ".half.jpg.tmp"
    leftover.write_bytes(b"half")
    os.utime(leftover, (time.time() - 7200, time.time() - 7200))
    vetoes.veto(alice, marta)
    alice.refresh_from_db()
    blurred = image_cache.blurred(
        f"{photo.pk}-{photo.image_version}",
        images.thumb_path(photo.file_name, 400),
        vetoes.faces_to_blur(alice, photo),
        photo.width,
        alice,
        "400",
    )
    assert image_cache.cleanup() == 3
    assert sorted(p.name for p in faces.iterdir()) == [image_cache.face_name(face).split("/")[1]]
    assert blurred.exists()

    vetoes.lift(alice, marta)  # a new veto version: the blurred copy is no longer current
    assert image_cache.cleanup() == 1 and not blurred.exists()

    for index in range(3):
        entry = faces / f"{face.pk}-{photo.image_version}.{face.x}.{face.y}.{face.w}.{index}.jpg"
        entry.write_bytes(b"x" * 600_000)
        os.utime(entry, (time.time() - 100 + index, time.time() - 100 + index))
    settings.IMAGE_CACHE_MAX_MB = 1
    image_cache.cleanup()
    assert sum(p.stat().st_size for p in faces.iterdir()) <= 1024 * 1024


# ---------------------------------------------------------------------------
# Missing thumbnails
# ---------------------------------------------------------------------------


def test_a_missing_thumbnail_serves_the_other_size_and_is_queued(client, alice, photo):
    images.thumb_path(photo.file_name, 400).unlink()
    client.force_login(alice)
    response = client.get(_photo_url(photo, alice))
    assert response.status_code == 200
    assert _width(response) == 800  # the 1600 px one (the photo is 800 px wide)
    assert response["Cache-Control"] == SHORT
    assert MissingThumbnail.objects.filter(photo=photo).count() == 1
    client.get(_photo_url(photo, alice))
    assert MissingThumbnail.objects.count() == 1  # queued once

    assert thumbnails.regenerate_pending() == 1
    assert images.thumb_path(photo.file_name, 400).exists()
    assert not MissingThumbnail.objects.exists()
    fresh = client.get(_photo_url(photo, alice))
    assert _width(fresh) == 400 and fresh["Cache-Control"] == LONG


def test_without_any_thumbnail_the_original_is_the_last_resort(client, alice, photo):
    for size in (400, 800, 1600):
        images.thumb_path(photo.file_name, size).unlink()
    client.force_login(alice)
    response = client.get(_photo_url(photo, alice, size="1600"))
    assert response.status_code == 200 and response["Cache-Control"] == SHORT


def test_check_thumbnails_counts_and_fixes(photo, capsys):
    images.thumb_path(photo.file_name, 1600).unlink()
    call_command("check_thumbnails")
    assert "Photos without some thumbnail: 1" in capsys.readouterr().out
    assert MissingThumbnail.objects.filter(photo=photo).exists()
    call_command("check_thumbnails", "--fix")
    assert images.thumb_path(photo.file_name, 1600).exists()
    assert thumbnails.check() == (0, 0)


def test_administration_shows_the_photos_without_thumbnails(client, photo):
    admin = make_user("boss", Role.ADMIN)
    client.force_login(admin)
    assert "sin miniaturas" not in client.get(reverse("admin_home")).content.decode()
    thumbnails.queue(photo=photo)
    assert "1 foto sin miniaturas" in client.get(reverse("admin_home")).content.decode()


# ---------------------------------------------------------------------------
# Signing out, prefetch and the service worker
# ---------------------------------------------------------------------------


def test_signing_out_clears_the_browser_cache(client, alice):
    client.force_login(alice)
    response = client.post(reverse("logout"))
    assert response["Clear-Site-Data"] == '"cache"'


def test_the_photo_page_prefetches_its_neighbours(client, alice, photo):
    other = Photo.objects.create(
        scan=photo.scan, file_name=photo.file_name, index=1, width=800, height=600
    )
    client.force_login(alice)
    html = client.get(reverse("photo_detail", args=[photo.pk])).content.decode()
    # The very address the neighbour's own page asks for, or the prefetch would be wasted.
    neighbour = display.url(other, "1600", display.ORIGINAL, user=alice)
    prefetch = re.search(r'data-prefetch="([^"]*)"', html).group(1)
    assert neighbour in prefetch
    page = client.get(reverse("photo_detail", args=[other.pk])).content.decode()
    assert f'src="{neighbour}"' in page or f'data-src="{neighbour}"' in page


def test_the_service_worker_keeps_versioned_images_and_forgets_them(client):
    script = client.get("/sw.js").content.decode()
    assert 'const IMAGE_CACHE = "phototag-images"' in script
    assert "IMAGE_CACHE_ENTRIES = 1500" in script
    assert '"clear-images"' in script
    assert "faces" in script and "/image/" in script
