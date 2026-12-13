"""Event photos ordered by date, newest first, grouped by year
(docs/spec/event-detail-redesign.md)."""

import datetime
import itertools
import re

import pytest
from django.urls import reverse
from django.utils import timezone, translation

from catalog.models import EventType, Photo, Scan
from catalog.services import event_order, gallery
from tests.helpers import add_event
from videos.services.sources import event as event_source

pytestmark = pytest.mark.django_db
P = Photo.DatePrecision
TITLE = "Cumpleaños de María"

_numbers = itertools.count(1)


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


def _scan(days_ago=0):
    number = next(_numbers)
    return Scan.objects.create(
        reviewed=True,
        sha256=f"{number:064d}",
        file_name="s.jpg",
        processed_at=timezone.now() - datetime.timedelta(days=days_ago),
    )


def _photo(scan, index, year=None, precision=P.YEAR, day=None, source=None):
    date_value = None
    if year:
        date_value = datetime.date(year, *(day or (1, 1)))
    return Photo.objects.create(
        scan=scan,
        file_name=source.file_name if source else f"p{next(_numbers)}.jpg",
        index=index,
        width=source.width if source else 800,
        height=source.height if source else 600,
        date_value=date_value,
        date_precision=precision if year else "",
    )


def _rows(*photos):
    return list(Photo.objects.filter(pk__in=[p.pk for p in photos]).select_related("scan"))


def _labels(groups):
    return [(group.label, [p.pk for p in group.photos]) for group in groups]


def test_years_newest_first_exact_dates_then_album_order():
    old, new = _scan(days_ago=2), _scan(days_ago=1)
    year_b = _photo(new, 0, 1992)
    year_a = _photo(old, 1, 1992)
    exact_early = _photo(new, 2, 1992, P.EXACT, (3, 1))
    exact_late = _photo(old, 0, 1992, P.EXACT, (6, 1))
    other = _photo(old, 2, 1996)
    groups = event_order.for_display(_rows(year_b, year_a, exact_early, exact_late, other))
    assert _labels(groups) == [
        ("1996", [other.pk]),
        ("1992", [exact_late.pk, exact_early.pk, year_a.pk, year_b.pk]),
    ]
    assert groups[1].count == 4


def test_decade_only_after_the_years_of_its_decade_and_undated_last():
    scan = _scan()
    p95 = _photo(scan, 0, 1995)
    decade80 = _photo(scan, 1, 1980, P.DECADE)
    p88 = _photo(scan, 2, 1988)
    decade90 = _photo(scan, 3, 1990, P.DECADE)
    undated = _photo(_scan(), 0)
    groups = event_order.for_display(_rows(undated, decade80, p88, p95, decade90))
    assert [g.label for g in groups] == ["1995", "Años 90", "1988", "Años 80", "Sin fecha"]
    assert groups[-1].photos == [undated]


def test_an_undated_photo_inherits_the_single_year_of_its_scan():
    scan = _scan()
    a, b = _photo(scan, 0, 1992), _photo(scan, 1, 1992, P.EXACT, (5, 4))
    undated = _photo(scan, 2)
    groups = event_order.for_display(_rows(undated))
    assert _labels(groups) == [("1992", [undated.pk])]
    assert groups[0].photos[0].inferred_year is True
    groups = event_order.for_display(_rows(a, b, undated))
    assert [p.inferred_year for p in groups[0].photos] == [False, False, True]


def test_no_inherited_year_when_the_scan_mixes_years():
    scan = _scan()
    _photo(scan, 0, 1992)
    _photo(scan, 1, 1993)
    undated = _photo(scan, 2)
    groups = event_order.for_display(_rows(undated))
    assert _labels(groups) == [("Sin fecha", [undated.pk])]
    assert undated.pk == groups[0].photos[0].pk and not groups[0].photos[0].inferred_year


# ---------------------------------------------------------------------------
# Navigation, videos and the event page
# ---------------------------------------------------------------------------


@pytest.fixture
def birthday(photo):
    """Photos of 1990, 1992 and 1994 (year only) of one event, from separate scans."""
    cumple = EventType.objects.get(name="Cumpleaños")
    photos = [
        _photo(_scan(days_ago=day), 0, year, source=photo)
        for day, year in ((3, 1990), (2, 1994), (1, 1992))
    ]
    for each in photos:
        add_event(each, cumple, TITLE)
    return cumple, photos


def test_navigation_follows_the_page_order(birthday):
    cumple, photos = birthday
    visible = {p.pk for p in photos}
    assert gallery._event_order((cumple, TITLE), visible) == [
        photos[1].pk,
        photos[2].pk,
        photos[0].pk,
    ]


def test_videos_keep_album_order(birthday):
    cumple, photos = birthday
    rows = list(event_source.event_photos(cumple, TITLE).select_related("scan"))
    assert event_source.in_order(rows) == photos


def _page(client, user, event_type):
    client.force_login(user)
    url = reverse("event_detail", args=[event_type.pk]) + "?d=" + TITLE
    response = client.get(url)
    assert response.status_code == 200
    return response.content.decode()


def test_one_heading_per_year_newest_first(client, alice, birthday):
    html = _page(client, alice, birthday[0])
    headings = re.findall(
        r'<h3 class="event-year-title">(\d+) <span class="muted">· (.*?)</span>', html
    )
    assert headings == [("1994", "1 foto"), ("1992", "1 foto"), ("1990", "1 foto")]


def test_no_headings_for_a_single_year(client, alice, photo):
    cumple = EventType.objects.get(name="Cumpleaños")
    for index in range(2):
        add_event(_photo(_scan(), index, 1992, source=photo), cumple, TITLE)
    assert "event-year-title" not in _page(client, alice, cumple)


def test_inferred_year_mark_on_the_card(client, alice, photo):
    cumple = EventType.objects.get(name="Cumpleaños")
    scan = _scan()
    _photo(scan, 0, 1992, source=photo)
    add_event(_photo(scan, 1, source=photo), cumple, TITLE)
    html = _page(client, alice, cumple)
    assert 'title="Año deducido de las otras fotos del mismo escaneo">≈' in html
