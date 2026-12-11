"""The photo view after fix-photo-view-ui and photo-view-edit-redesign: one toolbar for
everyone, framing and «Mejorar» only for administrators, the arrows over the photo and the
drawn-face dialog."""

import pytest
from django.urls import reverse

from catalog import presenters
from catalog.models import Photo
from catalog.services import colorize_jobs
from tests.catalog.test_colorize_views import fake_engine, mono  # noqa: F401
from tests.catalog.test_gallery_navigation import photos  # noqa: F401
from tests.catalog.test_photo_view import complete, is_view_mode, page, spanish  # noqa: F401


def actions(content):
    return content.split('class="photo-toolbar"', 1)[1].split('<div class="photo-frame', 1)[0]


# --- Permissions ----------------------------------------------------------------------------


def test_collaborators_cannot_restore_colorize_or_rotate(client, mono, alice):  # noqa: F811
    client.force_login(alice)
    posts = [
        (reverse("restore_box", args=[mono.pk]), {"preset": "auto"}),
        (reverse("restore_preview", args=[mono.pk]), {"preset": "auto"}),
        (reverse("colorize_box", args=[mono.pk]), {"saturation": "1"}),
        (reverse("rotate_photo", args=[mono.pk]), {"direction": "left"}),
        (reverse("color_delete", args=[mono.pk]), {}),
        (reverse("restored_delete", args=[mono.pk]), {}),
    ]
    for url, data in posts:
        assert client.post(url, data).status_code == 403, url
    job = colorize_jobs.enqueue(alice, mono)
    assert client.post(reverse("colorize_cancel", args=[job.pk])).status_code == 403
    assert client.get(reverse("colorize_box", args=[mono.pk])).status_code == 403

    mono.refresh_from_db()
    assert not mono.pending_rotation


def test_collaborators_still_see_and_download(client, photo, alice):
    client.force_login(alice)

    assert client.get(reverse("photo_detail", args=[photo.pk])).status_code == 200
    assert client.get(reverse("photo_download", args=[photo.pk])).status_code == 200


# --- The actions bar ------------------------------------------------------------------------


def test_a_collaborator_has_the_catalog_and_output_tools(client, mono, alice):  # noqa: F811
    client.force_login(alice)
    content = page(client, mono, edit="1")
    bar = actions(content)

    for present in (
        'data-action="draw-face" aria-pressed="false"',
        '"story-sheet"',
        "data-share-photos",
    ):
        assert present in bar
    assert f'href="{reverse("photo_download", args=[mono.pk])}" download' in bar
    for absent in ("photo-improve-menu", 'name="direction"', "crop", "delete"):
        assert absent not in bar
    assert 'class="version-boxes"' not in content
    assert 'data-open-sheet="color-mode-sheet"' not in content


def test_an_administrator_also_frames_improves_and_deletes(client, mono, admin_user):  # noqa: F811
    client.force_login(admin_user)
    content = page(client, mono, edit="1")
    bar = actions(content)

    for present in ('value="left"', 'value="right"', '"photo-improve-menu"'):
        assert present in bar
    assert reverse("crop_photo", args=[mono.pk]) in bar and "Borrar foto" in bar
    assert bar.index("Borrar foto") > bar.index("data-share-photos")  # at the far right
    # Restaurar, Colorear and «Modo de color» are in «Mejorar ▾».
    menu = content.split('id="photo-improve-menu"', 1)[1].split("</dialog>", 1)[0]
    for sheet in ('"restore-sheet"', '"colorize-sheet"', '"color-mode-sheet"'):
        assert sheet in menu


def test_the_old_toolbar_and_buttons_are_gone(client, mono, admin_user):  # noqa: F811
    Photo.objects.filter(pk=mono.pk).update(needs_restore=True)
    client.force_login(admin_user)
    content = page(client, mono, edit="1")

    assert reverse("next_uncataloged") not in content  # «Sin catalogar»
    assert 'data-action="open-viewer"' not in content  # «Ampliar»: a tap on the photo
    assert "colorize-start" not in content  # «Generar versión en color» under the photo
    assert "¿Restaurarla?" not in content and "restore-suggestion" not in content


def test_restore_context_has_no_suggestion(mono, admin_user):  # noqa: F811
    Photo.objects.filter(pk=mono.pk).update(needs_restore=True)
    mono.refresh_from_db()

    context = presenters.restore_context(mono, admin_user)

    assert "suggestion" not in context and context["can_generate"]
    assert not presenters.restore_context(mono, None)["can_generate"]


# --- Drawing a face -----------------------------------------------------------------------


@pytest.mark.parametrize("admin", [True, False])
def test_the_drawn_face_is_confirmed_in_a_dialog(client, photo, alice, admin_user, admin):
    client.force_login(admin_user if admin else alice)
    content = page(client, photo, edit="1")

    dialog = content.split('<dialog class="draw-dialog" id="add-face-dialog"', 1)[1]
    dialog = dialog.split("</dialog>", 1)[0]
    assert 'aria-labelledby="add-face-title"' in dialog and 'id="add-face-form"' in dialog
    assert "data-draw-confirm" in dialog and 'data-action="cancel-draw"' in dialog
    assert ("Añadir cara" if admin else "Proponer cara") in dialog
    assert content.count('class="draw-handle"') == 4
    assert "Arrastra sobre la foto para dibujar el recuadro de la cara." in content


def test_the_colour_version_has_no_drawing(client, mono, admin_user):  # noqa: F811
    colorize_jobs.enqueue(admin_user, mono)
    colorize_jobs.run_next()
    client.force_login(admin_user)

    content = page(client, mono, v="color")

    assert 'id="add-face-dialog"' not in content


# --- Previous / next arrows ---------------------------------------------------------------


def test_arrows_only_where_there_is_a_photo(client, photos, alice):  # noqa: F811
    a, b, c, d = photos  # gallery order: b, a, d, c
    client.force_login(alice)

    def arrows(item):
        content = page(client, item, g="", edit="1")
        return ("photo-nav-prev" in content, "photo-nav-next" in content, content)

    assert arrows(b)[:2] == (False, True)
    prev, nxt, content = arrows(a)
    assert (prev, nxt) == (True, True)
    assert 'aria-label="Foto anterior"' in content and 'aria-label="Foto siguiente"' in content
    assert f'href="{reverse("photo_detail", args=[d.pk])}?edit=1&amp;g=" rel="next"' in content
    assert arrows(c)[:2] == (True, False)


# --- Immersive view -----------------------------------------------------------------------


def test_the_immersive_view_offers_restoring_only_to_administrators(
    client,
    complete,  # noqa: F811
    alice,
    admin_user,
):
    client.force_login(alice)
    content = page(client, complete)
    assert is_view_mode(content) and 'data-open-sheet="restore-sheet"' not in content

    client.force_login(admin_user)
    content = page(client, complete)
    assert is_view_mode(content) and 'data-open-sheet="restore-sheet"' in content
