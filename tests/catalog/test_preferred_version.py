"""The photo page opens on the user's preferred version, the gallery's, and keeps it across
edits (photo-page-preferred-version.md)."""

import logging

import cv2
import numpy as np
import pytest
from django.urls import reverse
from django.utils import translation

from catalog import presenters
from catalog.models import PhotoVariant
from catalog.services import variant_storage

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture(autouse=True)
def fresh_aspects(monkeypatch):
    monkeypatch.setattr(presenters, "_aspect_fits", {})


def variant(photo, kind, engine="fake", size=(800, 600)):
    """A version of `photo` stored for real, `size` = (width, height)."""
    width, height = size
    ok, data = cv2.imencode(".jpg", np.full((height, width, 3), 90, np.uint8))
    key, total = variant_storage.store(data.tobytes(), kind)
    return PhotoVariant.objects.create(
        photo=photo, kind=kind, engine=engine, image_key=key, size=total
    )


def prefer(user, colour=False, restored=False):
    user.gallery_colorized, user.gallery_restored = colour, restored
    user.save(update_fields=["gallery_colorized", "gallery_restored"])
    return user


def display(photo, user):
    colorize = presenters.colorize_context(photo, user)
    restore = presenters.restore_context(photo, user)
    return presenters.default_display(photo, user, colorize, restore)


def frame(content):
    return content.split('id="photo-frame"', 1)[0].rsplit("<div", 1)[1]


def viewer_src(content):
    return content.split('id="photo-viewer"', 1)[1].split('<img src="', 1)[1].split('"', 1)[0]


def edit_page(client, photo, **headers):
    return client.get(
        reverse("photo_detail", args=[photo.pk]), {"edit": "1"}, **headers
    ).content.decode()


# --- default_display ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("colour", "restored", "kinds", "expected"),
    [
        (False, False, ("colorized", "restored"), "original"),
        (True, False, ("colorized", "restored"), "color"),
        (False, True, ("colorized", "restored"), "restored"),
        (True, True, ("colorized", "restored"), "color"),  # colour wins
        (True, True, ("restored",), "restored"),
        (True, False, ("restored",), "original"),
        (False, True, ("colorized",), "original"),
        (True, True, (), "original"),
    ],
)
def test_default_display(photo, alice, colour, restored, kinds, expected):
    for kind in kinds:
        variant(photo, kind)
    prefer(alice, colour, restored)

    assert display(photo, alice) == expected


def test_the_newest_colour_version_is_shown_as_in_the_gallery(client, photo, alice):
    variant(photo, "colorized", engine="old")
    newest = variant(photo, "colorized", engine="new")
    client.force_login(prefer(alice, colour=True))

    content = edit_page(client, photo)

    current = content.split(f'id="photo-color-{newest.pk}"', 1)[1].split(">", 1)[0]
    assert "data-current" in current and "aria-hidden" not in current


def test_a_version_of_another_shape_is_skipped(photo, alice, caplog):
    variant(photo, "colorized", size=(600, 600))
    variant(photo, "restored")
    prefer(alice, colour=True, restored=True)

    with caplog.at_level(logging.WARNING, logger="catalog.presenters"):
        assert display(photo, alice) == "restored"
        assert display(photo, alice) == "restored"

    assert caplog.text.count("event=variant_aspect_mismatch") == 1  # once per variant


def test_a_version_within_one_percent_is_kept(photo, alice):
    variant(photo, "colorized", size=(804, 600))  # 0.5 % wider
    prefer(alice, colour=True)

    assert display(photo, alice) == "color"


# --- The photo page -----------------------------------------------------------------------


def test_the_page_opens_on_the_colour_version_with_cataloguing(client, photo, alice):
    variant(photo, "colorized")
    client.force_login(prefer(alice, colour=True))

    content = edit_page(client, photo)

    assert "show-color" in frame(content) and "is-variant-view" not in frame(content)
    assert 'class="photo-layout"' in content  # not the look-only layout
    assert 'class="face-box' in content and 'id="photo-tabpanel-info"' in content
    assert "propose_add_face" in content or 'id="add-face-form"' in content
    assert viewer_src(content).startswith(reverse("color_image", args=[photo.pk, "1600"]))
    switch = content.split("color-switch", 1)[1].split("</nav>", 1)[0]
    assert 'data-active="color"' in switch


def test_the_immersive_view_opens_on_it_too(client, photo, alice):
    variant(photo, "restored")
    client.force_login(prefer(alice, restored=True))

    content = client.get(reverse("photo_detail", args=[photo.pk])).content.decode()

    assert 'id="photo-immersive"' in content
    stage = content.split("data-viewer-content data-color-frame", 1)[0].rsplit("<div", 1)[1]
    assert "show-restored" in stage and "is-variant-view" not in stage


def test_an_edit_answers_with_the_same_version(client, photo, alice):
    variant(photo, "colorized")
    client.force_login(prefer(alice, colour=True))
    face = photo.faces.first()

    content = client.post(
        reverse("propose_identity", args=[face.pk]),
        {"name": "Rosa", "selected_face": face.pk},
        HTTP_HX_REQUEST="true",
    ).content.decode()

    assert 'id="photo-workspace"' in content
    assert "show-color" in frame(content) and "is-variant-view" not in frame(content)


def test_the_version_view_is_unchanged(client, photo, alice):
    variant(photo, "colorized")
    client.force_login(prefer(alice, colour=True))

    content = client.get(
        reverse("photo_detail", args=[photo.pk]), {"edit": "1", "v": "color"}
    ).content.decode()

    assert 'class="photo-layout color-mode"' in content
    assert "show-color" in frame(content) and "is-variant-view" in frame(content)
    assert 'id="photo-tabpanel-info"' not in content


def test_without_the_preferences_the_original_is_shown(client, photo, alice):
    variant(photo, "colorized")
    variant(photo, "restored")
    client.force_login(alice)

    content = edit_page(client, photo)

    assert "show-color" not in frame(content) and "show-restored" not in frame(content)
    assert viewer_src(content).startswith(reverse("photo_image", args=[photo.pk, "1600"]))


def test_the_switch_choice_is_honoured_on_the_next_edit(client, photo, alice):
    variant(photo, "colorized")
    client.force_login(prefer(alice, colour=True))
    face = photo.faces.first()

    content = client.post(
        reverse("propose_identity", args=[face.pk]),
        {"name": "Rosa", "selected_face": face.pk},
        HTTP_HX_REQUEST="true",
        HTTP_X_PHOTO_DISPLAY="original",
    ).content.decode()

    assert "show-color" not in frame(content) and "show-restored" not in frame(content)


def test_a_choice_the_photo_lacks_is_ignored(client, photo, alice):
    variant(photo, "colorized")
    client.force_login(prefer(alice, colour=True))

    content = edit_page(client, photo, HTTP_X_PHOTO_DISPLAY="restored")

    assert "show-color" in frame(content) and "show-restored" not in frame(content)


# --- The strip of nearby photos and the neighbours' prefetch -----------------------------


def neighbour(photo):
    from catalog.models import Photo

    return Photo.objects.create(
        scan=photo.scan, file_name=photo.file_name, index=1, width=800, height=600
    )


def strip(content):
    return content.split('class="photo-strip"', 1)[1].split("</nav>", 1)[0]


def prefetch(content):
    return content.split('data-prefetch="', 1)[1].split('"', 1)[0]


def test_the_strip_and_the_prefetch_show_the_preferred_version(client, photo, alice):
    other = neighbour(photo)
    variant(other, "restored")
    coloured = variant(other, "colorized")
    client.force_login(prefer(alice, colour=True, restored=True))

    content = edit_page(client, photo)

    assert reverse("color_image", args=[other.pk, "400"]) in strip(content)
    assert reverse("restored_image", args=[other.pk, "400"]) not in strip(content)
    assert reverse("photo_image", args=[photo.pk, "400"]) in strip(content)  # no version
    # The same URL the neighbour's page uses: its image is already in the cache.
    other_page = edit_page(client, other)
    stage = presenters.stage_urls(other, alice, coloured)["1600"]
    assert stage.replace("&", "&amp;") in other_page
    assert prefetch(content) == stage.replace("&", "&amp;")


def test_the_strip_shows_the_restored_version_when_chosen(client, photo, alice):
    other = neighbour(photo)
    variant(other, "restored")
    client.force_login(prefer(alice, restored=True))

    content = edit_page(client, photo)

    assert reverse("restored_image", args=[other.pk, "400"]) in strip(content)
    assert reverse("restored_image", args=[other.pk, "1600"]) in prefetch(content)


def test_without_preferences_the_strip_shows_originals(client, photo, alice):
    other = neighbour(photo)
    variant(other, "colorized")
    client.force_login(alice)

    content = edit_page(client, photo)

    assert reverse("photo_image", args=[other.pk, "400"]) in strip(content)
    assert reverse("color_image", args=[other.pk, "400"]) not in content
