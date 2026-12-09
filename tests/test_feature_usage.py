"""Feature usage (docs/spec/feature-usage.md): the catalogue, recording, the panel, the
questions in Inicio and the monthly totals."""

import datetime
import json
import re
from io import StringIO
from pathlib import Path

import pytest
from django.conf import settings
from django.core.management import call_command
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import URLPattern, URLResolver, get_resolver, reverse
from django.utils import timezone, translation

from accounts.models import User
from catalog.models import FeatureUsage, FeatureUsageMonthly, UsageQuestion
from catalog.services import feature_usage
from phototag import features, whats_new
from tests.conftest import make_user

pytestmark = pytest.mark.django_db

NOW = datetime.datetime(2026, 12, 9, 11, 0, tzinfo=datetime.UTC)
TODAY = datetime.date(2026, 12, 9)


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


def _icons():
    sprite = (Path(settings.BASE_DIR) / "static" / "img" / "icons.svg").read_text()
    return set(re.findall(r'id="i-([\w-]+)"', sprite))


def _url_names():
    names = set()

    def walk(patterns):
        for pattern in patterns:
            if isinstance(pattern, URLResolver):
                walk(pattern.url_patterns)
            elif isinstance(pattern, URLPattern) and pattern.name:
                names.add(pattern.name)

    walk(get_resolver().url_patterns)
    return names


def catalogue(entries):
    return [
        {
            "key": key,
            "name": {"es": f"Func {key}", "en": f"Feature {key}"},
            "icon": "map",
            "since": since,
            "area": "explore",
            "views": views,
            "events": events,
            "ask": ask,
            **extra,
        }
        for key, since, views, events, ask, extra in entries
    ]


@pytest.fixture
def small(settings, tmp_path):
    """Three features: map (old, asked), tree (older, asked), gallery (never asked)."""
    path = tmp_path / "features.json"
    path.write_text(
        json.dumps(
            catalogue(
                [
                    ("map", "2026-10-01", ["photo_map"], [], True, {"whats_new": 4}),
                    ("tree", "2026-09-01", ["tree"], ["tree.zoom"], True, {}),
                    ("gallery", "2026-09-01", ["gallery"], [], False, {}),
                ]
            )
        ),
        encoding="utf-8",
    )
    settings.FEATURES_FILE = path
    return path


def collaborator(name, joined=datetime.datetime(2026, 9, 1, tzinfo=datetime.UTC)):
    user = make_user(name, display_name=name.title())
    User.objects.filter(pk=user.pk).update(date_joined=joined)
    user.refresh_from_db()
    return user


def use(user, key, day, count=1):
    moment = datetime.datetime.combine(day, datetime.time(12), tzinfo=datetime.UTC)
    return FeatureUsage.objects.create(
        user=user, feature=key, day=day, count=count, first_at=moment, last_at=moment
    )


def days_ago(n):
    return TODAY - datetime.timedelta(days=n)


# --- The catalogue --------------------------------------------------------------------------


def test_the_real_catalogue_is_well_formed():
    data = json.loads(Path(settings.FEATURES_FILE).read_text(encoding="utf-8"))
    errors = features.validate(
        data,
        icons=_icons(),
        url_names=_url_names(),
        events=features.tracked_events(),
        news_seqs={entry["seq"] for entry in whats_new.entries()},
    )
    assert errors == []
    assert len(data) >= 30


def test_every_named_view_is_measured_or_excluded():
    """A new screen must go into phototag/features.json (or, if it is no feature,
    into EXCLUDED_VIEWS)."""
    measured = {view for entry in features.entries() for view in entry.get("views", ())}
    missing = _url_names() - measured - features.EXCLUDED_VIEWS
    assert missing == set(), f"views without a feature: {sorted(missing)}"
    assert features.EXCLUDED_VIEWS <= _url_names()  # no stale exclusions


def test_validation_finds_the_mistakes():
    data = catalogue(
        [
            ("map", "2026-10-01", ["photo_map"], ["map.zoom"], True, {"whats_new": 99}),
            ("map", "2026-13-01", ["nope", "photo_map"], [], "yes", {}),
        ]
    )
    data[1]["name"]["en"] = ""
    data[1]["icon"] = "no_such_icon"
    errors = features.validate(
        data, icons={"map"}, url_names={"photo_map"}, events=set(), news_seqs={1}
    )
    text = "\n".join(errors)
    for expected in (
        "key repeated",
        "name missing «en»",
        "no icon «no_such_icon»",
        "since must be",
        "ask must be",
        "no view named nope",
        "view photo_map already in map",
        "event map.zoom is never tracked",
        "no news entry with seq 99",
    ):
        assert expected in text, expected


def test_the_js_tracks_its_declared_events():
    tracked = features.tracked_events()
    assert {"photo.fullscreen", "photo.version", "immersive.swipe", "then_now.compare"} <= tracked


# --- Recording in the server ----------------------------------------------------------------


def test_a_visit_creates_then_increments_its_row(client, alice):
    client.force_login(alice)

    client.get(reverse("photo_map"))
    client.get(reverse("photo_map"), HTTP_HX_REQUEST="true")  # HTMX counts the same

    row = FeatureUsage.objects.get(user=alice, feature="map")
    assert row.count == 2 and row.day == timezone.localdate()
    assert row.last_at >= row.first_at


def test_errors_anonymous_and_unmeasured_views_do_not_count(client, alice, photo):
    assert client.get(reverse("photo_map")).status_code == 302  # no session
    client.force_login(alice)
    client.get(reverse("photo_detail", args=[999999]))  # 404
    client.get(reverse("photo_image", args=[photo.pk, "400"]))  # excluded

    assert not FeatureUsage.objects.exclude(feature="photo_cataloging").exists()
    assert not FeatureUsage.objects.exists()


def test_tracking_can_be_switched_off(client, alice, settings):
    settings.USAGE_TRACKING = False
    client.force_login(alice)
    client.get(reverse("photo_map"))
    assert not FeatureUsage.objects.exists()


def test_a_failure_to_write_never_breaks_the_request(client, alice, monkeypatch, caplog):
    def broken(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(feature_usage, "record", broken)
    client.force_login(alice)

    assert client.get(reverse("photo_map")).status_code == 200
    assert "usage_record_failed" in caplog.text


def test_the_middleware_adds_at_most_one_query(client, alice, settings):
    client.force_login(alice)
    client.get(reverse("photo_map"))  # today's row exists: the usual case
    settings.USAGE_TRACKING = False
    with CaptureQueriesContext(connection) as without:
        client.get(reverse("photo_map"))
    settings.USAGE_TRACKING = True
    with CaptureQueriesContext(connection) as tracked:
        client.get(reverse("photo_map"))

    def real(queries):  # the savepoint of the test's transaction is not a query
        return [q for q in queries if not q["sql"].startswith(("SAVEPOINT", "RELEASE"))]

    assert len(real(tracked)) - len(real(without)) <= 1


# --- Recording from the browser --------------------------------------------------------------


def post_events(client, names):
    return client.post(reverse("usage_events"), {"events": json.dumps(names)})


def test_declared_events_count_and_unknown_ones_do_not(client, alice):
    client.force_login(alice)

    response = post_events(client, ["photo.fullscreen", "photo.fullscreen", "hack.me", 7])

    assert response.status_code == 204
    assert FeatureUsage.objects.get(feature="fullscreen").count == 2
    assert FeatureUsage.objects.count() == 1


def test_at_most_fifty_events_per_request(client, alice):
    client.force_login(alice)
    post_events(client, ["immersive.swipe"] * 80)
    assert FeatureUsage.objects.get(feature="photo_view").count == 50


def test_events_need_a_session_and_csrf(alice):
    assert post_events(Client(), ["photo.fullscreen"]).status_code == 302  # no session
    strict = Client(enforce_csrf_checks=True)
    strict.force_login(alice)
    assert post_events(strict, ["photo.fullscreen"]).status_code == 403
    assert not FeatureUsage.objects.exists()


def test_a_malformed_batch_is_refused(client, alice):
    client.force_login(alice)
    assert client.post(reverse("usage_events"), {"events": "{"}).status_code == 400
    assert client.post(reverse("usage_events"), {"events": '{"a": 1}'}).status_code == 400


# --- The panel --------------------------------------------------------------------------------


@pytest.fixture
def family(small):
    """Ana, Berta and Carlos (collaborators) and an administrator."""
    ana, berta, carlos = collaborator("ana"), collaborator("berta"), collaborator("carlos")
    admin = make_user("jefa", role="admin")
    for n in (1, 2, 3):
        use(ana, "map", days_ago(n), count=2)
    use(berta, "map", days_ago(5))
    use(ana, "map", days_ago(40), count=3)  # the previous 30 days
    use(carlos, "gallery", days_ago(200))  # only in the monthly totals once folded
    use(admin, "tree", days_ago(1), count=9)
    return ana, berta, carlos, admin


def rows_by_key(panel):
    return {row.key: row for _area, rows in panel.areas for row in rows}


def test_the_panel_counts_people_uses_days_trend_and_last_use(family):
    ana, _berta, _carlos, _admin = family
    rows = rows_by_key(feature_usage.panel("30", today=TODAY))

    map_row = rows["map"]
    assert (map_row.people, map_row.total) == (2, 3)
    assert (map_row.uses, map_row.days) == (7, 4)
    assert map_row.trend == ("↑", 133)  # 7 against 3
    assert map_row.last.date() == days_ago(1)
    assert rows["tree"].uses == 0  # only the administrator used it
    everyone = rows_by_key(feature_usage.panel("30", everyone=True, today=TODAY))
    assert everyone["tree"].uses == 9 and everyone["tree"].total == 4


def test_candidates_to_retire_and_new_features(family, small):
    data = json.loads(small.read_text())
    data.append(catalogue([("fresh", "2026-12-01", ["upload"], [], True, {})])[0])
    small.write_text(json.dumps(data))
    rows = rows_by_key(feature_usage.panel("30", today=TODAY))

    assert not rows["map"].candidate  # two people in 90 days
    assert rows["tree"].candidate and rows["gallery"].candidate  # nobody (collaborators)
    assert rows["fresh"].new and not rows["fresh"].candidate  # just released
    panel = feature_usage.panel("30", today=TODAY)
    assert panel.candidates == 2 and panel.by_half == 1 and panel.by_all == 0
    assert feature_usage.candidates_count(today=TODAY) == 2


def test_the_panel_page_is_for_administrators(client, family, admin_user):
    ana = family[0]
    client.force_login(ana)
    assert client.get(reverse("usage_panel")).status_code == 403
    client.force_login(admin_user)

    content = client.get(reverse("usage_panel"), {"period": "90"}).content.decode()

    assert "Uso de funcionalidades" in content and "Func map" in content
    assert "Candidata a retirar" in content and "2 de 3" in content
    assert 'href="?period=90" aria-current="true"' in content


def test_a_feature_shows_who_uses_it_who_never_did_and_the_answers(client, family, admin_user):
    ana, berta, carlos, _admin = family
    UsageQuestion.objects.create(
        user=carlos, feature="map", answer="other", text="Me mareo con los mapas"
    )
    UsageQuestion.objects.create(user=berta, feature="map", answer="unknown")
    client.force_login(admin_user)

    content = client.get(reverse("usage_feature", args=["map"])).content.decode()

    assert "Ana" in content and "Carlos" in content  # Carlos never used it
    assert "«Me mareo con los mapas»" in content
    detail = feature_usage.feature_detail("map", "30", today=TODAY)
    assert [item["user"] for item in detail["users"]] == [ana, berta]
    assert detail["never"] == [carlos]
    assert {a["answer"]: a["count"] for a in detail["answers"]}["unknown"] == 1
    assert len(detail["weeks"]) == feature_usage.WEEKS and sum(u for _w, u in detail["weeks"]) == 10
    assert client.get(reverse("usage_feature", args=["nope"])).status_code == 404


def test_a_person_shows_what_they_use_and_what_never(client, family, admin_user):
    ana = family[0]
    detail = feature_usage.user_detail(ana, "30", today=TODAY)
    assert [item["entry"]["key"] for item in detail["used"]] == ["map"]
    assert {item["entry"]["key"] for item in detail["never"]} == {"tree", "gallery"}
    assert detail["days"] == 3
    client.force_login(admin_user)
    assert "Func tree" in client.get(reverse("usage_user", args=[ana.pk])).content.decode()


# --- Maintenance ------------------------------------------------------------------------------


def test_old_detail_becomes_monthly_totals(family, settings):
    settings.USAGE_DETAIL_DAYS = 180
    carlos = family[2]

    assert feature_usage.fold_old_detail(today=TODAY) == 1

    monthly = FeatureUsageMonthly.objects.get()
    assert (monthly.user, monthly.feature, monthly.days, monthly.uses) == (carlos, "gallery", 1, 1)
    assert monthly.month == days_ago(200).replace(day=1)
    assert not FeatureUsage.objects.filter(user=carlos).exists()
    rows = rows_by_key(feature_usage.panel("365", today=TODAY))
    assert rows["gallery"].uses == 1  # the 12 months still see it
    assert feature_usage.fold_old_detail(today=TODAY) == 0


def test_the_report_command(family):
    out = StringIO()
    call_command("usage_report", "--days", "90", stdout=out)
    text = out.getvalue()
    assert "Uso de funcionalidades" in text and "Func map" in text and "candidata" in text


# --- Questions in Inicio --------------------------------------------------------------------


@pytest.fixture
def regular(small):
    """A collaborator active 6 days who used only the gallery."""
    user = collaborator("dora")
    for n in range(1, 7):
        use(user, "gallery", days_ago(n))
    return user


def test_the_oldest_unused_feature_is_asked(regular):
    question = feature_usage.question_for(regular, now=NOW)

    assert question.feature == "tree"  # older than map; gallery has ask: false
    assert feature_usage.question_for(regular, now=NOW) == question  # until answered


def test_one_question_a_week_and_never_the_same(regular):
    first = feature_usage.question_for(regular, now=NOW)
    feature_usage.answer(regular, first.pk, "not_needed", now=NOW)

    assert feature_usage.question_for(regular, now=NOW + datetime.timedelta(days=3)) is None
    later = feature_usage.question_for(regular, now=NOW + datetime.timedelta(days=8))
    assert later.feature == "map"
    feature_usage.answer(regular, later.pk, "dismissed")
    assert feature_usage.question_for(regular, now=NOW + datetime.timedelta(days=20)) is None


def test_no_question_too_soon_for_the_feature_or_the_person(small, regular, settings):
    settings.USAGE_ASK_AFTER_DAYS = 120  # both features too recent
    assert feature_usage.question_for(regular, now=NOW) is None
    settings.USAGE_ASK_AFTER_DAYS = 21
    newcomer = collaborator("eva", joined=NOW - datetime.timedelta(days=3))
    for n in range(1, 4):
        use(newcomer, "gallery", days_ago(n))
    assert feature_usage.question_for(newcomer, now=NOW) is None
    quiet = collaborator("fede")
    use(quiet, "gallery", days_ago(1))  # one active day, not five
    assert feature_usage.question_for(quiet, now=NOW) is None


def test_no_question_for_what_was_used_or_with_news_or_celebrations_waiting(regular):
    from gamification.models import Celebration

    use(regular, "tree", days_ago(30))
    assert feature_usage.question_for(regular, now=NOW).feature == "map"
    UsageQuestion.objects.all().delete()

    User.objects.filter(pk=regular.pk).update(whats_new_seen=0)
    regular.refresh_from_db()
    assert feature_usage.question_for(regular, now=NOW) is None
    User.objects.filter(pk=regular.pk).update(whats_new_seen=whats_new.latest_seq())
    regular.refresh_from_db()
    Celebration.objects.create(user=regular, kind="level", level=2)
    assert feature_usage.question_for(regular, now=NOW) is None


def test_administrators_and_switched_off_questions_are_never_asked(small, admin_user, settings):
    assert feature_usage.question_for(admin_user, now=NOW) is None
    settings.USAGE_ASK = False
    assert feature_usage.question_for(collaborator("gema"), now=NOW) is None


def test_the_card_in_inicio_and_each_answer(client, regular, monkeypatch):
    monkeypatch.setattr(timezone, "now", lambda: NOW)
    client.force_login(regular)
    content = client.get(reverse("home")).content.decode()
    question = UsageQuestion.objects.get()
    assert "¿Has probado Func tree?" in content and 'value="not_needed"' in content
    url = reverse("usage_answer", args=[question.pk])

    assert client.post(url, {"answer": "other"}).status_code == 400  # «Otra cosa» needs text
    answered = client.post(url, {"answer": "confusing"}, HTTP_HX_REQUEST="true")
    assert "Gracias, lo revisaremos" in answered.content.decode()
    question.refresh_from_db()
    assert question.answer == "confusing" and question.answered_at == NOW
    assert client.post(url, {"answer": "unknown"}).status_code == 200  # already answered
    question.refresh_from_db()
    assert question.answer == "confusing"


def test_unknown_shows_the_news_and_other_keeps_the_text(client, small, regular):
    question = UsageQuestion.objects.create(user=regular, feature="map")
    client.force_login(regular)

    content = client.post(
        reverse("usage_answer", args=[question.pk]), {"answer": "unknown"}
    ).content.decode()

    news = next(e for e in whats_new.entries() if e["seq"] == 4)
    assert news["title"]["es"] in content and "Probar" in content
    other = UsageQuestion.objects.create(user=regular, feature="tree")
    client.post(reverse("usage_answer", args=[other.pk]), {"answer": "other", "text": "x" * 300})
    other.refresh_from_db()
    assert other.answer == "other" and len(other.text) == 200


def test_answers_are_only_ones_own(client, small, regular, alice):
    question = UsageQuestion.objects.create(user=regular, feature="map")
    client.force_login(alice)
    assert (
        client.post(reverse("usage_answer", args=[question.pk]), {"answer": "unknown"}).status_code
        == 404
    )


def test_using_it_after_the_question_is_noted(client, small, regular):
    question = UsageQuestion.objects.create(user=regular, feature="map", answer="unknown")
    client.force_login(regular)
    client.get(reverse("photo_map"))
    client.get(reverse("photo_map"))

    question.refresh_from_db()
    assert question.used_after is not None


# --- Elsewhere --------------------------------------------------------------------------------


def test_the_profile_says_what_is_noted(client, alice):
    client.force_login(alice)
    content = client.get(reverse("profile")).content.decode()
    assert "se anota qué funcionalidades usas" in content


def test_the_pages_carry_the_events_url(client, alice, settings):
    client.force_login(alice)
    assert (
        f'data-usage-url="{reverse("usage_events")}"'
        in client.get(reverse("gallery")).content.decode()
    )
    settings.USAGE_TRACKING = False
    assert "data-usage-url" not in client.get(reverse("gallery")).content.decode()
