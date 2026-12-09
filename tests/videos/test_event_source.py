import datetime

import pytest
from django.test import override_settings
from django.utils import timezone

from catalog.models import EventType, Person, Scan
from tests.videos.conftest import make_photo
from videos.services.sources import event as source

pytestmark = pytest.mark.django_db
WEDDING = "Boda de Luis y Ana"


@pytest.fixture
def boda(db):
    return EventType.objects.get(name="Boda")


def _wedding(boda, count=8, **fields):
    return [make_photo(boda, WEDDING, year=1985, **fields) for _ in range(count)]


def test_only_visible_photos_of_that_type_and_description(boda):
    photos = _wedding(boda, 8)
    make_photo(boda, "Otra boda", year=1985)
    make_photo(EventType.objects.get(name="Navidad"), WEDDING, year=1985)
    make_photo(boda, WEDDING, year=1985, discarded=True)
    make_photo(boda, "boda DE luis y ana ", year=1985)  # case and spaces do not matter

    selection = source.select(boda, " boda de luis y ana")
    assert len(selection.photos) == 9
    assert set(photos) < set(selection.photos)
    assert selection.title == WEDDING  # as most photos write it
    assert selection.enough


def test_no_description_is_not_an_event(boda):
    make_photo(boda, "", year=1985)
    assert not source.select(boda, "").photos


@override_settings(VIDEO_EVENT_MIN_PHOTOS=8)
def test_minimum_photos(boda):
    _wedding(boda, 7)
    selection = source.select(boda, WEDDING)
    assert not selection.enough and selection.min_photos == 8


def test_order_by_exact_dates_or_by_album(boda):
    later = make_photo(boda, WEDDING, date=datetime.date(1985, 6, 2), precision="exact")
    earlier = make_photo(boda, WEDDING, date=datetime.date(1985, 6, 1), precision="exact")
    assert source.select(boda, WEDDING).photos == [earlier, later]

    # One photo dated only by year: album order (scan processing time, then position).
    old_scan = Scan.objects.create(
        reviewed=True,
        sha256="c" * 64,
        file_name="a.jpg",
        processed_at=timezone.now() - datetime.timedelta(days=1),
    )
    first = make_photo(boda, WEDDING, year=1985, scan=old_scan, index=1)
    zeroth = make_photo(boda, WEDDING, year=1985, scan=old_scan, index=0)
    assert source.select(boda, WEDDING).photos[:2] == [zeroth, first]


@override_settings(VIDEO_MAX_FRAMES=3)
def test_maximum_by_score_keeping_the_order_and_duplicates_out(boda):
    person = Person.objects.create(display_name="Luis")
    rows = [
        make_photo(boda, WEDDING, year=1985, sharpness=s, phash=f"{i:x}" * 16 if i else "")
        for i, s in enumerate((10, 90, 20, 80, 70))
    ]
    # One bit away from rows[1] (far from the others, which differ in 16+ bits).
    duplicate = make_photo(boda, WEDDING, year=1985, sharpness=5, phash="1" * 15 + "0")
    with_luis = make_photo(boda, WEDDING, year=1985, faces=[(1, 1, 50, 50, person)], sharpness=1)

    selection = source.select(boda, WEDDING)
    assert duplicate in selection.duplicates and duplicate not in selection.photos
    chosen = [p for p in selection.photos if p.pk in selection.chosen]
    # Identified people weigh as much as sharpness: the blurry photo of Luis beats rows[4].
    assert chosen == [rows[1], rows[3], with_luis]
    # The form can swap them.
    assert [i.pk for i in selection.items({rows[0].pk, rows[1].pk})] == [rows[0].pk, rows[1].pk]


def test_selection_years_and_fingerprint(boda):
    rows = [make_photo(boda, WEDDING, year=year) for year in (1985, 1986)]
    selection = source.select(boda, WEDDING)
    video = selection.selection()
    assert video.title == WEDDING and (video.year_from, video.year_to) == (1985, 1986)
    assert [i.pk for i in video.items] == [r.pk for r in rows]
    before = selection.fingerprint()
    make_photo(boda, WEDDING, year=1987)
    assert source.select(boda, WEDDING).fingerprint() != before


@override_settings(VIDEO_EVENT_MIN_PHOTOS=8, VIDEO_MANUAL_MIN_PHOTOS=2)
def test_manual_videos_need_two_photos(boda):
    _wedding(boda, 2)
    assert source.select(boda, WEDDING, manual=True).enough
    assert not source.select(boda, WEDDING).enough


@override_settings(VIDEO_MAX_FRAMES=60)
def test_manual_videos_fit_every_photo_by_going_faster(boda):
    from videos.services.styles import ken_burns

    _wedding(boda, 80)
    automatic = source.select(boda, WEDDING)
    manual = source.select(boda, WEDDING, manual=True)
    assert len(automatic.chosen) == 60 and automatic.pace() == ken_burns.HOLD_SECONDS
    assert len(manual.chosen) == 80 and manual.problem() is None
    assert ken_burns.FAST_HOLD_SECONDS <= manual.pace() < ken_burns.HOLD_SECONDS
    assert ken_burns.duration(80, 0, manual.pace()) <= 300
