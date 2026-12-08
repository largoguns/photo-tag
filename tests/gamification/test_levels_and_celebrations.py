"""Levels up to 21 with belts and stars (gamification.md), and the full-screen celebrations
of a new level or badge (docs/spec/celebrations.md)."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone, translation

from catalog.models import Vote
from catalog.services import voting
from gamification.models import Celebration, NewLevelsAnnouncement, ScoreEvent
from gamification.services import celebrations, levels, scoring
from gamification.templatetags.gamification_tags import level_ring
from notifications.models import NotificationSettings, PushSubscription
from notifications.services import push
from tests.gamification.test_scoring import identity

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


def give(user, points, ref="1"):
    """Points without the hooks, as a past history."""
    ScoreEvent.objects.create(user=user, reason="seed", points=points, ref_type="x", ref_id=ref)


def score(user, points, ref):
    """Points with the hooks, as a real action would give them."""
    before = scoring.total(user)
    ScoreEvent.objects.create(user=user, reason="seed", points=points, ref_type="x", ref_id=ref)
    scoring._progress_changed(user, before, True)


# --- Levels -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("number", "threshold"),
    [
        (1, 0),
        (2, 50),
        (3, 150),
        (4, 400),
        (5, 900),
        (6, 1800),
        (7, 3500),
        (8, 5000),
        (9, 6500),
        (10, 8000),
        (11, 10000),
        (12, 12000),
        (13, 14500),
        (14, 17000),
        (15, 20000),
        (16, 23500),
        (17, 27000),
        (18, 31000),
        (19, 35500),
        (20, 40000),
        (21, 45000),
    ],
)
def test_each_threshold(number, threshold):
    assert levels.level_for(threshold).number == number
    if threshold:
        assert levels.level_for(threshold - 1).number == number - 1


def test_the_last_level_has_no_next():
    level = levels.level_for(60000)
    assert level.number == 21 and level.next_at is None and level.is_max
    assert str(level.name) == "Corazón del álbum"


@pytest.mark.parametrize(
    ("number", "belt", "stars"),
    [(1, 1, 0), (7, 7, 0), (8, 1, 1), (14, 7, 1), (15, 1, 2), (20, 6, 2), (21, 7, 2)],
)
def test_belts_and_stars(number, belt, stars):
    assert levels.belt_of(number) == (belt, stars)


def test_belt_labels():
    assert str(levels.belt_label(9)) == "Cinturón amarillo ★"
    assert str(levels.belt_label(7)) == "Cinturón negro"
    assert str(levels.belt_label(15)) == "Cinturón blanco ★★"


def test_the_ring_from_7_to_8_is_black_filling_with_white():
    ring = level_ring(levels.level_for(3500 + 750))  # halfway from 7 to 8
    assert 'class="level-ring belt-7"' in ring
    assert "--p: 50; --current: var(--belt-7); --next: var(--belt-1)" in ring


def test_the_ring_of_level_9_says_its_belt_and_star():
    ring = level_ring(levels.level_for(7100))  # 40 % from 9 to 10
    assert 'class="level-ring belt-2 stars-1"' in ring and 'data-stars="★"' in ring
    assert "Nivel 9 · Restaurador de recuerdos · cinturón amarillo con una estrella · 40 %" in ring


def test_points_already_earned_count_at_once(alice):
    give(alice, 7200)
    assert levels.level_for(scoring.total(alice)).number == 9
    assert scoring.total(alice) == 7200  # no points touched


def test_the_level_card_says_the_belt_and_what_is_missing(client, alice):
    give(alice, 3800)
    client.force_login(alice)
    page = client.get(reverse("profile")).content.decode()
    assert "Guardián del álbum" in page and "Cinturón negro" in page
    assert "Te faltan 1200 puntos para Rastreador de raíces." in page


# --- The new levels notice ----------------------------------------------------------------------


@pytest.fixture
def sent(monkeypatch, settings):
    settings.VAPID_PUBLIC_KEY, settings.VAPID_PRIVATE_KEY = push.generate_vapid_keys()
    calls = []
    monkeypatch.setattr(push, "send", lambda sub, payload: calls.append((sub, payload)) or True)
    return calls


def subscribe(user):
    return PushSubscription.objects.create(
        user=user, endpoint=f"https://push.example.com/{user.username}", p256dh="k", auth="a"
    )


def test_the_new_levels_are_announced_once_to_whoever_is_above_7(alice, bob, sent):
    give(alice, 7200)
    give(bob, 3600)
    subscribe(alice)
    subscribe(bob)

    assert celebrations.announce_new_levels() == 1

    assert len(sent) == 1 and sent[0][0].user == alice
    assert (
        "¡Hay nuevos niveles! Con tus puntos ya eres nivel 9 · Restaurador de recuerdos ★"
        in sent[0][1]["body"]
    )
    celebration = Celebration.objects.get()
    assert celebration.user == alice and celebration.level == 9 and celebration.launch
    assert celebrations.announce_new_levels() == 0  # never twice
    assert NewLevelsAnnouncement.objects.get().level == 9


# --- Celebrations -------------------------------------------------------------------------------


def test_a_new_level_makes_one_celebration_of_the_highest(alice, sent):
    subscribe(alice)
    score(alice, 160, "a")  # 1 → 3 at once
    assert list(Celebration.objects.values_list("kind", "level")) == [("level", 3)]
    assert sum(1 for _sub, payload in sent if "nivel" in payload["body"]) == 1
    score(alice, 300, "b")  # → 4: the unseen one of level 3 goes
    assert list(Celebration.objects.filter(kind="level").values_list("level", flat=True)) == [4]


def test_a_badge_makes_a_celebration_and_rebuilding_makes_none(alice, bob, photo):
    voting.cast_vote(bob, identity(alice, photo), Vote.UP)
    assert Celebration.objects.filter(
        user=alice, kind="achievement", code="first_identity"
    ).exists()
    Celebration.objects.all().delete()
    scoring.rebuild()
    assert not Celebration.objects.exists()


def test_losing_a_level_drops_its_unseen_celebration(alice, photo):
    scoring.award(alice, "seed", 60, photo)
    assert Celebration.objects.filter(level=2).exists()
    scoring.revoke(photo)
    assert not Celebration.objects.filter(level=2).exists()


def test_old_unseen_ones_go_but_the_latest_level(alice):
    now = timezone.now()
    old = now - datetime.timedelta(days=40)
    Celebration.objects.create(user=alice, kind="level", level=3, created_at=old)
    Celebration.objects.create(user=alice, kind="achievement", code="first_upload", created_at=old)
    recent = Celebration.objects.create(user=alice, kind="achievement", code="first_identity")
    shown, more = celebrations.pending(alice, now)
    assert [(c.kind, c.level or c.code) for c in shown] == [
        ("level", 3),
        ("achievement", "first_identity"),
    ]
    assert more == 0 and recent in shown


def test_the_order_is_the_level_first_then_at_most_three_badges(alice):
    codes = ["first_upload", "first_identity", "time_traveller_5", "first_question", "first_story"]
    for index, code in enumerate(codes):
        Celebration.objects.create(
            user=alice,
            kind="achievement",
            code=code,
            created_at=timezone.now() - datetime.timedelta(minutes=10 - index),
        )
    Celebration.objects.create(user=alice, kind="level", level=2)
    shown, more = celebrations.pending(alice)
    assert shown[0].kind == "level" and [c.code for c in shown[1:]] == codes[:3] and more == 2


def test_the_page_shows_the_window_and_what_is_new_waits(client, alice):
    give(alice, 60)
    Celebration.objects.create(user=alice, kind="level", level=2)
    client.force_login(alice)
    page = client.get(reverse("home")).content.decode()
    assert "data-celebration" in page and "¡Nivel 2!" in page and "Aprendiz de archivero" in page
    assert "Cinturón amarillo" in page and "¡Genial!" in page


def test_not_in_the_middle_of_a_quiz_game(client, alice):
    from gamification.models import QuizAttempt

    Celebration.objects.create(user=alice, kind="level", level=2)
    attempt = QuizAttempt.objects.create(
        user=alice,
        kind="faces",
        questions=[{"kind": "faces", "options": ["a", "b"], "answer": 0, "photo_id": 0}],
    )
    from django.test import RequestFactory

    from catalog.context_processors import celebration_context

    factory = RequestFactory()
    playing = factory.get(reverse("quiz_play", args=[attempt.pk]))
    playing.celebration_waits = True
    assert celebration_context(playing, alice, True) == {}
    results = factory.get(reverse("quiz_home"))
    assert "celebration_window" in celebration_context(results, alice, True)


def test_skipped_screens(alice):
    from django.test import RequestFactory
    from django.urls import resolve

    from catalog.context_processors import celebration_context

    Celebration.objects.create(user=alice, kind="level", level=2)
    request = RequestFactory().get(reverse("scan"))
    request.resolver_match = resolve(reverse("scan"))
    assert celebration_context(request, alice, True) == {}


def test_an_htmx_response_that_earned_one_says_so(alice, bob):
    from django.http import HttpResponse
    from django.test import RequestFactory

    from gamification.middleware import CelebrationTriggerMiddleware

    def earning(request):
        celebrations.level(request.user, 2)
        response = HttpResponse()
        response["HX-Trigger"] = "photo-changed"
        return response

    request = RequestFactory().post("/", HTTP_HX_REQUEST="true")
    request.user = alice
    response = CelebrationTriggerMiddleware(earning)(request)
    assert response["HX-Trigger"] == "photo-changed, celebration"
    request.user = bob  # someone else earned it (e.g. the author of a proposal voted)
    other = CelebrationTriggerMiddleware(
        lambda r: (celebrations.level(alice, 3), HttpResponse())[1]
    )(request)
    assert "HX-Trigger" not in other
    plain = RequestFactory().post("/")  # a full page shows it itself: no trigger
    plain.user = alice
    assert CelebrationTriggerMiddleware(earning)(plain)["HX-Trigger"] == "photo-changed"


def test_the_next_fragment_and_marking_seen(client, alice, bob):
    mine = Celebration.objects.create(user=alice, kind="achievement", code="first_upload")
    other = Celebration.objects.create(user=bob, kind="achievement", code="first_upload")
    client.force_login(alice)
    fragment = client.get(reverse("celebration_next")).content.decode()
    assert "¡Logro conseguido!" in fragment and "Primera subida" in fragment
    assert client.post(reverse("celebration_seen", args=[other.pk])).status_code == 404
    assert client.post(reverse("celebration_seen", args=[mine.pk])).status_code == 204
    mine.refresh_from_db()
    assert mine.seen_at is not None
    assert client.get(reverse("celebration_next")).status_code == 204


def test_seen_needs_csrf(alice):
    from django.test import Client

    mine = Celebration.objects.create(user=alice, kind="achievement", code="first_upload")
    client = Client(enforce_csrf_checks=True)
    client.force_login(alice)
    assert client.post(reverse("celebration_seen", args=[mine.pk])).status_code == 403


def test_turned_off_they_are_kept_as_seen(client, alice):
    settings_row = NotificationSettings.for_user(alice)
    settings_row.celebrations = False
    settings_row.save()
    score(alice, 60, "a")
    assert Celebration.objects.get().seen_at is not None
    client.force_login(alice)
    assert "data-celebration" not in client.get(reverse("home")).content.decode()


def test_administrators_have_none(admin_user, superadmin):
    for user in (admin_user, superadmin):
        assert celebrations.level(user, 3) is None
        assert celebrations.pending(user) == ([], 0)
