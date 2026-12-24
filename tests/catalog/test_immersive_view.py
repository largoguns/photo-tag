"""Immersive view of complete photos and the fade between the original and its colour
version (docs/spec/screens.md, «Modo vista»; docs/spec/colorize.md, 4.1)."""

import datetime

import pytest
from django.urls import reverse
from django.utils import translation

from catalog.models import Photo
from catalog.services import colorize_jobs
from scanner.services import colorize
from tests.catalog.test_colorize_jobs import FakeEngine, another_photo
from tests.catalog.test_photo_view import complete, is_view_mode, page  # noqa: F401

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture(autouse=True)
def fake_engine(settings, monkeypatch):
    monkeypatch.setattr(colorize, "ENGINES", {"fake": FakeEngine})
    settings.COLORIZE_ENGINE = "fake"


@pytest.fixture
def colorized(complete, alice):  # noqa: F811
    Photo.objects.filter(pk=complete.pk).update(color_mode=Photo.ColorMode.SEPIA)
    complete.refresh_from_db()
    colorize_jobs.enqueue(alice, complete)
    job = colorize_jobs.run_next()
    job.refresh_from_db()
    return job.variant


def dated(precision, value):
    return Photo(date_value=value, date_precision=precision)


# --- Short date -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("language", "precision", "value", "short", "long"),
    [
        ("es", "exact", datetime.date(1985, 6, 12), "12 jun 1985", "12 de junio de 1985"),
        ("en", "exact", datetime.date(1985, 6, 12), "12 Jun 1985", "June 12, 1985"),
        ("es", "year", datetime.date(1985, 1, 1), "1985", "1985"),
        ("en", "year", datetime.date(1985, 1, 1), "1985", "1985"),
        ("es", "decade", datetime.date(1980, 1, 1), "años 80", "Década de 1980"),
        ("en", "decade", datetime.date(1980, 1, 1), "1980s", "1980s"),
        ("es", "decade", datetime.date(2000, 1, 1), "años 00", "Década de 2000"),
        ("en", "decade", datetime.date(2000, 1, 1), "2000s", "2000s"),
    ],
)
def test_short_and_long_dates(language, precision, value, short, long):
    photo = dated(precision, value)
    with translation.override(language):
        assert photo.date_short() == short
        assert photo.date_long() == long


def test_no_date_no_label():
    photo = dated("", None)
    assert photo.date_short() == "" and photo.date_long() == ""


# --- Which view -----------------------------------------------------------------------


def test_a_complete_photo_opens_full_screen(client, complete, alice):  # noqa: F811
    client.force_login(alice)
    response = client.get(reverse("photo_detail", args=[complete.pk]))
    content = response.content.decode()

    assert "catalog/photo_view.html" in [t.name for t in response.templates]
    assert is_view_mode(content)
    # No app bar nor navigation bar; black theme colour.
    assert 'class="top-app-bar"' not in content and 'class="nav-bar"' not in content
    assert '<meta name="theme-color" content="#000000">' in content
    assert 'class="immersive-page' in content
    # Top bar: «Atrás», the short date (the long one for screen readers) and «Información».
    bar = content.split('class="immersive-bar"', 1)[1].split("</header>", 1)[0]
    assert "data-immersive-back" in bar and f'href="{reverse("gallery")}?focus=' in bar
    assert '<time datetime="1992-06-14" title="14 de junio de 1992"' in bar
    assert 'aria-label="14 de junio de 1992">14 jun 1992</time>' in bar
    assert 'aria-controls="immersive-info"' in bar
    # The floating actions: share and edit (delete is for administrators).
    actions = content.split('class="immersive-actions"', 1)[1].split("</nav>", 1)[0]
    assert "data-share-photos" in actions and "?edit=1" in actions
    assert "Borrar" not in actions
    # The information panel starts closed and holds the photo's details.
    info = content.split('id="immersive-info"', 1)[1]
    assert info.split(">", 1)[0].count("inert") == 1
    assert 'class="photo-facts"' in info and "Casa · Sevilla" in info
    # No full-screen viewer: the view zooms by itself.
    assert 'id="photo-viewer"' not in content


@pytest.mark.parametrize("params", [{"edit": "1"}, {"edit": "1", "v": "color"}])
def test_edit_always_opens_the_editor(client, complete, alice, params):  # noqa: F811
    client.force_login(alice)
    response = client.get(reverse("photo_detail", args=[complete.pk]), params)

    assert "catalog/photo.html" in [t.name for t in response.templates]
    assert not is_view_mode(response.content.decode())


def test_an_incomplete_photo_opens_in_view_mode_too(client, photo, alice):
    """photo-view-edit-redesign.md 2: «Ver» is the default; the chip leads to «Editar»."""
    client.force_login(alice)
    content = page(client, photo)

    assert is_view_mode(content) and 'data-action="draw-face"' not in content
    assert 'class="incomplete-chip"' in content


def test_neighbours_are_there_to_swipe(client, complete, alice):  # noqa: F811
    following = another_photo(complete, 1)
    client.force_login(alice)
    content = page(client, complete)
    root = content.split('id="photo-immersive"', 1)[1].split(">", 1)[0]

    assert f'data-next-url="{reverse("photo_detail", args=[following.pk])}?g="' in root
    assert "data-prev-url" not in root  # the first photo
    assert f'data-gallery-url="{reverse("gallery")}?focus={complete.pk}"' in root


def test_administrators_delete_with_confirmation(client, complete, admin_user):  # noqa: F811
    client.force_login(admin_user)
    content = page(client, complete)
    actions = content.split('class="immersive-actions"', 1)[1].split("</nav>", 1)[0]

    assert reverse("admin_photo_delete", args=[complete.pk]) in actions
    assert "data-confirm=" in actions and "Borrar" in actions


# --- Colour version -------------------------------------------------------------------


def test_the_immersive_view_holds_both_versions(client, colorized, alice):
    photo = colorized.photo
    client.force_login(alice)
    content = page(client, photo)

    stage = content.split("data-viewer-content", 1)[0].rsplit("<div", 1)[1]
    assert "show-color" in stage  # the best version first
    assert reverse("photo_image_kind", args=[photo.pk, "1600", "original"]) in content
    assert reverse("photo_image_kind", args=[photo.pk, "1600", "color"]) in content
    color = content.split('class="photo-color"', 1)[1].split(">", 1)[0]
    assert 'loading="eager"' in color and 'aria-hidden="true"' not in color
    # The compact switch is in the top bar, not again in the information panel.
    bar = content.split('class="immersive-bar"', 1)[1].split("</header>", 1)[0]
    assert "color-switch compact" in bar and 'data-color-version="color"' in bar
    assert content.count("color-switch") == bar.count("color-switch")


def test_v_color_starts_with_the_colour_version(client, colorized, alice):
    photo = colorized.photo
    client.force_login(alice)
    content = page(client, photo, v="color")

    assert is_view_mode(content)
    assert 'class="immersive color-on"' in content
    stage = content.split("data-viewer-content", 1)[0].rsplit("<div", 1)[1]
    assert "show-color" in stage
    original = content.split('class="photo-original"', 1)[1].split(">", 1)[0]
    assert 'aria-hidden="true"' in original
    assert 'data-active="color"' in content


def test_the_editor_frame_keeps_both_images_across_swaps(client, colorized, alice):
    photo = colorized.photo
    client.force_login(alice)
    full = page(client, photo, edit="1")
    partial = client.get(
        reverse("photo_detail", args=[photo.pk]), {"v": "color"}, HTTP_HX_REQUEST="true"
    ).content.decode()

    for content in (full, partial):
        frame = content.split('id="photo-frame"', 1)[1].split('class="draw-rect"', 1)[0]
        assert f'id="photo-image-{photo.pk}-{photo.image_version}" hx-preserve' in frame
        assert f'id="photo-color-{colorized.pk}" hx-preserve' in frame
    # The HTMX request for the colour version answers with it (the rest of the page follows
    # the switch); actions (POST) still answer with the original.
    assert 'class="photo-layout color-mode"' in partial
    assert "Coloreada automáticamente" in partial
    assert 'class="photo-layout color-mode"' not in full


def test_the_colour_box_keeps_out_the_switch(client, colorized, alice):
    """The switch is on the page (the top bar, or above the boxes when editing): the box,
    swapped by itself, never holds it (docs/spec/restore.md, three versions)."""
    photo = colorized.photo
    client.force_login(alice)
    url = reverse("colorize_box", args=[photo.pk])

    inside = client.get(url, {"in": "view"}, HTTP_HX_REQUEST="true").content.decode()
    editor = client.get(url, HTTP_HX_REQUEST="true").content.decode()

    assert "color-switch" not in inside and "in=view" in inside
    assert "color-switch" not in editor and "in=view" not in editor
    assert content_has_one_switch(page(client, photo, edit="1"))


def content_has_one_switch(content):
    # The desktop tab «Versiones» repeats it on purpose (docs/spec/desktop-layout.md, 2.2).
    if 'id="photo-tabpanel-versions"' in content:
        start = content.index('id="photo-tabpanel-versions"')
        content = content[:start] + content[content.index("</section>", start) :]
    return content.count('class="segmented color-switch"') == 1
