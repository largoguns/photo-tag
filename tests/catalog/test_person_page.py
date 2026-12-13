"""Person page: actions as buttons, «Editar datos» and «Más opciones»
(person-page-redesign.md)."""

import re
from html.parser import HTMLParser

import pytest
from django.conf import settings as django_settings
from django.urls import reverse
from django.utils import translation

from catalog.models import Person
from catalog.services import life_dates, person_details


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture
def paco(db):
    return Person.objects.create(display_name="Paco")


def _page(client, user, person):
    client.force_login(user)
    return client.get(reverse("person_detail", args=[person.pk])).content.decode()


def _section(content, marker, end):
    return content.split(marker, 1)[1].split(end, 1)[0]


class _DialogsInTabs(HTMLParser):
    """Counts the <dialog> elements inside an element with data-person-tab."""

    VOID = {"input", "img", "br", "hr", "meta", "link", "source", "wbr", "use", "path"}

    def __init__(self):
        super().__init__()
        self.stack, self.found = [], 0  # stack: whether each open element is in a tab

    def handle_starttag(self, tag, attrs):
        if tag in self.VOID:
            return
        inside = bool(self.stack and self.stack[-1])
        if tag == "dialog" and inside:
            self.found += 1
        self.stack.append(inside or "data-person-tab" in dict(attrs))

    def handle_endtag(self, tag):
        if tag not in self.VOID and self.stack:
            self.stack.pop()


# --- Header -----------------------------------------------------------------------------


def test_header_has_the_actions_as_buttons_and_no_menu(client, alice, paco):
    content = _page(client, alice, paco)
    assert "person-menu" not in content and "more_vert" not in content
    actions = _section(content, 'class="person-actions"', "</div>")
    assert "Crear vídeo" in actions and "Ver árbol" in actions and "Editar datos" in actions
    assert 'data-open-sheet="sheet-person-data"' in actions


def test_a_pet_has_no_video_and_sees_its_relations(client, alice, paco):
    paco.is_pet = True
    paco.save()
    actions = _section(_page(client, alice, paco), 'class="person-actions"', "</div>")
    assert "Crear vídeo" not in actions and "Ver relaciones" in actions and "mode=social" in actions


def test_the_data_line_starts_with_the_sex(client, alice, paco):
    person_details.set_sex(alice, paco, "male")
    line = _section(_page(client, alice, paco), 'class="person-life', "</p>")
    assert "Masculino" in line
    paco.is_pet = True
    paco.save()
    assert "Macho" in _section(_page(client, alice, paco), 'class="person-life', "</p>")


def test_open_date_proposals_have_a_chip_that_opens_the_dates(client, alice, paco):
    life_dates.propose(alice, paco, "birth", "year", "1950")
    chips = _section(_page(client, alice, paco), 'class="chips person-chips"', "</ul>")
    assert "Fecha propuesta · vota" in chips and 'data-sheet-focus="life-dates"' in chips


# --- «Editar datos» ---------------------------------------------------------------------


def test_the_data_sheet_holds_every_form_and_no_dialog_is_in_a_tab(client, admin_user, paco):
    content = _page(client, admin_user, paco)
    sheet = _section(content, 'id="sheet-person-data"', "</dialog>")
    for view in (
        "set_honorific",
        "person_rename",
        "set_sex",
        "propose_life_date",
        "add_nickname",
        "set_pet",
    ):
        assert reverse(view, args=[paco.pk]) in sheet, view
    assert "Hecho" in sheet and 'role="switch"' in sheet
    for gone in ('id="sheet-name"', 'id="sheet-nicknames"', 'data-person-tab-button="nicknames"'):
        assert gone not in content
    parser = _DialogsInTabs()
    parser.feed(content)
    assert parser.found == 0
    timeline = re.findall(r'data-person-tab="timeline".*?</section>', content, re.S)
    assert not any("person-sex" in part or "life-dates" in part for part in timeline)


def test_saving_the_sex_keeps_the_sheet_open_and_updates_the_header(client, alice, paco):
    url = reverse("person_detail", args=[paco.pk])
    client.force_login(alice)
    response = client.post(reverse("set_sex", args=[paco.pk]), {"sex": "female", "next": url})
    assert response.url == f"{url}?sheet=data&section=person-data-sex"
    content = client.get(response.url).content.decode()
    assert 'id="sheet-person-data"' in content
    opening = _section(content, 'id="sheet-person-data"', ">")
    assert "data-autoopen" in opening and 'data-autoopen-section="person-data-sex"' in opening
    assert "Femenino" in _section(content, 'class="person-life', "</p>")


def test_a_family_form_of_the_tab_goes_back_without_the_sheet(client, alice, paco):
    url = reverse("person_detail", args=[paco.pk])
    client.force_login(alice)
    response = client.post(
        reverse("add_relationship", args=[paco.pk]),
        {"name": "Luis", "role": "sibling", "next": url, "from_tab": "1"},
    )
    assert response.url == url


# --- Tabs -------------------------------------------------------------------------------


def test_family_is_a_phone_tab_and_there_is_no_nicknames_tab(client, alice, paco):
    person_details.add_nickname(alice, paco, "Pico")
    tabs = _section(_page(client, alice, paco), 'class="person-tabs"', "</div>")
    assert 'data-person-tab-button="nicknames"' not in tabs
    assert re.search(r'class="mobile-only" data-person-tab-button="family"', tabs)


def test_a_remembered_tab_that_is_gone_falls_back_to_photos():
    js = (django_settings.BASE_DIR / "static" / "js" / "app.js").read_text()
    tabs = js.split("function personTab(", 1)[1].split("\n  }\n", 1)[0]
    assert 'name = "photos"' in tabs and "sessionStorage" in js.split("PERSON_TAB_KEY", 1)[1]


# --- «Más opciones» ---------------------------------------------------------------------


def test_a_collaborator_can_veto_but_not_merge_or_delete(client, alice, paco):
    more = _section(_page(client, alice, paco), 'class="person-more"', "</section>")
    assert reverse("person_veto", args=[paco.pk]) in more
    assert "admin_merge" not in more and "Fusionar" not in more and "Eliminar persona" not in more


def test_an_admin_sees_the_three_options(client, admin_user, paco):
    more = _section(_page(client, admin_user, paco), 'class="person-more"', "</section>")
    assert "Vetar" in more and "Fusionar con otra persona" in more and "Eliminar persona" in more


def test_on_your_own_person_there_is_no_veto(client, alice, admin_user, paco):
    paco.user = admin_user
    paco.save()
    more = _section(_page(client, admin_user, paco), 'class="person-more"', "</section>")
    assert reverse("person_veto", args=[paco.pk]) not in more and "Eliminar persona" in more
    paco.user = alice
    paco.save()
    assert 'class="person-more"' not in _page(client, alice, paco)
