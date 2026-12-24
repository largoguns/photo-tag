"""Colour version on the photo page: generate, follow, view, download, delete; gallery."""

import re

import cv2
import numpy as np
import pytest
from django.urls import reverse
from django.utils import translation

from accounts.models import AuditLog
from catalog.models import ColorizeJob, Face, Person, Photo, PhotoVariant
from catalog.services import colorize_jobs, variant_storage, vetoes
from scanner.services import colorize
from tests.catalog.test_colorize_jobs import FakeEngine, another_photo
from tests.catalog.test_photo_view import complete, is_view_mode, page  # noqa: F401

pytestmark = pytest.mark.django_db
Mode = Photo.ColorMode
Status = ColorizeJob.Status


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture(autouse=True)
def fake_engine(settings, monkeypatch):
    monkeypatch.setattr(colorize, "ENGINES", {"fake": FakeEngine})
    settings.COLORIZE_ENGINE = "fake"


@pytest.fixture
def mono(photo):
    Photo.objects.filter(pk=photo.pk).update(color_mode=Mode.SEPIA)
    photo.refresh_from_db()
    return photo


@pytest.fixture
def colorized(mono, alice):
    colorize_jobs.enqueue(alice, mono)
    job = colorize_jobs.run_next()
    job.refresh_from_db()
    assert job.status == Status.DONE
    return job.variant


def box(content):
    if 'id="colorize-box"' not in content:
        return None
    return content.split('id="colorize-box"', 1)[1].split("</dialog>", 1)[0]


# --- The «Generar» button -------------------------------------------------------------


def test_monochrome_photos_offer_a_colour_version(client, mono, alice, admin_user):
    client.force_login(admin_user)

    found = box(page(client, mono))

    assert "Generar versión en color" in found and 'id="colorize-sheet"' in found
    assert 'name="saturation"' in found and 'min="0.5"' in found and 'max="1.5"' in found
    assert 'type="radio" name="engine"' not in found  # a single engine: nothing to choose
    # The retouches, on by default (docs/spec/colorize-engines.md).
    assert 'name="clean" value="1" checked' in found and 'name="skin" value="1" checked' in found


def test_the_button_is_in_view_mode_too(client, complete, alice, admin_user):  # noqa: F811
    Photo.objects.filter(pk=complete.pk).update(color_mode=Mode.GRAYSCALE)
    client.force_login(admin_user)
    content = page(client, complete)

    assert is_view_mode(content) and "Generar versión en color" in content


@pytest.mark.parametrize("mode", [Mode.COLOR, Mode.UNKNOWN])
def test_colour_photos_have_no_button(client, photo, alice, mode):
    Photo.objects.filter(pk=photo.pk).update(color_mode=mode)
    client.force_login(alice)

    assert box(page(client, photo)) is None


def test_no_button_without_an_engine(client, mono, alice, monkeypatch):
    monkeypatch.setattr(colorize, "ENGINES", {})
    client.force_login(alice)

    assert box(page(client, mono)) is None


def test_the_engine_is_chosen_when_there_are_several(
    client, mono, alice, monkeypatch, settings, admin_user
):
    class Other(FakeEngine):
        name = "other"

    monkeypatch.setattr(colorize, "ENGINES", {"fake": FakeEngine, "other": Other})
    settings.COLORIZE_ENGINES = ["fake", "other"]
    client.force_login(admin_user)

    found = box(page(client, mono))

    assert 'name="engine"' in found and 'value="other"' in found


# --- Requesting and following -----------------------------------------------------------


def request_colour(client, photo, **data):
    url = reverse("colorize_box", args=[photo.pk])
    return client.post(url, {"saturation": "1.2", **data}, HTTP_HX_REQUEST="true")


def test_requesting_queues_a_job_and_shows_its_progress(client, mono, alice, admin_user):
    client.force_login(admin_user)

    content = request_colour(client, mono).content.decode()

    job = ColorizeJob.objects.get()
    assert job.requested_by == admin_user and job.options == {
        "saturation": 1.2,
        "clean": True,
        "skin": True,
    }
    assert "en cola (posición 1)" in content and f"?job={job.pk}" in content
    assert 'hx-trigger="every 3s"' in content and "Cancelar" in content


def test_a_bad_request_shows_the_error_and_queues_nothing(client, mono, alice, admin_user):
    client.force_login(admin_user)

    content = request_colour(client, mono, saturation="7").content.decode()

    assert "entre 0,5 y 1,5" in content and not ColorizeJob.objects.exists()


def test_the_sixth_request_is_refused(client, mono, alice, admin_user):
    for index in range(1, 6):
        colorize_jobs.enqueue(admin_user, another_photo(mono, index))
    client.force_login(admin_user)

    content = request_colour(client, mono).content.decode()

    assert "Espera a que terminen" in content
    assert not ColorizeJob.objects.filter(photo=mono).exists()


def test_without_htmx_the_request_goes_back_to_the_photo(client, mono, alice, admin_user):
    client.force_login(admin_user)

    response = client.post(reverse("colorize_box", args=[mono.pk]), {"saturation": "1"})

    assert response.status_code == 302 and ColorizeJob.objects.count() == 1


def test_running_jobs_say_so(client, mono, alice, bob, admin_user):
    job = colorize_jobs.enqueue(alice, mono)
    colorize_jobs.claim_next()
    client.force_login(admin_user)

    found = box(page(client, mono))

    assert "Coloreando la foto" in found and f"?job={job.pk}" in found
    assert 'data-open-sheet="colorize-sheet"' not in page(client, mono)  # one job at a time

    client.force_login(bob)  # colorizing is the administrators' work (fix-photo-view-ui)
    assert box(page(client, mono)) is None


def test_polling_moves_to_the_colour_version_when_done(client, mono, alice, admin_user):
    job = colorize_jobs.enqueue(alice, mono)
    client.force_login(admin_user)
    url = reverse("colorize_box", args=[mono.pk])

    waiting = client.get(url, {"job": job.pk}, HTTP_HX_REQUEST="true")
    assert waiting.status_code == 200 and "en cola" in waiting.content.decode()

    colorize_jobs.run_next()
    done = client.get(url, {"job": job.pk}, HTTP_HX_REQUEST="true")
    url = reverse("photo_detail", args=[mono.pk])
    assert done["HX-Redirect"] == f"{url}?edit=1&v=color&engine=fake"  # the style just made


def test_a_failed_job_shows_its_error_and_lets_retry(client, mono, alice, admin_user):
    job = colorize_jobs.enqueue(alice, mono)
    ColorizeJob.objects.filter(pk=job.pk).update(status=Status.FAILED, error="Tardó demasiado.")
    client.force_login(admin_user)

    found = box(page(client, mono))

    assert "Tardó demasiado." in found and "Generar versión en color" in found


def test_cancelling_from_the_page(client, mono, alice, bob, admin_user):
    job = colorize_jobs.enqueue(alice, mono)
    url = reverse("colorize_cancel", args=[job.pk])

    for collaborator in (bob, alice):  # even who asked for it: administrators only
        client.force_login(collaborator)
        assert client.post(url, HTTP_HX_REQUEST="true").status_code == 403
    client.force_login(admin_user)
    content = client.post(url, HTTP_HX_REQUEST="true").content.decode()

    job.refresh_from_db()
    assert job.status == Status.CANCELLED and 'id="colorize-box"' in content


# --- Viewing the colour version ---------------------------------------------------------


def test_the_original_is_shown_to_who_prefers_it(client, mono, colorized, alice):
    alice.prefer_original = True
    alice.save(update_fields=["prefer_original"])
    client.force_login(alice)
    content = page(client, mono, edit="1")

    assert 'class="segmented color-switch"' in content
    switch = content.split("color-switch", 1)[1].split("</nav>", 1)[0]
    assert 'data-active="original"' in switch
    assert switch.split("?v=color")[0].count('aria-pressed="true"') == 1  # «Original»
    assert "Coloreada automáticamente" not in content
    assert 'class="face-box' in content


def test_the_colour_view_hides_cataloging(client, mono, colorized, alice):
    client.force_login(alice)
    content = page(client, mono, v="color", edit="1")

    assert 'class="photo-layout color-mode"' in content
    assert "Coloreada automáticamente: los colores son una aproximación" in content
    # Both images are in the frame, the colour one shown; the face boxes fade out with the
    # original (CSS), and nothing to catalog.
    frame = content.split('id="photo-frame"', 1)[0].rsplit("<div", 1)[1]
    assert "show-color" in frame
    assert reverse("photo_image_kind", args=[mono.pk, "1600", "color"]) in content
    assert reverse("photo_image_kind", args=[mono.pk, "1600", "original"]) in content
    assert 'data-action="draw-face"' not in content
    assert 'id="event-panel"' not in content and "propose_add_face" not in content
    assert 'class="photo-facts colorized-panel"' in content and "Descargar" in content
    switch = content.split("color-switch", 1)[1].split("</nav>", 1)[0]
    assert switch.split("?v=color", 1)[1].count('aria-pressed="true"') == 1  # «Color»


def test_the_colour_view_without_a_variant_shows_the_original(client, mono, alice):
    client.force_login(alice)
    content = page(client, mono, v="color")

    assert "Coloreada automáticamente" not in content and 'class="face-box' in content


def test_the_colour_image_is_served_with_a_session(client, mono, colorized, alice):
    url = reverse("photo_image_kind", args=[mono.pk, "full", "color"])
    assert client.get(url).status_code == 302  # login first

    client.force_login(alice)
    for size in ("400", "1600", "full"):
        response = client.get(reverse("photo_image_kind", args=[mono.pk, size, "color"]))
        assert response.status_code == 200 and response["Content-Type"] == "image/jpeg"
    data = b"".join(client.get(url).streaming_content)
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    assert image.shape == (mono.height, mono.width, 3)
    assert (
        client.get(reverse("photo_image_kind", args=[mono.pk, "999", "color"])).status_code == 404
    )


def test_no_variant_no_image(client, mono, alice):
    client.force_login(alice)

    # The next version there is, saying which one (docs/spec/display.md).
    response = client.get(reverse("photo_image_kind", args=[mono.pk, "full", "color"]))
    assert response.status_code == 200 and "/original/" in response["Content-Location"]
    assert client.get(reverse("color_download", args=[mono.pk])).status_code == 404


def test_vetoed_faces_are_blurred_in_the_colour_version_too(client, mono, colorized, alice):
    face = mono.faces.first()
    person = Person.objects.create(display_name="Vetada")
    Face.objects.filter(pk=face.pk).update(person=person)
    vetoes.veto(alice, person)
    client.force_login(alice)

    response = client.get(reverse("photo_image_kind", args=[mono.pk, "full", "color"]))

    # The blurred copy (from the image cache), never the colorized file as it is.
    served = b"".join(response.streaming_content) if response.streaming else response.content
    original = variant_storage.path(colorized.image_key).read_bytes()
    assert response.status_code == 200 and served != original


def test_downloading_the_colour_version(client, mono, colorized, alice):
    client.force_login(alice)

    response = client.get(reverse("color_download", args=[mono.pk]))

    assert response.status_code == 200
    # A neutral name (docs/spec/external-versions.md): nothing of the catalogue in it.
    assert re.search(
        r'filename="phototag-[0-9a-f]{10}-color\.jpg"', response["Content-Disposition"]
    )
    assert "attachment" in response["Content-Disposition"]
    entry = AuditLog.objects.get(action="photo.download")
    assert entry.details["color"] is True and entry.details["ids"] == [mono.pk]


def test_deleting_is_for_administrators(client, mono, colorized, bob, alice, admin_user):
    url = reverse("color_delete", args=[mono.pk])

    for collaborator in (bob, alice):  # alice made it, but she is not an administrator
        client.force_login(collaborator)
        assert client.post(url).status_code == 403
    assert PhotoVariant.objects.exists()

    client.force_login(admin_user)
    response = client.post(url)

    assert response.status_code == 302 and response["Location"] == reverse(
        "photo_detail", args=[mono.pk]
    )
    assert not PhotoVariant.objects.exists()


def test_the_delete_button_shows_only_to_who_can(client, mono, colorized, bob, admin_user):
    client.force_login(bob)
    assert "Borrar versión en color" not in page(client, mono, v="color", edit="1")
    client.force_login(admin_user)
    assert "Borrar versión en color" in page(client, mono, v="color", edit="1")


# --- Gallery ----------------------------------------------------------------------------


def test_gallery_filters_colorized_photos_and_marks_them(client, mono, colorized, alice):
    other = another_photo(mono, 1)
    client.force_login(alice)

    content = client.get(reverse("gallery"), {"color": "colorized"}).content.decode()

    assert f"/photos/{mono.pk}/" in content and f"/photos/{other.pk}/" not in content
    assert content.count('class="jitem-color"') == 1
    everything = client.get(reverse("gallery")).content.decode()
    assert everything.count('class="jitem-color"') == 1
    assert "color=colorized" in everything and "Coloreadas" in everything  # the filter option


def test_both_real_engines_are_offered_with_their_labels(
    client, mono, alice, monkeypatch, settings, admin_user
):
    zhang = type("Z", (FakeEngine,), {"name": "zhang2016", "label": "Natural"})
    ddcolor = type("D", (FakeEngine,), {"name": "ddcolor", "label": "Más vivo"})
    monkeypatch.setattr(colorize, "ENGINES", {"zhang2016": zhang, "ddcolor": ddcolor})
    settings.COLORIZE_ENGINE, settings.COLORIZE_ENGINES = "zhang2016", ["zhang2016", "ddcolor"]
    client.force_login(admin_user)

    found = box(page(client, mono))

    assert 'value="zhang2016" checked' in found and 'value="ddcolor">' in found
    assert '<span class="colorize-style-name">Natural</span>' in found
    assert '<span class="colorize-style-name">Más vivo</span>' in found
    request_colour(client, mono, engine="ddcolor")
    assert ColorizeJob.objects.get().engine == "ddcolor"


def test_the_newest_colour_version_is_shown(client, mono, colorized, alice, monkeypatch, settings):
    other = type("O", (FakeEngine,), {"name": "other"})
    monkeypatch.setattr(colorize, "ENGINES", {"fake": FakeEngine, "other": other})
    settings.COLORIZE_ENGINES = ["fake", "other"]
    colorize_jobs.enqueue(alice, mono, engine="other")
    colorize_jobs.run_next()
    client.force_login(alice)

    content = page(client, mono, v="color")

    newest = PhotoVariant.objects.get(engine="other")
    assert PhotoVariant.objects.count() == 2
    assert f"?v=c{newest.pk}-" in content  # the stage shows the newest variant


def test_a_version_keeps_the_tabs_with_its_switch(client, mono, colorized, alice):
    """In «Editar», a colour or restored version keeps the panel's tabs with «Versiones»
    open and its switch, so it is possible to go back to the original; the other tabs open
    the original (cataloguing is done there)."""
    client.force_login(alice)
    content = page(client, mono, v="color", edit="1")
    panels = content.split('data-photo-tab-only="versions"', 1)[1]
    assert 'aria-selected="true" data-photo-tab-button="versions"' in panels
    assert "color-switch" in panels and 'class="photo-facts colorized-panel"' in panels
    original = reverse("photo_detail", args=[mono.pk]) + "?edit=1&amp;"
    for tab in ("info", "stories", "activity"):
        assert f'<a role="tab" href="{original}' in panels
        assert f'data-photo-tab-button="{tab}"' in panels
