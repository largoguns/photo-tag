"""«Puede que también sean de este evento» on an event's page
(docs/spec/event-matching.md, 3.2)."""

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
