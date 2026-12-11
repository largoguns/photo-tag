"""«Ver» and «Editar» (photo-view-edit-redesign.md): every photo opens in «Ver», with the
incomplete chip when something is missing; editing keeps its mode across photos; the links
that lead to cataloguing open «Editar»; the view's bar, the editing toolbar rendered once,
the version chooser, every dialog where it can open, and downloading a version."""

import datetime
import re
from html.parser import HTMLParser

import pytest
from django.urls import reverse
from django.utils import translation

from catalog import presenters
from catalog.models import EventType, Face, Location, Person, Photo, PhotoVariant, Proposal, Scan
from catalog.services import questions, variant_storage, voting
from catalog.services.names import name_key
from scanner.services import images
from tests.helpers import add_event

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture
def complete(photo):
    for index, face in enumerate(photo.faces.order_by("x")):
        person = Person.objects.create(display_name=f"Persona {index}")
        Face.objects.filter(pk=face.pk).update(person=person)
    home = Location.objects.create(name="Casa", name_key=name_key("Casa"))
    Photo.objects.filter(pk=photo.pk).update(
        status=Photo.Status.CATALOGED,
        date_value=datetime.date(1992, 6, 14),
        date_precision=Photo.DatePrecision.EXACT,
        location=home,
    )
    add_event(photo, EventType.objects.get(name="Boda"))
    photo.refresh_from_db()
    return photo


@pytest.fixture
def three(photo):
    """The fixture photo with one before and one after it in the gallery."""
    others = []
    for index in (1, 2):
        others.append(
            Photo.objects.create(
                scan=photo.scan, file_name=photo.file_name, index=index, width=800, height=600
            )
        )
    return [photo, *others]


@pytest.fixture
def with_color(photo):
    """A colour version stored as a real file (the download reads it)."""
    data = images.photo_path(photo.file_name).read_bytes()
    key, size = variant_storage.store(data, "colorized")
    PhotoVariant.objects.create(
        photo=photo, kind="colorized", engine="zhang2016", image_key=key, size=size
    )
    return photo


def get(client, photo, **params):
    return client.get(reverse("photo_detail", args=[photo.pk]), params).content.decode()


def is_view(content):
    return 'id="photo-immersive"' in content


# --- 2 · «Ver» by default and the incomplete indicator -------------------------------------


def test_every_photo_opens_in_view_mode_complete_or_not(client, photo, complete, alice):
    client.force_login(alice)
    assert is_view(get(client, complete))
    Photo.objects.filter(pk=photo.pk).update(status=Photo.Status.PENDING, location=None)
    assert is_view(get(client, photo))
    assert not is_view(get(client, photo, edit="1"))


def test_an_incomplete_photo_shows_the_chip_and_the_dot(client, photo, alice):
    client.force_login(alice)
    content = get(client, photo)
    chip = content.split('class="incomplete-chip"', 1)[1].split("</a>", 1)[0]
    assert "Incompleta" in chip and "Completar →" in chip and "?edit=1" in chip
    assert "2 caras sin identificar y falta el evento…" in chip
    assert 'class="edit-dot" role="img" aria-label="Foto incompleta"' in content


def test_a_complete_photo_shows_neither(client, complete, alice):
    client.force_login(alice)
    content = get(client, complete)
    assert "incomplete-chip" not in content and "edit-dot" not in content


def test_the_summary_names_at_most_two_things_in_order(photo, complete, bob):
    assert presenters.missing_summary(complete, False, 0) == ""
    assert presenters.missing_summary(complete, False, 2) == "2 preguntas abiertas"
    assert presenters.missing_summary(complete, True, 1) == (
        "1 pregunta abierta y propuestas por votar"
    )
    Photo.objects.filter(pk=complete.pk).update(date_value=None, location=None)
    complete.refresh_from_db()
    assert presenters.missing_summary(complete, True, 0) == "falta la fecha y falta el lugar…"


# --- 1.1 · Editing keeps its mode across photos -------------------------------------------


def test_prev_next_and_strip_keep_editing_only_when_editing(client, three, alice):
    client.force_login(alice)
    middle = three[1]
    viewing = presenters.photo_context(middle, alice)
    editing = presenters.photo_context(middle, alice, editing=True)
    for url in (
        viewing["prev_url"],
        viewing["next_url"],
        *[i["url"] for i in viewing["photo_strip"]],
    ):
        assert "edit=1" not in url
    for url in (
        editing["prev_url"],
        editing["next_url"],
        *[i["url"] for i in editing["photo_strip"]],
    ):
        assert "edit=1" in url
    content = get(client, middle, edit="1")
    assert re.search(r'data-(prev|next)-url="/photos/\d+/\?edit=1&amp;', content)
    assert "Sigues editando al cambiar de foto" in content


# --- 2 · Links that lead to cataloguing open «Editar» -------------------------------------


def test_cataloguing_links_carry_edit(client, photo, alice, bob):
    face = photo.faces.first()
    questions.ask(bob, photo, "general", "¿Quién hizo la foto?", recipients=[alice])
    client.force_login(alice)
    page = client.get(reverse("questions") + "?box=all").content.decode()
    assert f"{reverse('photo_detail', args=[photo.pk])}?edit=1&amp;panel=questions" in page
    editor = get(client, photo, edit="1")
    assert f"?edit=1&amp;face={face.pk}&amp;ask_face={face.pk}" in editor
    voting.create_proposal(bob, photo, Proposal.Kind.FACE_IDENTITY, face=face, person_name="Ana")
    response = client.get(reverse("next_uncataloged"))
    assert response.status_code == 302 and "edit=1" in response.url


def test_an_action_without_htmx_comes_back_to_the_editor(client, photo, admin_user):
    client.force_login(admin_user)
    face = photo.faces.first()
    response = client.post(
        reverse("propose_identity", args=[face.pk]), {"name": "Rosa", "selected_face": face.pk}
    )
    assert response.status_code == 302 and "edit=1" in response.url


# --- 3 · The view's bar -------------------------------------------------------------------


def bar(content):
    return content.split('class="immersive-actions"', 1)[1].split("</nav>", 1)[0]


def test_the_view_bar_is_share_download_and_edit(client, complete, alice):
    client.force_login(alice)
    content = get(client, complete)
    actions = bar(content)
    for label in ("Compartir", "Descargar", "Editar"):
        assert f"<span>{label}</span>" in actions
    assert "Borrar" not in actions and "immersive-more" not in content
    assert 'id="eye-sheet"' not in content and 'id="ai-chat-sheet"' not in content


def test_administrators_get_delete_apart_in_red(client, complete, admin_user):
    client.force_login(admin_user)
    actions = bar(get(client, complete))
    assert actions.index("immersive-separator") < actions.index("<span>Borrar</span>")
    assert "immersive-action danger" in actions and "data-confirm=" in actions


# --- 4 · One toolbar ----------------------------------------------------------------------


def test_the_tools_are_rendered_once(client, photo, admin_user):
    client.force_login(admin_user)
    content = get(client, photo, edit="1")
    assert content.count('data-action="draw-face"') == 1
    assert content.count(f'action="{reverse("rotate_photo", args=[photo.pk])}"') == 1
    assert content.count(f'action="{reverse("admin_photo_delete", args=[photo.pk])}"') == 1
    assert "status-actions" not in content and "desk-dup" not in content
    assert "Descargar y otras acciones" not in content and "Ver foto" not in content
    switch = content.split('class="mode-switch"', 1)[1].split("</nav>", 1)[0]
    assert "<span>Ver</span>" in switch and 'aria-current="page"' in switch


def test_mejorar_lists_what_the_photo_allows(client, photo, with_color, admin_user):
    client.force_login(admin_user)
    menu = (
        get(client, photo, edit="1").split('id="photo-improve-menu"', 1)[1].split("</dialog>", 1)[0]
    )
    for title in ("Modo de color", "Editar en una IA externa", "Subir versiones hechas fuera"):
        assert title in menu
    assert "Ajustar el color de los ojos" in menu  # it has a colour version


def test_collaborators_get_no_admin_tools(client, photo, alice):
    client.force_login(alice)
    content = get(client, photo, edit="1")
    assert "photo-improve-menu" not in content and "rotate_photo" not in content
    assert 'data-action="draw-face"' in content and 'data-open-sheet="story-sheet"' in content


# --- 1.3 · Every dialog where it can open -------------------------------------------------


class Dialogs(HTMLParser):
    """The ids of the dialogs, those inside a tab panel or a <details>, and the sheets the
    buttons open."""

    def __init__(self):
        super().__init__()
        self.stack, self.ids, self.buried, self.opened = [], [], [], set()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("data-open-sheet"):
            self.opened.add(attrs["data-open-sheet"])
        if tag == "dialog":
            self.ids.append(attrs.get("id"))
            if any(t == "details" or role == "tabpanel" for t, role in self.stack):
                self.buried.append(attrs.get("id"))
        if tag not in ("input", "img", "br", "hr", "meta", "link", "source", "use", "path"):
            self.stack.append((tag, attrs.get("role")))

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break


@pytest.mark.parametrize("edit", ["", "1"])
@pytest.mark.parametrize("who", ["alice", "admin_user"])
def test_every_sheet_has_its_dialog_and_none_is_buried(
    request, client, photo, with_color, edit, who
):
    add_event(photo, EventType.objects.get(name="Boda"))
    client.force_login(request.getfixturevalue(who))
    params = {"edit": edit} if edit else {}
    found = Dialogs()
    found.feed(get(client, photo, **params))
    assert not found.buried, found.buried
    assert len(found.ids) == len(set(found.ids)), found.ids
    assert found.opened <= set(found.ids), found.opened - set(found.ids)


# --- 3.1 · Which version -------------------------------------------------------------------


def test_one_version_shares_and_downloads_at_once(client, photo, alice):
    client.force_login(alice)
    content = get(client, photo)
    assert 'id="photo-version-sheet"' not in content and "data-version-open" not in content
    assert f'data-share-photos="{photo.pk}"' in content
    assert f'href="{reverse("photo_download", args=[photo.pk])}" download' in content


def test_several_versions_ask_which_one_shown_first(client, photo, with_color, alice):
    client.force_login(alice)
    content = get(client, photo, v="color")
    sheet = content.split('id="photo-version-sheet"', 1)[1].split("</dialog>", 1)[0]
    rows = re.findall(r'data-version-choice="(\w+)"', sheet)
    assert rows == ["color", "original"]
    assert "La que se ve por defecto" in sheet and "Tal como se escaneó" in sheet
    assert 'data-version-open="share"' in content and 'data-version-open="download"' in content
    first = sheet.split('data-version-choice="color"', 1)[0].rsplit("<button", 1)[1]
    assert "selected" in first
    original_first = get(client, photo).split('id="photo-version-sheet"', 1)[1]
    assert re.findall(r'data-version-choice="(\w+)"', original_first)[0] == "original"


def test_a_version_downloads_with_the_same_checks(client, photo, with_color, alice):
    url = f"{reverse('download_photos')}?ids={photo.pk}&variant=color"
    assert client.get(url).status_code == 302  # no session: to the login
    client.force_login(alice)
    response = client.get(url)
    assert response.status_code == 200 and response["Content-Type"] == "image/jpeg"
    assert response["Content-Disposition"].startswith("attachment")
    restored = f"{reverse('download_photos')}?ids={photo.pk}&variant=restored"
    assert client.get(restored).status_code == 404  # it has no restored version
    assert client.get(f"{url[:-5]}nonsense").status_code == 404


def test_a_version_of_a_hidden_photo_is_not_given(client, photo, with_color, alice):
    hidden = Scan.objects.create(reviewed=False, sha256="c" * 64, file_name="s.jpg")
    Photo.objects.filter(pk=photo.pk).update(scan=hidden)
    client.force_login(alice)
    url = f"{reverse('download_photos')}?ids={photo.pk}&variant=color"
    assert client.get(url).status_code == 404
