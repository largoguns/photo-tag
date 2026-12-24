"""One service decides which version of a photo is shown (docs/spec/display.md)."""

import logging

import cv2
import numpy as np
import pytest
from django.conf import settings
from django.core.management import call_command
from django.urls import reverse

from catalog.models import Face, Person, Photo, PhotoVariant
from catalog.services import colorize_jobs, display, image_cache, placeholders, variant_storage
from catalog.services import vetoes as vetoes_service
from scanner.services import colorize, recrop
from scanner.services.rotation import apply_pending_rotations
from tests.scanner.test_colorize import ConstantEngine
from tests.scanner.test_recrop import scanned  # noqa: F401

pytestmark = pytest.mark.django_db

LONG = "private, max-age=31536000, immutable"
SHORT = "private, max-age=300"
SHADES = {"colorized": 220, "restored": 40}


def add_variant(photo, kind="colorized", engine="fake", size=(800, 600), shade=None):
    """A stored version of one grey; the photo's columns are not touched."""
    width, height = size
    image = np.full((height, width, 3), shade or SHADES[kind], np.uint8)
    key, total = variant_storage.store(cv2.imencode(".jpg", image)[1].tobytes(), kind)
    return PhotoVariant.objects.create(
        photo=photo, kind=kind, engine=engine, image_key=key, size=total
    )


@pytest.fixture(autouse=True)
def fresh_aspects(monkeypatch):
    monkeypatch.setattr(display, "_aspect_fits", {})


@pytest.fixture
def versions(photo):
    """The photo with a restored and a colour version."""
    add_variant(photo, "restored")
    add_variant(photo, "colorized")
    display.refresh(photo)
    return photo


def shade(response):
    data = b"".join(response.streaming_content) if response.streaming else response.content
    return float(cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR).mean())


def loaded(photo):
    return Photo.objects.select_related("display_variant").get(pk=photo.pk)


def originals(user):
    user.prefer_original = True
    user.save(update_fields=["prefer_original"])
    return user


# --- Which one -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kinds", "expected"),
    [
        ((), "original"),
        (("restored",), "restored"),
        (("colorized",), "color"),
        (("colorized", "restored"), "color"),
        (("restored", "colorized"), "color"),
    ],
)
def test_colour_then_restored_then_original(photo, kinds, expected):
    for kind in kinds:
        add_variant(photo, kind)
    display.refresh(photo)
    assert display.resolve(loaded(photo)).kind == expected == loaded(photo).display_kind


def test_the_newest_of_a_kind(photo):
    add_variant(photo, engine="old")
    newest = add_variant(photo, engine="new")
    display.refresh(photo)
    assert display.resolve(loaded(photo)).variant == newest


def test_a_version_of_another_shape_is_skipped(photo, caplog):
    add_variant(photo, "colorized", size=(600, 600))
    restored = add_variant(photo, "restored", size=(804, 600))  # 0.5 % wider: it fits
    with caplog.at_level(logging.WARNING, logger="catalog"):
        display.refresh(photo)
        display.refresh(photo)
    assert display.resolve(loaded(photo)).variant == restored
    assert display.resolve(loaded(photo), "color").kind == "restored"
    assert display.available(photo) == ("restored", "original")
    assert caplog.text.count("event=variant_aspect_mismatch") == 1  # once per version


def test_who_prefers_the_originals(versions, alice):
    assert display.resolve(loaded(versions), user=alice).kind == "color"
    assert display.resolve(loaded(versions), user=originals(alice)).kind == "original"
    # What is asked for by its name is not a preference.
    assert display.resolve(loaded(versions), "color", user=alice).kind == "color"


def test_a_kind_it_lacks_gives_way_to_the_next(photo):
    assert display.resolve(photo, "color").kind == "original"
    add_variant(photo, "restored")
    assert display.resolve(photo, "color").kind == "restored"
    assert display.resolve(photo, "original").kind == "original"
    with pytest.raises(ValueError):
        display.resolve(photo, "sepia")


def test_no_queries_beyond_the_photo(versions, alice, django_assert_num_queries):
    photo = loaded(versions)
    with django_assert_num_queries(0):
        display.resolve(photo, user=alice)
        display.path(photo, 400, user=alice)
        display.url(photo, 400, user=alice, key="")


def test_a_deleted_version_does_not_leave_the_photo_without_image(versions):
    PhotoVariant.objects.all().delete()  # not through the services
    assert display.resolve(loaded(versions)).kind == "original"
    assert display.stamp(loaded(versions)) == str(versions.image_version)


# --- The columns follow every change -------------------------------------------------------


class FakeEngine(ConstantEngine):
    name = "fake"

    def __init__(self):
        super().__init__(a=25.0, b=15.0)


@pytest.fixture
def engine(settings, monkeypatch):
    monkeypatch.setattr(colorize, "ENGINES", {"fake": FakeEngine})
    settings.COLORIZE_ENGINE = "fake"


@pytest.fixture
def mono(photo, engine):
    Photo.objects.filter(pk=photo.pk).update(color_mode=Photo.ColorMode.GRAYSCALE)
    return loaded(photo)


def colorize_now(user, photo, **options):
    job = colorize_jobs.enqueue(user, photo, **options)
    assert colorize_jobs.run_next() == job
    job.refresh_from_db()
    return job.variant


def test_creating_replacing_and_deleting_a_version_changes_the_stamp(mono, alice, admin_user):
    before = display.stamp(mono)
    variant = colorize_now(alice, mono, saturation=0.5)
    first = display.stamp(loaded(mono))
    assert first != before and loaded(mono).display_variant == variant
    colorize_now(alice, mono, saturation=1.5)
    second = display.stamp(loaded(mono))
    assert second not in (before, first)
    colorize_jobs.delete_variant(variant, admin_user)
    assert display.stamp(loaded(mono)) == before and loaded(mono).display_kind == "original"


def test_restoring_changes_the_stamp(photo, alice):
    job = colorize_jobs.enqueue_restore(alice, photo)
    before = display.stamp(photo)
    colorize_jobs.run_next_restore()
    job.refresh_from_db()
    assert job.status == "done", job.error
    assert loaded(photo).display_kind == "restored" and display.stamp(loaded(photo)) != before


def test_turning_a_photo_goes_back_to_the_original(versions, monkeypatch):
    before = display.stamp(versions)
    Photo.objects.filter(pk=versions.pk).update(pending_rotation=90)
    assert apply_pending_rotations() == 1
    photo = loaded(versions)
    assert photo.display_kind == "original" and photo.display_variant is None
    assert display.stamp(photo) == str(photo.image_version) != before


def test_a_new_crop_goes_back_to_the_original(scanned, admin_user):  # noqa: F811
    photo = scanned
    add_variant(photo, "colorized", size=(photo.width, photo.height))
    display.refresh(photo)
    before = display.stamp(photo)
    assert before.startswith("c")
    recrop.request_crop(
        admin_user, photo, (20, 10, photo.width - 20, photo.height - 10), photo.crop_rect["angle"]
    )
    assert recrop.apply_pending_crops() == 1
    photo = loaded(photo)
    assert photo.display_kind == "original"
    assert display.stamp(photo) == str(photo.image_version) != before


def test_a_new_version_makes_the_placeholder_again(photo):
    placeholders.refresh_stale()
    colour = loaded(photo).ph_color
    add_variant(photo, "colorized", shade=240)
    assert display.refresh(photo) and loaded(photo).ph_version is None
    placeholders.refresh_stale()
    assert loaded(photo).ph_color != colour


def test_the_command_repairs_the_columns(versions, capsys):
    Photo.objects.filter(pk=versions.pk).update(
        display_kind="original", display_variant=None, display_stamp=""
    )
    call_command("display_refresh", "--all")
    assert loaded(versions).display_kind == "color"


# --- The endpoint --------------------------------------------------------------------------


def test_the_image_is_the_best_version(client, versions, alice):
    client.force_login(alice)
    url = display.url(loaded(versions), 400, user=alice)
    response = client.get(url)
    assert abs(shade(response) - 220) < 3 and response["Cache-Control"] == LONG
    old = client.get(f"{url.split('?')[0]}?v={versions.image_version}")
    assert old["Cache-Control"] == SHORT and abs(shade(old) - 220) < 3


def test_a_new_version_is_seen_at_the_same_address(client, versions, alice):
    client.force_login(alice)
    old = display.url(loaded(versions), 400, user=alice)
    add_variant(versions, "colorized", engine="new", shade=150)
    display.refresh(versions)
    assert display.url(loaded(versions), 400, user=alice) != old
    response = client.get(old)
    assert abs(shade(response) - 150) < 3 and response["Cache-Control"] == SHORT


def test_who_prefers_the_originals_gets_them(client, versions, alice):
    client.force_login(originals(alice))
    response = client.get(display.url(loaded(versions), 400, user=alice))
    assert abs(shade(response) - 128) < 3 and response["Cache-Control"] == LONG


def test_vetoed_faces_are_blurred_on_the_version_shown(client, photo, alice):
    noise = np.random.default_rng(1).integers(0, 255, (600, 800, 3), dtype=np.uint8)
    key, size = variant_storage.store(cv2.imencode(".jpg", noise)[1].tobytes(), "colorized")
    PhotoVariant.objects.create(photo=photo, kind="colorized", image_key=key, size=size)
    display.refresh(photo)
    person = Person.objects.create(display_name="Vetada")
    face = photo.faces.order_by("pk").first()
    Face.objects.filter(pk=face.pk).update(person=person)
    vetoes_service.veto(alice, person)
    client.force_login(alice)
    response = client.get(display.url(loaded(photo), "full", user=alice))
    data = b"".join(response.streaming_content) if response.streaming else response.content
    served = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    inside = served[face.y + 20 : face.y + face.h - 20, face.x + 20 : face.x + face.w - 20]
    assert inside.std() < served[400:, 100:400].std() / 2


@pytest.mark.parametrize(("kind", "grey"), [("color", 220), ("restored", 40), ("original", 128)])
def test_each_kind_has_its_address(client, versions, alice, kind, grey):
    client.force_login(alice)
    url = display.url(versions, 400, kind, user=alice)
    assert f"/{kind}/" in url
    response = client.get(url)
    assert abs(shade(response) - grey) < 3 and response["Cache-Control"] == LONG
    assert response["Content-Location"] == url


def test_a_kind_it_lacks_says_what_it_serves(client, photo, alice):
    add_variant(photo, "restored")
    display.refresh(photo)
    client.force_login(alice)
    response = client.get(reverse("photo_image_kind", args=[photo.pk, "400", "color"]))
    assert abs(shade(response) - 40) < 3
    assert "/image/400/restored/" in response["Content-Location"]
    unknown = reverse("photo_image", args=[photo.pk, "400"]) + "sepia/"
    assert client.get(unknown).status_code == 404


def test_every_kind_needs_a_session(client, versions):
    for kind in display.KINDS:
        url = reverse("photo_image_kind", args=[versions.pk, "400", kind])
        assert client.get(url).status_code == 302


@pytest.mark.parametrize(
    ("name", "kind"), [("color_image", "color"), ("restored_image", "restored")]
)
def test_the_old_addresses_redirect(client, versions, alice, name, kind):
    client.force_login(alice)
    response = client.get(reverse(name, args=[versions.pk, "400"]) + "?v=x")
    assert response.status_code == 301
    assert response["Location"] == f"/photos/{versions.pk}/image/400/{kind}/?v=x"


def test_the_header_that_says_the_kind_is_only_for_development(client, versions, alice, settings):
    client.force_login(alice)
    url = display.url(loaded(versions), 400, user=alice)
    settings.DEBUG = False
    assert "X-Display-Kind" not in client.get(url)
    settings.DEBUG = True
    assert client.get(url)["X-Display-Kind"] == "color"


# --- Everything else reads it --------------------------------------------------------------


def test_a_face_is_cut_from_the_version_shown(client, versions, alice):
    face = versions.faces.first()
    client.force_login(alice)
    assert abs(shade(client.get(reverse("face_image", args=[face.pk]))) - 220) < 3
    originals(alice)
    assert abs(shade(client.get(reverse("face_image", args=[face.pk]))) - 128) < 3


def test_the_version_of_a_face_follows_the_stamp(versions):
    face = versions.faces.first()
    old = image_cache.face_version(face, display.stamp(loaded(versions)))
    PhotoVariant.objects.all().delete()
    display.refresh(versions)
    assert image_cache.face_version(face, display.stamp(loaded(versions))) != old


def test_downloads_are_as_shown_unless_the_original_is_asked_for(client, versions, alice):
    client.force_login(alice)
    url = reverse("download_photos")
    assert abs(shade(client.get(url, {"ids": versions.pk})) - 220) < 3
    original = client.get(url, {"ids": versions.pk, "variant": "original"})
    assert abs(shade(original) - 128) < 3


def test_what_is_worked_on_starts_from_the_original():
    """Detecting, comparing, turning, cropping, restoring and colouring read the photo as
    it was scanned (docs/spec/display.md, «El original a propósito»)."""
    folder = settings.BASE_DIR / "scanner" / "services"
    readers = [
        path.name
        for path in folder.rglob("*.py")
        if "display.path(" in path.read_text() or "display.resolve(" in path.read_text()
    ]
    assert readers == []
