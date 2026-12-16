"""«Crear evento» from the gallery selection (docs/spec/event-from-selection.md)."""

import datetime

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from accounts.models import AuditLog
from catalog.models import EventType, Location, Photo, PhotoEvent, Proposal, event_key
from catalog.services import moments, selection_events, voting
from catalog.services import photo_suggestions as ps
from tests.catalog.test_same_moment import at, new_photo
from tests.helpers import add_event

pytestmark = pytest.mark.django_db

Kind = Proposal.Kind


@pytest.fixture
def misc(db):
    return EventType.objects.create(name="Misceláneo", is_catch_all=True, order=99)


@pytest.fixture
def daily(db):
    return EventType.objects.get_or_create(name="Vida diaria")[0]


@pytest.fixture
def seed():
    return at(1.0)


def date(photo, year, precision=Photo.DatePrecision.YEAR):
    Photo.objects.filter(pk=photo.pk).update(
        date_value=datetime.date(year, 1, 1), date_precision=precision
    )
    photo.refresh_from_db()
    return photo


# --- create_for_photos -------------------------------------------------------------


def test_forty_photos_have_no_limit(daily, alice):
    photos = [new_photo() for _ in range(40)]
    result = moments.create_for_photos(alice, photos, daily, "Paseo por el parque")
    assert len(result.proposed) == 40
    assert Proposal.objects.filter(kind=Kind.EVENT).count() == 40


def test_open_done_and_other_photos_are_skipped(daily, alice, bob, monkeypatch):
    fresh, opened, done, broken = (new_photo() for _ in range(4))
    voting.create_proposal(
        bob, opened, Kind.EVENT, event_type=daily, value={"description": "paseo"}
    )
    add_event(done, daily, " Paseo ")
    real = voting.create_proposal

    def create(user, photo, *args, **kwargs):
        if photo.pk == broken.pk:
            raise ValidationError("no")
        return real(user, photo, *args, **kwargs)

    monkeypatch.setattr(voting, "create_proposal", create)
    result = moments.create_for_photos(alice, [fresh, opened, done, broken], daily, "Paseo")
    assert result.proposed == [fresh]
    assert (result.skipped_open, result.skipped_done, result.skipped_other) == (1, 1, 1)
    message = result.selection_message(alice, "Vida diaria — Paseo", existing=True)
    assert message.startswith("Añadida 1 foto a «Vida diaria — Paseo»")
    assert "1 ya lo tenía" in message


def test_the_date_and_place_only_where_missing(daily, alice):
    place = Location.objects.create(name="Sevilla")
    dated, undated = date(new_photo(), 1980), new_photo()
    Photo.objects.filter(pk=dated.pk).update(location=place)
    dated.refresh_from_db()
    moments.create_for_photos(
        alice, [dated, undated], daily, "Paseo", date=("year", 1985), location=place
    )
    assert set(Proposal.objects.filter(kind=Kind.DATE).values_list("photo_id", flat=True)) == {
        undated.pk
    }
    assert set(Proposal.objects.filter(kind=Kind.LOCATION).values_list("photo_id", flat=True)) == {
        undated.pk
    }


def test_an_existing_events_description_joins_it(daily, admin_user):
    old, new = new_photo(), new_photo()
    add_event(old, daily, "Paseo por el Parque de María Luisa")
    result = moments.create_for_photos(
        admin_user, [old, new], daily, "Paseo por el Parque de María Luisa"
    )
    assert result.proposed == [new] and result.skipped_done == 1
    keys = set(PhotoEvent.objects.values_list("description_key", flat=True))
    assert keys == {event_key("Paseo por el Parque de María Luisa")}
    assert PhotoEvent.objects.count() == 2


# --- the sheet -----------------------------------------------------------------------


def test_the_sample_is_spread_across_the_selection():
    items = list(range(200))
    picked = selection_events.sample(items, 60)
    assert len(picked) == 60 and picked[0] == 0 and picked[-1] == 199
    assert selection_events.sample(items[:10], 60) == items[:10]


def test_candidates_are_unique_without_the_selected_and_by_score(seed, alice):
    second = at(0.99)
    good, fair = at(0.97), at(0.95)
    weak = at(0.87, plane=(0, 2))
    sheet = selection_events.build([seed, second], alice)
    ids = [item.photo.pk for item in sheet.candidates]
    assert ids == [good.pk, fair.pk, weak.pk]
    assert [item.checked for item in sheet.candidates] == [True, True, False]
    assert all(item.reason for item in sheet.candidates)


def test_the_candidates_are_capped_at_36(alice):
    first = at(1.0)
    other = at(0.0, plane=(0, 5))  # orthogonal: its own moment
    for k in range(25):
        at(0.99 - k * 0.001)
        at(0.99 - k * 0.001, plane=(5, 6))
    sheet = selection_events.build([first, other], alice)
    assert len(sheet.candidates) == selection_events.SELECTION_EVENT_SUGGESTIONS


def test_a_candidate_with_another_specific_event_is_left_out(seed, daily, alice):
    add_event(seed, daily, "Paseo")
    same, other = at(0.95), at(0.95)
    add_event(same, daily, "paseo")
    add_event(other, daily, "Boda")
    ids = {item.photo.pk for item in selection_events.build([seed], alice).candidates}
    assert same.pk in ids and other.pk not in ids


def test_the_reason_says_what_matched():
    assert ps.moment_reason(True, True) == "Mismo carrete y misma escena"
    assert ps.moment_reason(True, False) == "Mismo carrete"
    assert ps.moment_reason(False, True, ["Mamá", "Sonia"]) == "Misma escena · Mamá, Sonia"
    assert ps.moment_reason(False, True, ["Mamá"], True) == "Mismas personas y misma ropa"


def test_the_existing_events_are_specific_and_suggested_from_the_photos(seed, misc, daily, alice):
    add_event(seed, daily, "Paseo")
    add_event(at(0.2, plane=(0, 3)), daily, "Boda de Luis")
    add_event(new_photo(), misc, "Algo")
    add_event(new_photo(), daily, "")
    sheet = selection_events.build([seed], alice)
    labels = {(e.row.event_type.pk, e.row.description) for e in sheet.existing}
    assert labels == {(daily.pk, "Paseo"), (daily.pk, "Boda de Luis")}
    assert [e.row.description for e in sheet.suggested][0] == "Paseo"


def test_the_view_shows_the_sheet(client, seed, daily, alice):
    add_event(seed, daily, "Paseo")
    candidate = at(0.95)
    client.force_login(alice)
    html = client.get(reverse("selection_event_sheet"), {"ids": f"{seed.pk}"}).content.decode()
    assert f'name="photos" value="{seed.pk}" checked data-chosen' in html
    assert f'name="photos" value="{candidate.pk}" checked data-maybe' in html
    assert "Quizá también" in html and "Misma escena" in html
    assert f'value="{daily.pk}:Paseo"' in html and "Sugeridos" in html
    # The photo already in «Paseo» is marked so picking it dims it and sends nothing.
    assert f'data-events="{daily.pk}:paseo"' in html and "Ya en este evento" in html
    assert "Sugerencias a partir de" not in html


def test_without_candidates_the_section_is_hidden(client, alice):
    lonely = new_photo()
    client.force_login(alice)
    html = client.get(reverse("selection_event_sheet"), {"ids": str(lonely.pk)}).content.decode()
    assert "Quizá también" not in html


def test_more_than_60_photos_note_the_sample(client, alice):
    # The first one has a candidate; the others are each their own moment.
    selected = [at(1.0)] + [at(0.0, plane=(0, k)) for k in range(2, 62)]
    at(0.95)
    client.force_login(alice)
    html = client.get(
        reverse("selection_event_sheet"), {"ids": ",".join(str(p.pk) for p in selected)}
    ).content.decode()
    assert "Sugerencias a partir de 60 de las fotos elegidas" in html


# --- saving ---------------------------------------------------------------------------


def test_a_non_admin_creates_a_new_event(client, daily, alice):
    photos = [new_photo(), new_photo()]
    hidden = new_photo()
    Photo.objects.filter(pk=hidden.pk).update(discarded=True)
    client.force_login(alice)
    response = client.post(
        reverse("selection_event"),
        {
            "mode": "new",
            "photos": [p.pk for p in photos] + [hidden.pk],
            "event_type": daily.pk,
            "description": " Paseo  por el parque ",
            "next": "/gallery/?decade=1980",
        },
    )
    assert response.status_code == 302 and response["Location"] == "/gallery/?decade=1980"
    proposals = Proposal.objects.filter(kind=Kind.EVENT, author=alice)
    assert set(proposals.values_list("photo_id", flat=True)) == {p.pk for p in photos}
    log = AuditLog.objects.get(action="event.selection")
    assert log.details["photos"] == 2 and not log.details["existing"]
    page = client.get("/gallery/").content.decode()
    assert "Propuesto «Vida diaria — Paseo por el parque» para 2 fotos" in page


def test_adding_to_an_existing_event(client, daily, alice):
    old, new = new_photo(), new_photo()
    add_event(old, daily, "Paseo por el parque")
    client.force_login(alice)
    client.post(
        reverse("selection_event"),
        {
            "mode": "existing",
            "photos": [new.pk],
            "existing": f"{daily.pk}:Paseo por el parque",
            "event_type": "",
            "with_date": "1",
            "precision": "decade",
            "year": "1980",
        },
    )
    proposal = Proposal.objects.get(kind=Kind.EVENT)
    assert proposal.photo_id == new.pk and proposal.value["description"] == "Paseo por el parque"
    assert Proposal.objects.get(kind=Kind.DATE).value["precision"] == "decade"
    page = client.get("/gallery/").content.decode()
    assert "Añadida 1 foto a «Vida diaria — Paseo por el parque»" in page


def test_without_a_type_nothing_is_saved(client, alice):
    photo = new_photo()
    client.force_login(alice)
    client.post(reverse("selection_event"), {"photos": [photo.pk], "description": "Paseo"})
    assert not Proposal.objects.exists()


# --- the selection bar ------------------------------------------------------------------


def test_everyone_selects_up_to_the_batch_max(client, settings, alice):
    settings.BATCH_MAX_PHOTOS = 150
    settings.SHARE_MAX_PHOTOS = 20
    new_photo()
    client.force_login(alice)
    html = client.get(reverse("gallery")).content.decode()
    assert 'data-max="150" data-share-max="20"' in html
    assert 'data-selection="event"' in html
    assert 'data-selection="tag"' not in html


def test_photos_of_another_scan_are_offered_the_event_of_similar_ones(seed, daily, alice):
    earlier = at(0.95)
    add_event(earlier, daily, "Paseo")
    sheet = selection_events.build([seed], alice)
    assert earlier.pk not in {item.photo.pk for item in sheet.candidates}
    assert [e.row.description for e in sheet.suggested] == ["Paseo"]
