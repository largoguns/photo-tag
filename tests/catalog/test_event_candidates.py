"""«Puede que también sean de este evento» on an event's page
(docs/spec/event-matching.md, 3.2)."""

import datetime
import re

import numpy as np
import pytest
from django.urls import reverse
from django.utils import translation

from catalog.models import (
    EventCandidateSkip,
    EventType,
    Face,
    Person,
    Photo,
    PhotoEvent,
    Proposal,
)
from catalog.services import event_candidates, vetoes
from scanner.services import scene_v2
from tests.catalog.test_photo_origin import make_scan
from tests.helpers import add_event

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def spanish():
    event_candidates.forget()
    with translation.override("es"):
        yield
    event_candidates.forget()


def unit(vector):
    vector = np.asarray(vector, dtype=np.float32)
    return vector / np.linalg.norm(vector)


def with_scene(photo, vector):
    Photo.objects.filter(pk=photo.pk).update(scene_embedding=scene_v2.to_bytes(vector))


def one_photo():
    return make_scan((), photos=1).photos.get()


@pytest.fixture
def setting(boda):
    """An event of a free-text type («Boda», no protagonists) and photos around it."""
    rng = np.random.default_rng(7)
    birthday = boda
    wedding = EventType.objects.filter(is_catch_all=False).exclude(pk=boda.pk).first()
    misc = EventType.objects.filter(is_catch_all=True).first() or EventType.objects.create(
        name="Misceláneo", is_catch_all=True
    )
    room = rng.normal(size=1280)
    event = list(make_scan((), photos=3).photos.all())
    for photo in event:
        with_scene(photo, unit(room + 0.05 * rng.normal(size=1280)))
        add_event(photo, birthday, "María")
    like = {name: one_photo() for name in ("plain", "other_event", "catch_all", "skipped")}
    for photo in like.values():
        with_scene(photo, unit(room + 0.05 * rng.normal(size=1280)))
    add_event(like["other_event"], wedding, "Otra cosa")
    add_event(like["catch_all"], misc, "")
    unrelated = one_photo()
    with_scene(unrelated, unit(rng.normal(size=1280)))
    EventCandidateSkip.objects.create(
        event_type=birthday, description_key="maría", photo=like["skipped"]
    )
    return {"type": birthday, "event": event, "unrelated": unrelated, **like}


def found(setting, user):
    ids = [p.pk for p in setting["event"]]
    return {c.photo_id for c in event_candidates.find(setting["type"], "María", ids, user)}


def test_candidates_exclude_other_events_skips_and_unrelated(setting, alice):
    ids = found(setting, alice)
    assert ids == {setting["plain"].pk, setting["catch_all"].pk}


def test_reasons_and_reference(setting, alice):
    ids = [p.pk for p in setting["event"]]
    (first, *_rest) = event_candidates.find(setting["type"], "María", ids, alice)
    assert first.reference_id in ids
    assert "visual" in first.reasons
    shown = event_candidates.decorate([first])
    assert "mismo fondo" in shown[0]["chips"]


def test_a_vetoed_person_hides_the_candidate(setting, alice):
    marta = Person.objects.create(display_name="Marta")
    Face.objects.create(photo=setting["plain"], x=0, y=0, w=50, h=50, person=marta)
    vetoes.veto(alice, marta)
    assert setting["plain"].pk not in found(setting, alice)


def test_the_page_shows_them_with_the_comparison(client, setting, alice):
    client.force_login(alice)
    url = reverse("event_detail", args=[setting["type"].pk])
    html = client.get(url, {"d": "María"}).content.decode()
    assert "Puede que también sean de este evento" in html
    assert f'name="photo" value="{setting["plain"].pk}"' in html
    assert f'name="photo" value="{setting["other_event"].pk}"' not in html
    assert "field=event&amp;ref=" in html and "next=" in html
    assert 'id="compare-sheet"' in html


def test_add_creates_one_proposal_per_photo_and_replaces_a_catch_all(client, setting, admin_user):
    client.force_login(admin_user)
    picked = [setting["plain"].pk, setting["catch_all"].pk]
    response = client.post(
        reverse("event_candidates_add", args=[setting["type"].pk]),
        {"d": "María", "photo": picked},
    )
    assert response.status_code == 302
    proposals = Proposal.objects.filter(photo_id__in=picked, kind=Proposal.Kind.EVENT)
    assert proposals.count() == 2
    catch_all = PhotoEvent.objects.filter(photo=setting["catch_all"])
    assert [e.event_type_id for e in catch_all] == [setting["type"].pk]  # an admin saves it


def test_not_of_this_event_is_remembered(client, setting, alice):
    client.force_login(alice)
    client.post(
        reverse("event_candidates_skip", args=[setting["type"].pk]),
        {"d": "María", "photo": [setting["plain"].pk]},
    )
    assert EventCandidateSkip.objects.filter(photo=setting["plain"]).exists()
    assert setting["plain"].pk not in found(setting, alice)


# --- the event's years ---------------------------------------------------------------------

DECADE = Photo.DatePrecision.DECADE


def dated(photo, year, precision=Photo.DatePrecision.YEAR):
    Photo.objects.filter(pk=photo.pk).update(
        date_value=datetime.date(year, 1, 1), date_precision=precision
    )


def candidate_of(year=None, precision=Photo.DatePrecision.YEAR):
    """One more photo that looks like the event of `setting`."""
    photo = one_photo()
    member = PhotoEvent.objects.filter(description="María").first().photo
    Photo.objects.filter(pk=photo.pk).update(scene_embedding=member.scene_embedding)
    if year:
        dated(photo, year, precision)
    return photo


def date_event(setting, *years):
    for photo, year in zip(setting["event"], years, strict=True):
        dated(photo, year)


def test_a_specific_event_only_takes_photos_of_its_year(setting, alice):
    date_event(setting, 1992, 1992, 1992)
    old, same = candidate_of(1985), candidate_of(1992)
    decade, other_decade = candidate_of(1990, DECADE), candidate_of(1980, DECADE)
    ids = found(setting, alice)
    assert {same.pk, decade.pk, setting["plain"].pk} <= ids
    assert old.pk not in ids and other_decade.pk not in ids
    event_ids = [p.pk for p in setting["event"]]
    shown = event_candidates.decorate(
        event_candidates.find(setting["type"], "María", event_ids, alice)
    )
    chips = {item["photo"].pk: item["chips"] for item in shown}
    assert "sin fecha" in chips[setting["plain"].pk]
    assert "1992" in chips[same.pk] and "años 90" in chips[decade.pk]


def test_the_years_of_the_event_and_the_margin(setting, alice, settings):
    date_event(setting, 1991, 1992, 1992)
    first, last, after = candidate_of(1991), candidate_of(1992), candidate_of(1993)
    ids = found(setting, alice)
    assert {first.pk, last.pk} <= ids and after.pk not in ids
    settings.EVENT_CANDIDATE_YEAR_MARGIN = 1
    assert after.pk in found(setting, alice)


def test_a_decade_only_counts_when_no_photo_has_a_year(setting):
    ids = [p.pk for p in setting["event"]]
    dated(setting["event"][0], 1980, DECADE)
    assert event_candidates.year_window(setting["type"], "María", ids) == (1980, 1989)
    dated(setting["event"][1], 1992)
    assert event_candidates.year_window(setting["type"], "María", ids) == (1992, 1992)


def test_generic_or_undated_events_take_any_year(setting, alice):
    old = candidate_of(1985)
    assert old.pk in found(setting, alice)  # no photo of the event has a date
    date_event(setting, 1992, 1992, 1992)
    ids = [p.pk for p in setting["event"]]
    assert event_candidates.year_window(setting["type"], "", ids) is None
    setting["type"].is_catch_all = True
    assert event_candidates.year_window(setting["type"], "María", ids) is None


def test_the_cache_follows_the_dates_of_the_event(setting, alice):
    date_event(setting, 1992, 1992, 1992)
    old = candidate_of(1985)
    assert old.pk not in found(setting, alice)
    dated(setting["event"][0], 1985)
    assert old.pk in found(setting, alice)


def offered_date(client, setting, photo, reference):
    """(year, ticked) of the date «Sí, es este evento» offers for a candidate."""
    html = client.get(
        reverse("photo_compare", args=[photo.pk]),
        {
            "field": "event",
            "ref": reference.pk,
            "event_type": setting["type"].pk,
            "description": "María",
            "candidate": 1,
        },
    ).content.decode()
    group = html.split("data-compare-also-group")[1]
    box = re.search(r'<input[^>]*name="with_date"[^>]*>', group, re.S).group(0)
    return re.search(r'name="date_year" value="(\d+)"', group).group(1), " checked" in box


def test_an_undated_candidate_is_offered_the_events_year(client, setting, alice):
    client.force_login(alice)
    undated, *_rest = setting["event"]
    for photo in setting["event"][1:]:
        dated(photo, 1992)
    assert offered_date(client, setting, setting["plain"], undated) == ("1992", True)
    dated(undated, 1991)  # several years: the most frequent one, unticked
    assert offered_date(client, setting, setting["plain"], undated) == ("1992", False)
