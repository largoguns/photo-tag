import pytest
from django.test import override_settings
from django.utils import translation

from catalog.models import EventType, Person, Scan
from tests.videos.conftest import make_photo
from videos.services.sources import theme as source

pytestmark = pytest.mark.django_db


@pytest.fixture
def navidad(db):
    return EventType.objects.get(name="Navidad")


def _christmas(navidad, year, count=1, **fields):
    return [make_photo(navidad, "", year=year, **fields) for _ in range(count)]


def test_chapters_by_year_and_decade_in_order(navidad):
    _christmas(navidad, 1985)
    _christmas(navidad, 1970, precision="decade")
    _christmas(navidad, 1972)
    _christmas(navidad, 1990)
    make_photo(navidad, "Cena en casa de la abuela", year=1972)  # any description counts
    make_photo(navidad)  # no date
    make_photo(navidad, year=1990, discarded=True)
    make_photo(EventType.objects.get(name="Boda"), "Boda", year=1980)  # another type

    selection = source.select(navidad)
    assert [c.key for c in selection.chapters] == ["1970s", "1972", "1985", "1990"]
    assert [len(c.photos) for c in selection.chapters] == [1, 2, 1, 1]
    assert selection.discarded == {source.NO_DATE: 1}
    assert selection.enough and selection.title == "Navidad"


def test_chapter_titles():
    with translation.override("es"):
        assert source.chapter_title("1985", "Navidad") == "Navidad 1985"
        assert source.chapter_title("1970s", "Navidad") == "Navidad · años 70"


@override_settings(VIDEO_THEME_MIN_YEARS=3)
def test_minimum_years(navidad):
    _christmas(navidad, 1980, 4)
    _christmas(navidad, 1981, 4)
    selection = source.select(navidad)
    assert not selection.enough and selection.min_chapters == 3


@override_settings(VIDEO_THEME_MAX_PER_CHAPTER=2)
def test_best_photos_per_chapter_varied_and_no_repeats(navidad):
    scan = Scan.objects.create(sha256="d" * 64, file_name="album.jpg")
    best = make_photo(navidad, year=1980, scan=scan, index=0, sharpness=100, phash="1" * 16)
    same_scan = make_photo(navidad, year=1980, scan=scan, index=1, sharpness=90, phash="2" * 16)
    other_scan = make_photo(navidad, year=1980, sharpness=20, phash="3" * 16)
    copy = make_photo(navidad, year=1981, sharpness=5, phash="1" * 15 + "0")  # of `best`
    _christmas(navidad, 1982)
    _christmas(navidad, 1983)

    selection = source.select(navidad)
    first = selection.chapters[0]
    assert first.chosen == {best.pk, other_scan.pk}  # not two in a row from the album
    assert same_scan in first.photos
    assert all(copy not in c.photos for c in selection.chapters)
    assert selection.discarded[source.DUPLICATES] == 1


@override_settings(VIDEO_THEME_MAX_CHAPTERS=3)
def test_too_many_chapters_are_spread(navidad):
    for year in range(1970, 1980):
        _christmas(navidad, year)
    selection = source.select(navidad)
    assert [c.key for c in selection.chapters] == ["1970", "1974", "1979"]
    assert selection.discarded[source.TOO_MANY_CHAPTERS] == 7


@override_settings(VIDEO_THEME_MAX_CHAPTERS=30, VIDEO_THEME_MAX_PER_CHAPTER=5)
def test_photos_per_chapter_fit_the_maximum_duration(navidad):
    for year in range(1950, 1980):
        _christmas(navidad, year, 3)
    selection = source.select(navidad)
    assert len(selection.chapters) == 30
    assert all(len(c.chosen) == 1 for c in selection.chapters)  # 30 × 5 would not fit
    from videos.services.styles import ken_burns

    assert ken_burns.duration(selection.chosen_count, 30) <= 300


def test_person_theme_only_with_the_person_and_focus_on_their_face(navidad):
    rosa, other = (
        Person.objects.create(display_name="Rosa"),
        Person.objects.create(display_name="X"),
    )
    with_rosa = [
        make_photo(navidad, year=y, faces=[(10, 10, 40, 40, other), (300, 200, 90, 90, rosa)])
        for y in (1970, 1980, 1990)
    ]
    make_photo(navidad, year=1975, faces=[(10, 10, 40, 40, other)])
    selection = source.select(navidad, rosa)
    assert [c.key for c in selection.chapters] == ["1970", "1980", "1990"]
    assert selection.title == "Rosa · Navidad"
    items = selection.items()
    assert [i.pk for i in items] == [p.pk for p in with_rosa]
    assert [i.focus for i in items] == [p.faces.get(person=rosa).pk for p in with_rosa]


def test_picks_can_empty_a_chapter(navidad):
    rows = [_christmas(navidad, year)[0] for year in (1980, 1981, 1982)]
    selection = source.select(navidad)
    picks = {rows[0].pk, rows[2].pk}
    assert [i.chapter for i in selection.items(picks)] == ["1980", "1982"]
    assert selection.chapter_count(picks) == 2
    before = selection.fingerprint()
    _christmas(navidad, 1983)
    assert source.select(navidad).fingerprint() != before
