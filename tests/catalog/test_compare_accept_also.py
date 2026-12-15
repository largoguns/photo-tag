"""«Sí, es este evento» also takes the similar photo's date and place
(docs/spec compare-accept-date-location.md)."""

import datetime
import re

import pytest
from django.urls import reverse

from catalog.models import EventType, Location, Photo, Proposal, Scan
from tests.helpers import add_event

pytestmark = pytest.mark.django_db
Kind = Proposal.Kind


def make_photo(name, **fields):
    scan = Scan.objects.create(reviewed=True, sha256=name.ljust(64, "0"), file_name=f"{name}.jpg")
    return Photo.objects.create(
        scan=scan, file_name=f"{name}.jpg", index=0, width=800, height=600, **fields
    )


def dated(photo, year, precision=Photo.DatePrecision.YEAR, month=1, day=1):
    Photo.objects.filter(pk=photo.pk).update(
        date_value=datetime.date(year, month, day), date_precision=precision
    )
    photo.refresh_from_db()
    return photo


@pytest.fixture
def scene(db, boda):
    """My photo (nothing) and two with «Boda · Luis y Ana»: 1973 in the park, 1975 at home."""
    park = Location.objects.create(name="Parque de María Luisa", name_key="parque de maria luisa")
    home = Location.objects.create(name="Casa de la abuela", name_key="casa de la abuela")
    mine = make_photo("mine")
    refs = []
    for index, (year, place) in enumerate([(1973, park), (1975, home)]):
        ref = dated(make_photo(f"wed{index}", location=place), year)
        add_event(ref, boda, "Luis y Ana")
        refs.append(ref)
    return mine, refs, park, home


def compare(client, photo, ref, event_type):
    return client.get(
        reverse("photo_compare", args=[photo.pk]),
        {"field": "event", "ref": ref.pk, "event_type": event_type.pk, "description": "Luis y Ana"},
    ).content.decode()


def item(content, index):
    """The «También» chips of the index-th similar photo, in the actions bar."""
    parts = content.split("data-compare-also-group")[1:]
    return parts[index].split('class="compare-buttons"')[0]


def checkbox(html, name):
    found = re.search(
        rf'<input type="checkbox" class="visually-hidden" form="compare-accept" '
        rf'name="{name}"[^>]*>',
        html,
        re.S,
    )
    return found.group(0) if found else None


# --- photo_compare ------------------------------------------------------------------------


def test_empty_photo_offers_both_ticked_per_similar_photo(client, scene, alice, boda):
    mine, refs, park, home = scene
    client.force_login(alice)
    content = compare(client, mine, refs[0], boda)
    first, second = item(content, 0), item(content, 1)
    assert "1973" in first and "Parque de María Luisa" in first
    assert "checked" in checkbox(first, "with_date") and "disabled" not in checkbox(
        first, "with_date"
    )
    assert f'value="{park.pk}" data-also="location" checked' in checkbox(first, "with_location")
    assert (
        'name="date_precision" value="year"' in first and 'name="date_year" value="1973"' in first
    )
    # The second photo: its own values, disabled until the pager shows it.
    assert "1975" in second and "Casa de la abuela" in second
    assert "disabled" in checkbox(second, "with_date")
    assert "disabled" in checkbox(second, "with_location")
    assert re.search(r'name="date_year" value="1975" disabled', second)
    assert 'id="compare-accept"' in content
    assert "Sí, con fecha y lugar</button>" in content  # both ticked on the first photo


def test_same_value_hidden_and_different_value_unticked_with_now(client, scene, alice, boda):
    mine, refs, park, _home = scene
    Photo.objects.filter(pk=mine.pk).update(location=park)
    dated(mine, 1975)
    client.force_login(alice)
    content = compare(client, mine, refs[0], boda)
    first = item(content, 0)
    assert checkbox(first, "with_location") is None  # same place
    assert "checked" not in checkbox(first, "with_date")
    assert "ahora: 1975" in first
    second = item(content, 1)
    assert checkbox(second, "with_date") is None  # same year
    assert "checked" not in checkbox(second, "with_location")
    assert "ahora: Parque de María Luisa" in second


def test_a_catch_all_event_offers_the_date_unticked(client, scene, alice, boda):
    mine, refs, park, _home = scene
    EventType.objects.filter(pk=boda.pk).update(is_catch_all=True)
    boda.refresh_from_db()
    client.force_login(alice)
    first = item(compare(client, mine, refs[0], boda), 0)
    assert "checked" not in checkbox(first, "with_date")
    assert f'value="{park.pk}" data-also="location" checked' in checkbox(first, "with_location")


def test_an_open_date_proposal_of_mine_leaves_the_date_unticked(client, scene, alice, boda):
    mine, refs, _park, _home = scene
    Proposal.objects.create(
        photo=mine, kind=Kind.DATE, author=alice, value={"precision": "year", "year": 1990}
    )
    client.force_login(alice)
    first = item(compare(client, mine, refs[0], boda), 0)
    assert "checked" not in checkbox(first, "with_date")


def test_a_photo_with_nothing_shows_no_also_row(client, scene, alice, boda):
    mine, refs, _park, _home = scene
    Photo.objects.filter(pk__in=[r.pk for r in refs]).update(location=None, date_value=None)
    client.force_login(alice)
    content = compare(client, mine, refs[0], boda)
    assert "compare-also" not in content


# --- propose_event --------------------------------------------------------------------------


def accept(client, photo, boda, **extra):
    data = {"event_type": boda.pk, "description": "Luis y Ana", "suggested": "1", **extra}
    return client.post(reverse("propose_event", args=[photo.pk]), data, follow=True)


def kinds(photo):
    return sorted(Proposal.objects.filter(photo=photo).values_list("kind", flat=True))


def test_date_and_location_make_three_proposals(client, scene, alice, boda):
    mine, _refs, park, _home = scene
    client.force_login(alice)
    response = accept(
        client,
        mine,
        boda,
        with_date="1",
        date_precision="year",
        date_year="1973",
        with_location=str(park.pk),
    )
    assert kinds(mine) == sorted([Kind.EVENT, Kind.DATE, Kind.LOCATION])
    date = Proposal.objects.get(photo=mine, kind=Kind.DATE)
    assert date.value["year"] == 1973 and date.value["precision"] == "year"
    assert Proposal.objects.get(photo=mine, kind=Kind.LOCATION).location == park
    assert "Propuesto: evento, fecha y ubicación" in response.content.decode()


def test_an_exact_date_is_proposed_as_such(client, scene, alice, boda):
    mine, _refs, _park, _home = scene
    client.force_login(alice)
    accept(
        client,
        mine,
        boda,
        with_date="1",
        date_precision="exact",
        date_year="1973",
        date_date="1973-05-12",
    )
    value = Proposal.objects.get(photo=mine, kind=Kind.DATE).value
    assert (value["year"], value["month"], value["day"]) == (1973, 5, 12)


def test_without_the_extras_only_the_event(client, scene, alice, boda):
    mine, _refs, _park, _home = scene
    client.force_login(alice)
    accept(client, mine, boda, date_precision="year", date_year="1973")  # not ticked
    assert kinds(mine) == [Kind.EVENT]


def test_an_invalid_exact_date_saves_nothing(client, scene, alice, boda):
    mine, _refs, park, _home = scene
    client.force_login(alice)
    response = accept(
        client,
        mine,
        boda,
        with_date="1",
        date_precision="exact",
        date_year="1973",
        date_date="",
        with_location=str(park.pk),
    )
    assert kinds(mine) == []
    assert "Indica la fecha completa." in response.content.decode()


def test_a_disabled_or_unknown_location_is_ignored(client, scene, alice, boda):
    mine, _refs, park, _home = scene
    Location.objects.filter(pk=park.pk).update(active=False)
    client.force_login(alice)
    accept(client, mine, boda, with_location=str(park.pk))
    accept(client, make_photo("other"), boda, with_location="999999")
    assert kinds(mine) == [Kind.EVENT]
    assert not Proposal.objects.filter(kind=Kind.LOCATION).exists()


def test_without_suggested_the_extras_are_ignored(client, scene, alice, boda):
    mine, _refs, park, _home = scene
    client.force_login(alice)
    client.post(
        reverse("propose_event", args=[mine.pk]),
        {
            "event_type": boda.pk,
            "with_date": "1",
            "date_precision": "year",
            "date_year": "1973",
            "with_location": str(park.pk),
        },
    )
    assert kinds(mine) == [Kind.EVENT]


def test_next_returns_there(client, scene, alice, boda):
    mine, _refs, park, _home = scene
    client.force_login(alice)
    response = client.post(
        reverse("propose_event", args=[mine.pk]),
        {
            "event_type": boda.pk,
            "suggested": "1",
            "with_location": str(park.pk),
            "next": reverse("gallery"),
        },
    )
    assert response.status_code == 302 and response["Location"] == reverse("gallery")
    assert kinds(mine) == sorted([Kind.EVENT, Kind.LOCATION])
