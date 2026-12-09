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
    scan = Scan.objects.create(reviewed=True, sha256="d" * 64, file_name="album.jpg")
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


# ---------------------------------------------------------------------------
# Videos made by hand: undated photos, two photos, every photo of a person, pace
# ---------------------------------------------------------------------------


def test_manual_videos_add_undated_photos_in_a_last_chapter(navidad):
    _christmas(navidad, 1985)
    undated = make_photo(navidad)
    automatic = source.select(navidad)
    manual = source.select(navidad, manual=True)
    assert [c.key for c in automatic.chapters] == ["1985"]
    assert automatic.discarded == {source.NO_DATE: 1}
    assert [c.key for c in manual.chapters] == ["1985", source.UNDATED]
    assert manual.chapters[-1].photos == [undated] and not manual.discarded
    assert [item.year for item in manual.items()] == [1985, None]
    assert manual.fingerprint() != automatic.fingerprint()


def test_undated_chapter_titles():
    with translation.override("es"):
        assert source.chapter_title(source.UNDATED, "Navidad") == "Navidad · Sin fecha"
        assert source.chapter_title(source.UNDATED) == "Sin fecha"
        assert source.chapter_title("1985") == "1985"
        assert source.chapter_title("1970s") == "años 70"


@override_settings(VIDEO_THEME_MIN_YEARS=3, VIDEO_MANUAL_MIN_PHOTOS=2)
def test_manual_minimum_is_two_photos_automatic_keeps_the_years(navidad):
    _christmas(navidad, 1980)
    assert not source.select(navidad, manual=True).enough
    make_photo(navidad)  # undated
    manual = source.select(navidad, manual=True)
    assert manual.enough and manual.problem() is None
    with translation.override("es"):
        problem = manual.problem({manual.chapters[0].photos[0].pk})
    assert problem.startswith("Hacen falta al menos 2")
    automatic = source.select(navidad)
    assert not automatic.enough and automatic.min_chapters == 3


def test_all_photos_of_a_person_with_and_without_event(navidad):
    rosa = Person.objects.create(display_name="Rosa")
    other = Person.objects.create(display_name="X")
    boda = EventType.objects.get(name="Boda")
    christmas = make_photo(navidad, year=1980, faces=[(300, 200, 90, 90, rosa)])
    wedding = make_photo(boda, "Boda", year=1975, faces=[(10, 10, 40, 40, rosa)])
    no_event = make_photo(year=1990, faces=[(5, 5, 50, 50, rosa), (100, 5, 30, 30, other)])
    undated = make_photo(faces=[(5, 5, 50, 50, rosa)])
    make_photo(navidad, year=1981, faces=[(10, 10, 40, 40, other)])  # without Rosa

    selection = source.select(None, rosa, manual=True)
    assert selection.title == "Rosa" and selection.event_type is None
    assert [c.key for c in selection.chapters] == ["1975", "1980", "1990", source.UNDATED]
    items = selection.items()
    assert [i.pk for i in items] == [wedding.pk, christmas.pk, no_event.pk, undated.pk]
    assert items[2].focus == no_event.faces.get(person=rosa).pk
    with translation.override("es"):
        assert [title for title, _ in selection.titled_chapters()][-1] == "Sin fecha"


def test_manual_pace_speeds_up_to_two_seconds_then_picks_the_best(navidad):
    from videos.services.styles import ken_burns

    for year in range(1950, 1960):
        _christmas(navidad, year, 9)  # 90 photos: they fit at 2 s, not at 3 s
    selection = source.select(navidad, manual=True)
    assert selection.chosen_count == 90
    assert ken_burns.FAST_HOLD_SECONDS <= selection.pace() < ken_burns.HOLD_SECONDS
    assert ken_burns.duration(90, 10, selection.pace()) <= 300

    for year in range(1960, 1970):
        _christmas(navidad, year, 9)  # 180 photos: the best, spread over the chapters
    selection = source.select(navidad, manual=True)
    assert selection.chosen_count == selection.max_photos < 180
    assert {len(c.chosen) for c in selection.chapters} <= {3, 4, 5}
    assert selection.pace() == ken_burns.FAST_HOLD_SECONDS
    assert ken_burns.duration(selection.chosen_count, 20, selection.pace()) <= 300
    every = {p.pk for c in selection.chapters for p in c.photos}
    assert selection.pace(every) is None
    with translation.override("es"):
        assert "Como máximo caben" in selection.problem(every)


def test_share_is_even_within_each_chapter():
    assert source._share([10, 1, 10], 9) == [4, 1, 4]
    assert source._share([2, 2, 2], 4) == [2, 1, 1]
    assert source._share([5], 0) == [0]
