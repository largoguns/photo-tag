"""Colour mode on the photo page, its manual correction and the gallery filter."""

import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils import translation

from accounts.models import AuditLog
from catalog.models import Photo
from scanner.services import color
from tests.catalog.test_photo_view import complete, is_view_mode, page  # noqa: F401
from tests.scanner.test_color import desaturate, gray, picture, tint

pytestmark = pytest.mark.django_db
Mode = Photo.ColorMode

SEPIA_METRICS = {"chroma_p90": 21.5, "hue_spread": 1.0, "hue_mean": 68.0, "valid_ratio": 0.99}


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


def set_mode(photo, mode, metrics=None, manual=False):
    Photo.objects.filter(pk=photo.pk).update(
        color_mode=mode, color_metrics=metrics, color_mode_manual=manual
    )
    photo.refresh_from_db()


def badge(content):
    marker = 'class="badge color-mode"'
    if marker not in content:
        return None
    return content.split(marker, 1)[1].split(">", 1)[1].split("<", 1)[0]


# --- Label ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "label"),
    [
        (Mode.SEPIA, "Sepia"),
        (Mode.GRAYSCALE, "B y N"),
        (Mode.TINTED, "Monocromo"),
        (Mode.COLOR, None),
        (Mode.UNKNOWN, None),
    ],
)
def test_monochrome_photos_show_their_label(client, photo, alice, mode, label):
    set_mode(photo, mode)
    client.force_login(alice)

    assert badge(page(client, photo)) == label


def test_the_label_shows_in_view_mode_too(client, complete, alice):  # noqa: F811
    set_mode(complete, Mode.SEPIA, manual=True)
    client.force_login(alice)
    content = page(client, complete)

    assert is_view_mode(content) and badge(content) == "Sepia"
    assert "Modo de color corregido por un administrador" in content


# --- Manual correction ----------------------------------------------------------------


def correct(client, photo, mode, **extra):
    return client.post(reverse("set_color_mode", args=[photo.pk]), {"mode": mode}, **extra)


def test_collaborators_cannot_correct_the_mode(client, photo, alice):
    client.force_login(alice)

    assert 'id="color-mode-sheet"' not in page(client, photo)
    assert correct(client, photo, Mode.SEPIA).status_code == 403
    photo.refresh_from_db()
    assert photo.color_mode == Mode.UNKNOWN and not photo.color_mode_manual


def test_administrators_see_the_correction_sheet(client, photo, admin_user):
    set_mode(photo, Mode.COLOR, SEPIA_METRICS)
    client.force_login(admin_user)
    content = page(client, photo, edit="1")

    assert 'data-open-sheet="color-mode-sheet"' in content
    sheet = content.split('id="color-mode-sheet"', 1)[1].split("</dialog>", 1)[0]
    assert 'value="auto"' in sheet and "Sepia" in sheet  # what the detection says
    for mode in (Mode.COLOR, Mode.SEPIA, Mode.TINTED, Mode.GRAYSCALE):
        assert f'value="{mode}"' in sheet
    assert f'value="{Mode.UNKNOWN}"' not in sheet


def test_an_administrator_corrects_the_mode(client, photo, admin_user):
    client.force_login(admin_user)

    response = correct(client, photo, Mode.GRAYSCALE, HTTP_HX_REQUEST="true")

    assert response.status_code == 200 and badge(response.content.decode()) == "B y N"
    photo.refresh_from_db()
    assert photo.color_mode == Mode.GRAYSCALE and photo.color_mode_manual
    entry = AuditLog.objects.get(action="photo.color_mode")
    assert entry.user == admin_user and entry.details == {"mode": "grayscale"}


def test_a_correction_survives_reclassifying(client, photo, admin_user):
    client.force_login(admin_user)
    correct(client, photo, Mode.SEPIA)

    call_command("classify_color", "--all")

    photo.refresh_from_db()
    assert photo.color_mode == Mode.SEPIA and photo.color_mode_manual
    assert photo.color_metrics["chroma_p90"] < 6  # the file is grey: metrics refreshed


def test_automatic_goes_back_to_the_detected_mode(client, photo, admin_user):
    set_mode(photo, Mode.GRAYSCALE, SEPIA_METRICS, manual=True)
    client.force_login(admin_user)

    correct(client, photo, "auto")

    photo.refresh_from_db()
    assert photo.color_mode == Mode.SEPIA and not photo.color_mode_manual


def test_automatic_measures_the_file_when_never_classified(client, photo, admin_user):
    set_mode(photo, Mode.SEPIA, None, manual=True)
    client.force_login(admin_user)

    correct(client, photo, "auto")

    photo.refresh_from_db()
    assert photo.color_mode == Mode.GRAYSCALE and not photo.color_mode_manual
    assert photo.color_metrics is not None


@pytest.mark.parametrize("mode", [Mode.UNKNOWN, "purple", ""])
def test_invalid_modes_change_nothing(client, photo, admin_user, mode):
    set_mode(photo, Mode.SEPIA)
    client.force_login(admin_user)

    correct(client, photo, mode)

    photo.refresh_from_db()
    assert photo.color_mode == Mode.SEPIA and not photo.color_mode_manual
    assert not AuditLog.objects.filter(action="photo.color_mode").exists()


@pytest.mark.parametrize(
    "image",
    [gray(picture()), tint(picture(), 8, 20), tint(picture(), -5, -18), desaturate(picture(), 0.2)],
)
def test_stored_metrics_give_the_same_mode(image):
    result = color.classify(image)

    assert color.decide(result.metrics) == result.mode


# --- Gallery ----------------------------------------------------------------------------


def gallery(client, **params):
    return client.get(reverse("gallery"), params).content.decode()


def test_gallery_filters_by_color_mode(client, photo, alice):
    sepia = Photo.objects.create(scan=photo.scan, file_name="s.jpg", index=1, width=8, height=6)
    set_mode(sepia, Mode.SEPIA)
    client.force_login(alice)

    content = gallery(client, color="sepia")

    assert f"/photos/{sepia.pk}/" in content and f"/photos/{photo.pk}/" not in content
    assert 'id="sheet-color"' in content and "Borrar filtros" in content
    chip = content.split('data-open-sheet="sheet-color"', 1)[1].split("</button>", 1)[0]
    assert "Sepia" in chip


def test_an_unknown_color_value_does_not_filter(client, photo, alice):
    client.force_login(alice)

    content = gallery(client, color="purple")

    assert f"/photos/{photo.pk}/" in content
    chip = content.split('data-open-sheet="sheet-color"', 1)[1].split("</button>", 1)[0]
    assert "Modo de color" in chip
