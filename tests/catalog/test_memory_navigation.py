"""«Recuerdo del día» opens its memory: the event's page, or the photo within its day
(docs/spec/home.md)."""

import datetime
import random
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from django.urls import reverse
from django.utils import translation

from catalog.models import EventType, Photo
from catalog.services import gallery, home
from tests.catalog.test_colorize_jobs import another_photo
from tests.catalog.test_event_detail import _cover
from tests.catalog.test_gallery_navigation import links
from tests.helpers import add_event

pytestmark = pytest.mark.django_db
EXACT = Photo.DatePrecision.EXACT
TITLE = "Cumpleaños de Yolanda"


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


def _dated(photo, day, precision=EXACT):
    Photo.objects.filter(pk=photo.pk).update(date_value=day, date_precision=precision)
    photo.refresh_from_db()
    return photo


@pytest.fixture
def party(photo):
    """Three photos of «Cumpleaños de Yolanda» on three days (page order, newest first:
    a, b, c), one of another birthday dated next to them, and one without an event."""
    birthday = EventType.objects.get(name="Cumpleaños")
    a, b, c, other, loose = [photo, *(another_photo(photo, i) for i in range(1, 5))]
    for item, day in [(a, 3), (b, 2), (c, 1), (other, 4), (loose, 5)]:
        _dated(item, datetime.date(1990, 5, day))
    for item in (b, a, c):
        add_event(item, birthday, TITLE)
    add_event(other, birthday, "Cumpleaños de Pedro")
    return birthday, (a, b, c), other, loose


def _query(url):
    return parse_qs(urlsplit(url).query)


# ---------------------------------------------------------------------------
# With an event: its page
# ---------------------------------------------------------------------------


def test_the_memory_of_an_event_links_to_its_page(party, alice):
    birthday, (a, b, c), _other, _loose = party

    memory = home.describe(b, alice, datetime.date(2026, 12, 7))

    assert memory["title"] == TITLE
    assert memory["url"].startswith(reverse("event_detail", args=[birthday.pk]) + "?")
    assert _query(memory["url"]) == {"d": [TITLE], "from": ["memory"], "photo": [str(b.pk)]}


def test_the_card_on_inicio_uses_that_link(client, party, alice, monkeypatch):
    birthday, (a, b, c), _other, _loose = party
    memory = home.describe(b, alice, datetime.date(2026, 12, 7))
    monkeypatch.setattr(home, "memory_for", lambda *args, **kwargs: memory)
    client.force_login(alice)

    html = client.get(reverse("home")).content.decode()

    card = html.split('class="memory-card"', 1)[1].split(">", 1)[0]
    assert f'href="{memory["url"].replace("&", "&amp;")}"' in card


def test_the_event_page_from_the_memory_starts_with_its_photo_and_goes_back_home(
    client, party, alice
):
    birthday, (a, b, c), _other, _loose = party
    client.force_login(alice)
    url = home.describe(c, alice, datetime.date(2026, 12, 7))["url"]

    html = client.get(url).content.decode()

    cover = _cover(html).group(2)
    assert cover.index(reverse("photo_image", args=[c.pk, "400"])) == cover.index("<img") + len(
        '<img src="'
    )
    back = html.split('class="detail-back-link"', 1)[1].split(">", 1)[0]
    assert f'href="{reverse("home")}"' in back
    # Opened from elsewhere: back to Eventos.
    plain = client.get(reverse("event_detail", args=[birthday.pk]), {"d": TITLE}).content.decode()
    assert f'href="{reverse("events")}"' in plain.split('class="detail-back-link"', 1)[1]


def test_a_photo_not_of_the_event_does_not_lead_the_cover(client, party, alice):
    birthday, _photos, other, _loose = party
    client.force_login(alice)

    html = client.get(
        reverse("event_detail", args=[birthday.pk]),
        {"d": TITLE, "from": "memory", "photo": other.pk},
    ).content.decode()

    assert reverse("photo_image", args=[other.pk, "400"]) not in _cover(html).group(2)


def test_photos_opened_from_the_event_move_only_through_it(client, party, alice):
    birthday, (a, b, c), other, _loose = party
    client.force_login(alice)
    html = client.get(reverse("event_detail", args=[birthday.pk]), {"d": TITLE}).content.decode()
    href = html.split(f'href="{reverse("photo_detail", args=[b.pk])}?', 1)[1].split('"', 1)[0]
    nav = parse_qs(href.replace("&amp;", "&"))["g"][0]
    assert parse_qs(nav) == {"event": [str(birthday.pk)], "d": [TITLE]}

    # In the order of the event's page, never another birthday, nothing after the last.
    assert gallery.neighbours(a, nav, alice) == (None, b.pk)
    assert gallery.neighbours(b, nav, alice) == (a.pk, c.pk)
    assert gallery.neighbours(c, nav, alice) == (b.pk, None)
    prev, nxt = links(
        client.get(reverse("photo_detail", args=[c.pk]), {"g": nav, "edit": "1"}).content.decode()
    )
    assert reverse("photo_detail", args=[b.pk]) in prev and nxt == ""


# ---------------------------------------------------------------------------
# Without an event: the photo, within its day
# ---------------------------------------------------------------------------


def test_without_an_event_it_moves_only_through_that_day(client, photo, alice):
    morning, evening, next_day, other_year = [photo, *(another_photo(photo, i) for i in (1, 2, 3))]
    day = datetime.date(1985, 8, 15)
    _dated(morning, day)
    _dated(evening, day)
    _dated(next_day, day + datetime.timedelta(days=1))
    _dated(other_year, day.replace(year=1984))

    url = home.describe(morning, alice, datetime.date(2026, 12, 7))["url"]

    assert url.startswith(reverse("photo_detail", args=[morning.pk]) + "?")
    nav = _query(url)["g"][0]
    assert nav == f"same_day={morning.pk}"
    # The same day follows the scan (gallery-order-by-event-and-place.md): morning first.
    assert gallery.neighbours(morning, nav, alice) == (None, evening.pk)
    assert gallery.neighbours(evening, nav, alice) == (morning.pk, None)


def test_alone_that_day_or_without_an_exact_date_no_arrows(client, photo, alice):
    lonely, same_year = photo, another_photo(photo, 1)
    _dated(lonely, datetime.date(1985, 8, 15))
    _dated(same_year, datetime.date(1985, 1, 1), Photo.DatePrecision.YEAR)
    client.force_login(alice)

    for item in (lonely, same_year):
        url = home.describe(item, alice, datetime.date(2026, 12, 7))["url"]
        assert _query(url) == {"g": [f"only={item.pk}"]}
        html = client.get(f"{url}&edit=1").content.decode()
        assert links(html) == ("", "")
        assert 'rel="next"' not in html and 'rel="prev"' not in html
    # Same day only counts exact dates.
    assert gallery.neighbours(same_year, f"same_day={same_year.pk}", alice) == (None, None)


def test_navigation_only_filters_never_reach_the_gallery(client, photo, alice, monkeypatch):
    from catalog import presenters

    birthday = EventType.objects.get(name="Cumpleaños")
    add_event(photo, birthday, TITLE)
    monkeypatch.setattr(presenters, "photo_is_complete", lambda *args: True)
    client.force_login(alice)

    for nav, gallery_query in [
        (f"only={photo.pk}", ""),
        (f"same_day={photo.pk}", ""),
        (f"event={birthday.pk}&d={TITLE}", f"event={birthday.pk}"),
    ]:
        html = client.get(reverse("photo_detail", args=[photo.pk]), {"g": nav}).content.decode()
        root = html.split('id="photo-immersive"', 1)[1].split(">", 1)[0]
        expected = reverse("gallery") + (f"?{gallery_query}&amp;" if gallery_query else "?")
        assert f'data-gallery-url="{expected}focus={photo.pk}"' in root
    # And the gallery shows no chip nor «Borrar filtros» for them.
    response = client.get(reverse("gallery"), {"same_day": photo.pk, "only": photo.pk})
    assert response.context["has_filters"] is False


# ---------------------------------------------------------------------------
# Choosing the memory
# ---------------------------------------------------------------------------


def test_photos_of_an_event_are_chosen_first():
    today = datetime.date(2026, 12, 7)

    def row(pk, in_event):
        return SimpleNamespace(
            pk=pk,
            date_value=datetime.date(1990, 12, 7),
            date_precision=EXACT,
            known_faces=1,
            sharpness=0,
            told=False,
            in_event=in_event,
        )

    rows = [row(1, True), row(2, False)]
    rng = random.Random(7)
    picks = [home._choose(rows, today, rng).pk for _ in range(400)]

    assert 0.65 < picks.count(1) / len(picks) < 0.85  # 3 to 1


def test_candidates_know_whether_they_have_an_event(party, alice):
    _birthday, (a, b, c), _other, loose = party
    from catalog.models import Face, Person

    person = Person.objects.create(display_name="Yolanda")
    for item in (a, loose):
        Photo.objects.filter(pk=item.pk).update(status=Photo.Status.CATALOGED)
        Face.objects.create(photo=item, x=10, y=10, w=50, h=50, person=person)

    rows = {row.pk: row.in_event for row in home._candidates(alice, datetime.date(2026, 12, 7))}

    assert rows == {a.pk: True, loose.pk: False}
