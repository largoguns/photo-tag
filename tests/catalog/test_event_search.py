"""Existing events in the description box of the event forms: the list of each type
(catalog/services/event_search.py) and the box itself (_event_description.html)."""

import datetime
import re

import numpy as np
import pytest
from django.urls import reverse
from django.utils import translation

from catalog.models import EventType, Face, Person, Photo, PhotoEvent, Proposal
from catalog.services import event_search, selection_events, vetoes
from scanner.services import scene_v2
from tests.catalog.test_photo_origin import make_scan
from tests.helpers import add_event

pytestmark = pytest.mark.django_db
HOTEL = "Hotel Príncipe Sol - Torremolinos"


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture
def holidays(db):
    return EventType.objects.get(name="Vacaciones")


def new_photo(year=None, precision=Photo.DatePrecision.YEAR):
    photo = make_scan((), photos=1).photos.get()
    if year:
        photo.date_value, photo.date_precision = datetime.date(year, 1, 1), precision
        photo.save()
    return photo


def with_event(event_type, description, *years):
    photos = [new_photo(year) for year in years]
    for photo in photos:
        add_event(photo, event_type, description)
    return photos


def names(options):
    return [option.row.description for option in options]


def fetch(client, event_type, photo=None):
    params = {"type": event_type.pk, **({"photo": photo.pk} if photo else {})}
    return client.get(reverse("event_descriptions"), params).content.decode()


def rows(html):
    return re.findall(r'data-option-label="([^"]*)"', html)


def test_only_the_specific_events_of_the_type_with_years_and_counts(client, holidays, boda, alice):
    with_event(holidays, HOTEL, 1992, 1992)
    with_event(holidays, "Conil", 1991, 1992, None)
    with_event(holidays, "", 1992)
    with_event(boda, "Luis y Ana", 1992)
    (gone,) = with_event(holidays, "Descartada", 1992)
    Photo.objects.filter(pk=gone.pk).update(discarded=True)
    client.force_login(alice)
    html = fetch(client, holidays)
    assert sorted(rows(html)) == ["Conil", HOTEL]
    assert 'data-years="1992"' in html and "1992 · 2 fotos" in html
    assert 'data-years="1991–1992"' in html and "1991–1992 · 3 fotos" in html
    assert "data-suggested" not in html and "data-year-warning" not in html
    # The form's select is sent with its own name.
    same = client.get(reverse("event_descriptions"), {"event_type": holidays.pk})
    assert rows(same.content.decode()) == rows(html)


def test_no_list_for_a_catch_all_or_new_type(client, holidays, alice):
    with_event(holidays, HOTEL, 1992)
    EventType.objects.filter(pk=holidays.pk).update(is_catch_all=True)
    client.force_login(alice)
    assert rows(fetch(client, holidays)) == []
    response = client.get(reverse("event_descriptions"), {"event_type": "new"})
    assert response.status_code == 200 and rows(response.content.decode()) == []


def test_login_required(client, holidays):
    assert client.get(reverse("event_descriptions"), {"type": holidays.pk}).status_code == 302


def test_the_photos_year_goes_before_the_rest_and_others_warn(client, holidays, alice):
    with_event(holidays, "Conil", 2001)
    with_event(holidays, HOTEL, 1985)
    with_event(holidays, "Sin fecha", None)
    client.force_login(alice)
    html = fetch(client, holidays, new_photo(1985))
    assert rows(html) == [HOTEL, "Conil", "Sin fecha"]
    assert re.findall(r'data-year-warning="([^"]*)"', html) == [
        "Este evento es de 2001 y la foto es de 1985"
    ]
    assert rows(fetch(client, holidays)) == ["Conil", HOTEL, "Sin fecha"]  # newest first


def test_a_decade_has_no_year_to_warn_about(holidays, alice):
    with_event(holidays, HOTEL, 1992)
    photo = new_photo(1980, Photo.DatePrecision.DECADE)
    (option,) = event_search.options(holidays, alice, photo)
    assert option.year_warning == ""


def test_the_events_of_the_same_moment_are_suggested_first(client, holidays, alice):
    (seen,) = with_event(holidays, HOTEL, 1985)
    with_event(holidays, "Conil", 1992)
    photo = new_photo(1992)
    scene = np.zeros(1280, dtype=np.float32)
    scene[0] = 1  # the same scene in both
    Photo.objects.filter(pk__in=[photo.pk, seen.pk]).update(
        scene_embedding=scene_v2.to_bytes(scene)
    )
    client.force_login(alice)
    html = fetch(client, holidays, photo)
    assert rows(html) == [HOTEL, "Conil"]
    assert html.count(" data-suggested") == 2  # the heading and one row
    assert html.index("Sugeridos para esta foto") < html.index(HOTEL)
    # A generic event of the type does not hide them; the event it already has is not one.
    event = add_event(photo, holidays, "")
    assert event_search.options(holidays, alice, photo)[0].suggested
    PhotoEvent.objects.filter(pk=event.pk).delete()
    add_event(photo, holidays, HOTEL)
    assert not any(o.suggested for o in event_search.options(holidays, alice, photo))


def test_vetoed_photos_neither_count_nor_show(client, holidays, alice, bob):
    shown, hidden = with_event(holidays, HOTEL, 1992, 1995)
    (only,) = with_event(holidays, "Conil", 1992)
    marta = Person.objects.create(display_name="Marta")
    for photo in (hidden, only):
        Face.objects.create(photo=photo, x=0, y=0, w=50, h=50, person=marta)
    Photo.objects.filter(pk=hidden.pk).update(sharpness=99)  # would be the cover
    vetoes.veto(alice, marta)
    (option,) = event_search.options(holidays, alice)
    assert (option.row.description, option.row.photo_count) == (HOTEL, 1)
    assert option.row.years == "1992" and option.row.cover["pk"] == shown.pk
    assert sorted(names(event_search.options(holidays, bob))) == ["Conil", HOTEL]
    # «Añadir a uno existente» of the selection sheet reads the same events.
    assert [e.row.description for e in selection_events.existing_events(alice)] == [HOTEL]


def test_a_photo_of_an_unreviewed_scan_is_not_found(client, holidays, alice):
    photo = new_photo()
    photo.scan.__class__.objects.filter(pk=photo.scan_id).update(reviewed=False)
    client.force_login(alice)
    response = client.get(reverse("event_descriptions"), {"type": holidays.pk, "photo": photo.pk})
    assert response.status_code == 404


def test_the_box_is_a_combobox(client, holidays, alice, admin_user):
    photo = new_photo()
    client.force_login(alice)
    page = client.get(reverse("photo_detail", args=[photo.pk]), {"edit": 1, "panel": "event"})
    client.force_login(admin_user)
    batch = client.get(reverse("batch_tag"), {"ids": photo.pk})
    for html in (page.content.decode(), batch.content.decode()):
        box = re.search(r"<input[^>]*data-event-combobox[^>]*>", html, re.S).group(0)
        for attribute in ('role="combobox"', 'aria-autocomplete="list"', 'aria-expanded="false"'):
            assert attribute in box
        list_id = re.search(r'aria-controls="([^"]+)"', box).group(1)
        assert re.search(rf'<ul[^>]*id="{list_id}"[^>]*role="listbox"', html, re.S)
        assert 'data-create-label="Usar «%s» como evento nuevo"' in box
        assert 'placeholder="Buscar o escribir un evento"' in box
    assert f"?photo={photo.pk}" in page.content.decode()


def test_choosing_an_event_keeps_its_exact_description(client, holidays, alice):
    with_event(holidays, HOTEL, 1992)
    photo = new_photo()
    client.force_login(alice)
    (chosen,) = rows(fetch(client, holidays, photo))
    client.post(
        reverse("propose_event", args=[photo.pk]),
        {"action": "add", "event_type": holidays.pk, "description": chosen},
    )
    proposal = Proposal.objects.get(photo=photo, kind=Proposal.Kind.EVENT)
    assert proposal.value["description"] == HOTEL


def test_an_administrators_choice_joins_the_event(client, holidays, admin_user):
    (old,) = with_event(holidays, HOTEL, 1992)
    photo = new_photo()
    client.force_login(admin_user)
    client.post(
        reverse("propose_event", args=[photo.pk]),
        {"action": "add", "event_type": holidays.pk, "description": HOTEL},
    )
    assert photo.events.get().description_key == old.events.get().description_key
    (option,) = event_search.options(holidays, admin_user)
    assert option.row.photo_count == 2
