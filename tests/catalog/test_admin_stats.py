"""Administración → «Origen y colaboración» (docs/spec/admin-stats.md)."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone, translation

from catalog.models import (
    Anecdote,
    Answer,
    Photo,
    PhotoStory,
    Proposal,
    Question,
    Scan,
    Upload,
    Vote,
)
from catalog.services import admin_stats
from gamification.models import ScoreEvent
from tests.catalog.test_photo_origin import make_scan
from tests.conftest import make_user

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


def long_ago(days):
    return timezone.now() - datetime.timedelta(days=days)


def proposal(author, photo, status=Proposal.Status.OPEN, kind=Proposal.Kind.DATE, when=None):
    return Proposal.objects.create(
        photo=photo,
        kind=kind,
        author=author,
        status=status,
        value={"year": 1990, "precision": "year"},
        created_at=when or timezone.now(),
    )


def vote(user, item, value=Vote.UP, when=None):
    created = Vote.objects.create(proposal=item, user=user, value=value)
    if when:
        Vote.objects.filter(pk=created.pk).update(created_at=when)
    return created


@pytest.fixture
def uploads():
    maria, pablo = make_user("maria"), make_user("pablo")
    old = make_scan((), photos=3)  # the scanner folder, long ago
    Scan.objects.filter(pk=old.pk).update(processed_at=long_ago(400))
    make_scan((Upload.Kind.MOBILE_PAGE,), user=maria, photos=2)
    make_scan((Upload.Kind.SINGLE,), user=maria, photos=1)
    make_scan((Upload.Kind.SCAN,), user=pablo, photos=4)
    return maria, pablo


# --- Access -------------------------------------------------------------------------------


def test_only_admins_open_it(client, alice, admin_user):
    url = reverse("admin_stats")
    assert client.get(url).status_code == 302  # login
    client.force_login(alice)
    assert client.get(url).status_code in (302, 403)
    client.force_login(admin_user)
    assert client.get(url).status_code == 200


def test_it_is_linked_from_the_admin_home(client, admin_user):
    client.force_login(admin_user)
    html = client.get(reverse("admin_home")).content.decode()
    assert reverse("admin_stats") in html
    assert "Cuántas fotos entran por cada vía y quién colabora" in html


# --- Origin and uploads -------------------------------------------------------------------


def test_totals_by_origin_and_by_user(uploads):
    maria, pablo = uploads
    data = admin_stats.compute("all")
    cards = {card["key"]: card for card in data["origin"]["cards"]}
    assert data["origin"]["total"] == 10
    assert (cards["scan"]["count"], cards["mobile"]["count"], cards["single"]["count"]) == (7, 2, 1)
    assert cards["scan"]["scans"] == 2 and cards["scan"]["percent"] == 70
    rows = {row["user_id"]: row for row in data["uploads"]["rows"]}
    assert [c["count"] for c in rows[maria.pk]["cells"]] == [0, 2, 1]
    assert [c["count"] for c in rows[pablo.pk]["cells"]] == [4, 0, 0]
    assert rows[None]["scanner"] and rows[None]["total"] == 3
    # ordered by total; every number links to the gallery with origin + uploader
    assert [row["total"] for row in data["uploads"]["rows"]] == [4, 3, 3]
    assert rows[maria.pk]["cells"][1]["url"] == f"/gallery/?origin=mobile&uploader={maria.pk}"
    assert rows[None]["total_url"] == "/gallery/?uploader=scanner"


def test_the_footer_adds_up_the_rows(uploads):
    data = admin_stats.compute("all")["uploads"]
    for i in range(3):
        assert data["totals"][i]["count"] == sum(row["cells"][i]["count"] for row in data["rows"])
    assert data["total"] == sum(row["total"] for row in data["rows"])


def test_discarded_photos_do_not_count(uploads):
    Photo.objects.filter(scan__uploads__kind=Upload.Kind.MOBILE_PAGE).update(discarded=True)
    cards = {c["key"]: c for c in admin_stats.compute("all")["origin"]["cards"]}
    assert cards["mobile"]["count"] == 0


def test_the_period_limits_the_uploads_not_the_totals(uploads):
    data = admin_stats.compute("30d")
    assert data["origin"]["total"] == 10  # current total, whatever the period
    assert data["origin"]["period_total"] == 7
    assert None not in {row["user_id"] for row in data["uploads"]["rows"]}


def test_the_page_shows_the_table_with_its_links(client, admin_user, uploads):
    client.force_login(admin_user)
    html = client.get(reverse("admin_stats")).content.decode()
    assert "Subidas por usuario" in html and "Carpeta del escáner" in html
    assert "<tfoot>" in html
    assert (
        'role="img" aria-label="Reparto: 70 % escaneadas, 20 % con el móvil, 10 % subidas a mano"'
        in html
    )
    assert "/gallery/?origin=single&amp;uploader=" in html


# --- Collaboration ------------------------------------------------------------------------


@pytest.fixture
def collaboration(photo):
    maria, pablo = make_user("maria"), make_user("pablo")
    make_user("idle")
    accepted = [proposal(maria, photo, Proposal.Status.ACCEPTED) for _ in range(6)]
    rejected = [proposal(maria, photo, Proposal.Status.REJECTED) for _ in range(6)]
    face = proposal(maria, photo, Proposal.Status.ACCEPTED, Proposal.Kind.FACE_IDENTITY)
    proposal(maria, photo, Proposal.Status.ACCEPTED, Proposal.Kind.FACE_IDENTITY, long_ago(90))
    for item in accepted:
        vote(pablo, item, Vote.UP)  # right
    for item in rejected[:3]:
        vote(pablo, item, Vote.DOWN)  # right
    for item in rejected[3:]:
        vote(pablo, item, Vote.UP)  # wrong
    vote(pablo, proposal(maria, photo), Vote.UP)  # open: does not count
    vote(pablo, face, Vote.UP, when=long_ago(90))  # outside 30 days
    PhotoStory.objects.create(photo=photo, author=maria)
    Anecdote.objects.create(author=maria, text="Una vez…")
    question = Question.objects.create(photo=photo, author=maria, text="¿Dónde es?")
    Answer.objects.create(question=question, author=pablo, text="En la playa")
    ScoreEvent.objects.create(user=maria, points=40, reason="proposal.face", ref_id="1")
    ScoreEvent.objects.create(
        user=maria, points=500, reason="proposal.face", ref_id="2", created_at=long_ago(90)
    )
    return maria, pablo


def people(period="all"):
    return {row["name"]: row for row in admin_stats.compute(period)["people"]}


def test_collaboration_by_user(collaboration):
    rows = people()
    maria, pablo = rows["maria"], rows["pablo"]
    assert maria["faces"] == 2 and maria["proposals"] == 15
    assert maria["stories"] == 1 and maria["anecdotes"] == 1 and maria["points"] == 540
    assert pablo["votes"] == 14 and pablo["answers"] == 1
    assert rows["idle"]["idle"] and not maria["idle"]


def test_accuracy_counts_closed_votes_against_the_outcome(collaboration):
    pablo = people()["pablo"]
    # 13 closed votes (the face too, all time): 6 👍 accepted + 3 👎 rejected + 1 👍 accepted
    # right, 3 👍 rejected wrong; the open one does not count.
    assert pablo["accuracy"] == round(100 * 10 / 13)
    assert pablo["accuracy_warn"]  # 77 % < 80 %
    assert people()["maria"]["accuracy"] is None  # no votes: «—»


def test_fewer_than_ten_closed_votes_is_a_dash(collaboration):
    assert people("30d")["pablo"]["accuracy"] == round(100 * 9 / 12)
    for item in Vote.objects.filter(user__username="pablo").order_by("pk")[:4]:
        item.delete()
    assert people("30d")["pablo"]["accuracy"] is None


def test_the_period_limits_the_collaboration(collaboration):
    rows = people("30d")
    assert rows["maria"]["faces"] == 1 and rows["maria"]["points"] == 40
    assert rows["pablo"]["votes"] == 13


def test_summary(collaboration, photo):
    Photo.objects.filter(pk=photo.pk).update(status=Photo.Status.CATALOGED)
    Scan.objects.filter(pk=photo.scan_id).update(reviewed=True)
    summary = admin_stats.compute("all")["summary"]
    assert (summary["catalogued"], summary["total"], summary["percent"]) == (1, 1, 100)
    assert summary["open"] == 1
    assert summary["active_month"] == 2 and summary["active_users"] == 3


def test_sorting_on_the_server_with_aria_sort(client, admin_user, collaboration):
    client.force_login(admin_user)
    html = client.get(reverse("admin_stats"), {"sort": "votes", "dir": "asc"}).content.decode()
    table = html.split('class="stats-table stats-people"', 1)[1]
    head = table.split("</thead>", 1)[0]
    assert head.count('aria-sort="ascending"') == 1
    votes_header = head.split('aria-sort="ascending"', 1)[1].split("</th>", 1)[0]
    assert "Votos" in votes_header and "dir=desc" in votes_header
    body = table.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
    position = {name: body.index(f">{name}</a>") for name in ("maria", "pablo", "idle")}
    assert max(position, key=position.get) == "idle"  # nothing in the period: last
    assert position["maria"] < position["pablo"]  # 0 votes before 14
    assert 'class="stats-idle"' in body
    assert "Acierto = votos que coincidieron con la decisión final." in html


def test_default_sort_is_points_descending(collaboration):
    rows = admin_stats.sorted_people(admin_stats.compute("all")["people"], "points", "desc")
    assert [row["name"] for row in rows][:2] == ["maria", "pablo"]
    assert rows[-1]["idle"]


def test_queries_do_not_grow_with_users(django_assert_max_num_queries, collaboration, photo):
    with django_assert_max_num_queries(25) as small:
        admin_stats.compute("all")
    for i in range(20):
        user = make_user(f"extra{i}")
        vote(user, proposal(user, photo))
    with django_assert_max_num_queries(len(small.captured_queries)):
        admin_stats.compute("all")


def test_the_cache_and_recalculate(client, admin_user, uploads):
    client.force_login(admin_user)
    first = admin_stats.stats("all")
    make_scan((Upload.Kind.SINGLE,), photos=5)
    assert admin_stats.stats("all")["origin"]["total"] == first["origin"]["total"]
    response = client.post(reverse("admin_stats_refresh"), {"period": "all"})
    assert response.status_code == 302
    assert admin_stats.stats("all")["origin"]["total"] == first["origin"]["total"] + 5


def test_relative_days():
    now = timezone.now()
    assert admin_stats.relative_day(now, now) == "hoy"
    assert admin_stats.relative_day(now - datetime.timedelta(days=1), now) == "ayer"
    assert admin_stats.relative_day(now - datetime.timedelta(days=3), now) == "hace 3 d"
    assert admin_stats.relative_day(now - datetime.timedelta(days=15), now) == "hace 2 sem"
    assert admin_stats.relative_day(None) == "—"
