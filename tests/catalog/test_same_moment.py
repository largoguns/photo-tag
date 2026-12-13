"""Photos from the same moment and «Crear evento para este momento»
(docs/spec/photo-suggestions.md, «Mismo momento»)."""

import datetime

import numpy as np
import pytest
from django.urls import reverse

from accounts.models import AuditLog
from catalog.models import EventType, Photo, Proposal, Scan
from catalog.services import moments, voting
from catalog.services import photo_suggestions as ps
from notifications.models import NotificationSettings
from notifications.services import digest
from scanner.services import scene
from tests.helpers import add_event, events

pytestmark = pytest.mark.django_db


def at(cosine, scan=None, plane=(0, 1)):
    """A photo whose fingerprint has `cosine` with the seed (the first axis)."""
    vector = np.zeros(scene.SCENE_DIM, dtype=np.float32)
    angle = np.arccos(cosine)
    vector[plane[0]], vector[plane[1]] = np.cos(angle), np.sin(angle)
    return new_photo(scan, scene.to_bytes(vector))


_scans = iter(range(1, 10_000))


def new_scan(reviewed=True):
    return Scan.objects.create(reviewed=reviewed, sha256=f"{next(_scans):064d}", file_name="s.png")


def new_photo(scan=None, embedding=None):
    scan = scan or new_scan()
    return Photo.objects.create(
        scan=scan,
        file_name=f"p{Photo.objects.count()}.jpg",
        index=scan.photos.count(),
        width=800,
        height=600,
        scene_embedding=embedding,
    )


def found(photo):
    return {c.photo_id: c for c in ps.same_moment(photo, ps.SceneIndex())}


@pytest.fixture
def misc(db):
    return EventType.objects.create(name="Misceláneo", is_catch_all=True, order=99)


@pytest.fixture
def daily(db):
    return EventType.objects.get_or_create(name="Vida diaria")[0]


@pytest.fixture
def seed():
    return at(1.0)


# --- same_moment ---------------------------------------------------------------------


def test_the_same_scene_is_a_candidate_and_strong_from_0_9(seed):
    # Each in its own plane, so they never link with each other (second step).
    strong, weak, far = at(0.91), at(0.86, plane=(0, 2)), at(0.8, plane=(0, 3))
    candidates = found(seed)
    assert candidates[strong.pk].strong
    assert weak.pk in candidates and not candidates[weak.pk].strong
    assert far.pk not in candidates  # another scan and below the same scene


def test_the_same_scan_counts_from_0_7(seed):
    sister, stranger = at(0.72, scan=seed.scan), at(0.68, scan=seed.scan, plane=(0, 2))
    candidates = found(seed)
    assert candidates[sister.pk].strong and candidates[sister.pk].same_scan
    assert stranger.pk not in candidates


def test_the_group_grows_two_steps_by_single_link(seed):
    # Every step 0.9 apart in one plane: 26°, 52°, 78° from the seed.
    step = np.arccos(0.9)
    one, two, three = (at(float(np.cos(step * k))) for k in (1, 2, 3))
    candidates = found(seed)
    assert candidates[one.pk].hop == 1
    assert candidates[two.pk].hop == 2 and not candidates[two.pk].strong
    assert three.pk not in candidates


def test_the_group_has_at_most_30_photos(seed):
    for _ in range(35):
        at(0.95)
    assert len(found(seed)) == ps.MOMENT_MAX - 1


def test_discarded_unreviewed_and_other_specific_events_are_left_out(seed, misc, daily):
    discarded = at(0.95)
    Photo.objects.filter(pk=discarded.pk).update(discarded=True)
    hidden = at(0.95, scan=new_scan(reviewed=False))
    other = at(0.95)
    add_event(other, daily, "Cumpleaños en el parque")
    catch_all = at(0.95)
    add_event(catch_all, misc)
    candidates = found(seed)
    assert set(candidates) == {catch_all.pk}
    assert candidates[catch_all.pk].event_label == "Misceláneo"
    assert hidden.pk not in candidates


def test_a_photo_with_the_seeds_own_event_stays(seed, daily):
    add_event(seed, daily, "Baño")
    same = at(0.95)
    add_event(same, daily, "baño ")
    assert same.pk in found(seed)


# --- rule 2: a specific event replaces the catch-all one -----------------------------


def test_a_specific_event_replaces_the_only_catch_all_one(seed, misc, daily, admin_user):
    add_event(seed, misc)
    voting.create_proposal(
        admin_user, seed, Proposal.Kind.EVENT, event_type=daily, value={"description": "Baño"}
    )
    assert events(seed) == [(daily, "Baño")]
    assert AuditLog.objects.filter(action="event.superseded").count() == 1


def test_a_specific_event_is_added_next_to_another_specific_one(seed, daily, admin_user):
    navidad = EventType.objects.get(name="Navidad")
    add_event(seed, navidad, "Nochebuena")
    voting.create_proposal(
        admin_user, seed, Proposal.Kind.EVENT, event_type=daily, value={"description": "Baño"}
    )
    assert len(events(seed)) == 2
    assert not AuditLog.objects.filter(action="event.superseded").exists()


def test_when_accepted_later_it_also_replaces(seed, misc, daily, alice, admin_user):
    add_event(seed, misc)
    proposal = voting.create_proposal(
        alice, seed, Proposal.Kind.EVENT, event_type=daily, value={"description": "Baño"}
    )
    assert proposal.is_open and len(events(seed)) == 1
    voting.admin_decide(admin_user, proposal, accept=True)
    assert events(seed) == [(daily, "Baño")]


# --- the sheet ---------------------------------------------------------------------


def test_one_event_proposal_per_photo_and_the_date_only_where_missing(seed, daily, alice):
    dated, undated = at(0.95), at(0.95)
    Photo.objects.filter(pk=dated.pk).update(
        date_value=datetime.date(1978, 1, 1), date_precision=Photo.DatePrecision.YEAR
    )
    result = moments.create_for_moment(
        alice, seed, [dated.pk, undated.pk], daily, " Baño  en casa ", date=("year", 1978)
    )
    assert len(result.proposed) == 3
    event_proposals = Proposal.objects.filter(kind=Proposal.Kind.EVENT, author=alice)
    assert event_proposals.count() == 3
    assert {p.value["description"] for p in event_proposals} == {"Baño en casa"}
    dates = Proposal.objects.filter(kind=Proposal.Kind.DATE)
    assert set(dates.values_list("photo_id", flat=True)) == {seed.pk, undated.pk}
    log = AuditLog.objects.get(action="event.moment_created")
    assert log.details["photos"] == 3


def test_one_notification_for_all_the_proposals(seed, daily, alice, bob):
    others = [at(0.95).pk for _ in range(4)]
    prefs = NotificationSettings.for_user(bob)
    prefs.pending_votes_sent_at = prefs.new_photos_sent_at = prefs.resolved_sent_at = (
        datetime.datetime(2000, 1, 1, tzinfo=datetime.UTC)
    )
    prefs.new_photos = False
    prefs.save()
    moments.create_for_moment(alice, seed, others, daily, "Baño")
    found_digests = [d for d in digest.collect(bob, prefs) if d.kind == "pending_votes"]
    assert len(found_digests) == 1
    assert found_digests[0].counts["proposals"] == 5


def test_a_photo_with_an_open_proposal_of_that_event_is_skipped(seed, daily, alice, bob):
    other = at(0.95)
    voting.create_proposal(
        bob, other, Proposal.Kind.EVENT, event_type=daily, value={"description": "baño"}
    )
    result = moments.create_for_moment(alice, seed, [other.pk], daily, "Baño")
    assert len(result.proposed) == 1 and result.skipped_open == 1
    assert "1 ya tenía una propuesta abierta" in result.message(alice, "Baño")


def test_more_than_30_photos_are_refused(seed, daily, alice):
    ids = [at(0.95).pk for _ in range(30)]
    with pytest.raises(Exception, match="30"):
        moments.create_for_moment(alice, seed, ids, daily, "Baño")
    assert not Proposal.objects.exists()


def test_the_view_proposes_and_says_so(client, seed, daily, alice):
    other = at(0.95)
    client.force_login(alice)
    response = client.post(
        reverse("moment_event", args=[seed.pk]),
        {"photos": [other.pk], "event_type": daily.pk, "description": "Baño en casa"},
        follow=True,
    )
    assert response.status_code == 200
    assert "Propuesto el evento &quot;Baño en casa&quot; para 2 fotos" in response.content.decode()
    assert Proposal.objects.filter(kind=Proposal.Kind.EVENT).count() == 2


def test_the_panel_shows_the_card_and_the_sheet(client, seed, misc, alice):
    candidate = at(0.95)
    add_event(candidate, misc)
    client.force_login(alice)
    html = client.get(reverse("photo_detail", args=[seed.pk]), {"edit": "1"}).content.decode()
    assert "1 foto parece del mismo momento" in html
    assert 'id="moment-sheet"' in html
    assert f'name="photos" value="{candidate.pk}" checked' in html
    # The suggested type is the catch-all one: no choice, and the hint.
    assert "Elige un tipo más concreto si lo hay" in html


# --- comparison --------------------------------------------------------------------


def compare(client, photo, reference, event_type):
    return client.get(
        reverse("photo_compare", args=[photo.pk]),
        {"field": "event", "ref": reference.pk, "event_type": event_type.pk},
    ).content.decode()


def test_the_comparison_offers_the_moment_only_for_a_candidate(client, seed, daily, alice):
    near, far = at(0.95), at(0.5)
    add_event(near, daily)
    add_event(far, daily)
    client.force_login(alice)
    assert "Crear evento para este momento" in compare(client, seed, near, daily)
    assert "Crear evento para este momento" not in compare(client, seed, far, daily)


def test_the_card_is_gone_once_they_share_the_event(client, seed, daily, alice):
    other = at(0.95)
    for photo in (seed, other):
        add_event(photo, daily, "Baño")
    client.force_login(alice)
    html = client.get(reverse("photo_detail", args=[seed.pk]), {"edit": "1"}).content.decode()
    assert 'class="moment-card"' not in html


@pytest.mark.migration
def test_the_migration_marks_miscelaneo_as_catch_all():
    import importlib

    from django.apps import apps

    migration = importlib.import_module("catalog.migrations.0069_event_type_is_catch_all")
    misc = EventType.objects.create(name="Misceláneo")
    navidad = EventType.objects.get(name="Navidad")
    migration.mark_catch_all(apps, None)
    misc.refresh_from_db()
    navidad.refresh_from_db()
    assert misc.is_catch_all and not navidad.is_catch_all
