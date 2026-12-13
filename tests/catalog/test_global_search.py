"""The desktop frame (docs/spec/desktop-layout.md, phase 1): the global search, the
drawer's links and badges, and the dialog sizes."""

import pytest
from django.urls import reverse

from catalog.models import EventType, Location, Person
from catalog.services import global_search, vetoes
from catalog.services.names import name_key
from tests.helpers import add_event
from tests.videos.conftest import make_photo

pytestmark = pytest.mark.django_db


def _place(name, locality=""):
    return Location.objects.create(name=name, name_key=name_key(name), locality=locality)


def _sections(user, query):
    return {section.key: section for section in global_search.search(user, query)}


def test_people_by_name_without_accents_or_case(alice):
    ines = Person.objects.create(display_name="Inés Martín")
    Person.objects.create(display_name="Tomás")
    found = _sections(alice, "INES")
    assert [hit.label for hit in found["people"].hits] == ["Inés Martín"]
    assert found["people"].hits[0].url == reverse("person_detail", args=[ines.pk])
    assert found["people"].gallery_url == f"{reverse('gallery')}?person={ines.pk}"


def test_vetoed_people_are_left_out_only_for_who_vetoed(alice, bob):
    rosa = Person.objects.create(display_name="Rosa")
    vetoes.veto(alice, rosa)
    assert "people" not in _sections(alice, "rosa")
    assert [hit.label for hit in _sections(bob, "rosa")["people"].hits] == ["Rosa"]


def test_at_most_five_of_each_kind(alice):
    for number in range(8):
        Person.objects.create(display_name=f"Ana {number}")
        _place(f"Casa de Ana {number}")
    found = _sections(alice, "ana")
    assert len(found["people"].hits) == global_search.LIMIT
    assert len(found["places"].hits) == global_search.LIMIT


def test_needs_two_letters(alice):
    Person.objects.create(display_name="Ana")
    assert global_search.search(alice, "a") == []
    assert global_search.search(alice, " á ") == []
    assert global_search.search(alice, "an")


def test_events_with_their_photo_count_and_places(alice, data_dirs):
    boda = EventType.objects.get(name="Boda")
    boda.subjects = EventType.Subjects.NONE
    boda.save()
    for index in range(2):
        add_event(make_photo(index=index), boda, "Boda de Rocío")
    _place("Playa de Rocío", locality="Huelva")
    found = _sections(alice, "rocio")
    hit = found["events"].hits[0]
    assert hit.label == "Boda de Rocío"
    assert "2 fotos" in hit.hint
    assert hit.url.startswith(reverse("event_detail", args=[boda.pk]))
    assert f"event={boda.pk}" in found["events"].gallery_url
    place = found["places"].hits[0]
    assert (place.label, place.hint) == ("Playa de Rocío", "Huelva")
    assert "location=" in place.url


def test_view_renders_the_options_and_needs_a_session(client, alice):
    Person.objects.create(display_name="Inés")
    url = reverse("global_search")
    assert client.get(url, {"q": "ines"}).status_code == 302
    client.force_login(alice)
    html = client.get(url, {"q": "ines"}).content.decode()
    assert 'role="option"' in html and "Inés" in html
    assert "Ver todo en la galería" in html
    assert "Nada encontrado" in client.get(url, {"q": "zzzz"}).content.decode()
    assert client.get(url, {"q": "i"}).content.decode().strip() == ""


def test_admin_alerts_badge_only_for_administrators(client, alice, admin_user, monkeypatch):
    from catalog import context_processors

    monkeypatch.setattr(context_processors, "admin_alert_count", lambda user: 3)
    url = reverse("nav_admin_alerts")
    client.force_login(alice)
    assert client.get(url).status_code == 403
    client.force_login(admin_user)
    assert 'class="nav-badge">3<' in client.get(url).content.decode()
    monkeypatch.setattr(context_processors, "admin_alert_count", lambda user: 0)
    assert client.get(url).content == b""


def test_drawer_links_search_and_level_label(client, alice, admin_user):
    client.force_login(alice)
    html = client.get(reverse("persons")).content.decode()
    assert 'class="nav-brand"' in html
    assert reverse("quiz_home") in html and "Para ti" in html
    assert 'id="global-search"' in html and reverse("global_search") in html
    assert "top-upload" in html and "Subir fotos" in html
    assert "user-card-text" in html and "Nivel " in html
    assert reverse("nav_admin_alerts") not in html
    client.force_login(admin_user)
    html = client.get(reverse("persons")).content.decode()
    assert reverse("nav_admin_alerts") in html


def test_dialog_sizes(client, alice):
    """Tools over the photo or the person open as a side panel; long processes wide."""
    person = Person.objects.create(display_name="Inés")
    client.force_login(alice)
    html = client.get(reverse("person_detail", args=[person.pk])).content.decode()
    assert 'class="sheet sheet-side" id="sheet-person-data"' in html
    html = client.get(reverse("gallery")).content.decode()
    assert "sheet sheet-wide filter-sheet" in html
    assert "fab fab-upload" in html
