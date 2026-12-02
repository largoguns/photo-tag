import pytest
from django.test import override_settings
from django.utils import translation

from catalog.models import Face, Person
from tests.videos.conftest import make_face
from videos.services.sources import person as source

pytestmark = pytest.mark.django_db


@pytest.fixture
def carmen(db):
    return Person.objects.create(display_name="Carmen", honorific="Abuela")


def test_only_accepted_active_faces_in_visible_dated_photos(carmen):
    other = Person.objects.create(display_name="Otra")
    kept = make_face(carmen, 1960)
    make_face(other, 1961)  # another person
    make_face(None, 1962)  # nobody accepted yet
    removed = make_face(carmen, 1963)
    Face.objects.filter(pk=removed.pk).update(status=Face.Status.REMOVED)
    make_face(carmen, 1964, discarded=True)
    make_face(carmen)  # no date

    selection = source.select(carmen)
    assert [c.best.face for c in selection.years] == [kept]
    assert selection.discarded == {source.NO_DATE: 1}


def test_decade_dates_only_when_asked(carmen):
    make_face(carmen, 1980, precision="decade")
    make_face(carmen, 1990, precision="exact")
    assert [c.year for c in source.select(carmen).years] == [1990]
    assert source.select(carmen).discarded == {source.DECADE: 1}

    with translation.override("es"):
        with_decades = source.select(carmen, {"include_decade_dates": True})
    assert [c.year for c in with_decades.years] == [1985, 1990]
    assert with_decades.years[0].best.label == "años 80"
    assert with_decades.years[1].best.label == "1990"
    # The job keeps the decade, not a translated label.
    first, second = with_decades.items()
    assert (first.year, first.decade, first.label) == (1985, 1980, "")
    assert (second.year, second.decade) == (1990, None)


def test_small_profile_and_unanalysed_faces_are_discarded(carmen):
    make_face(carmen, 1970, h=40)
    make_face(carmen, 1971, turn=0.7)
    pending = make_face(carmen, 1972)
    Face.objects.filter(pk=pending.pk).update(landmarks=None)
    missing = make_face(carmen, 1973)
    Face.objects.filter(pk=missing.pk).update(landmarks=[])
    make_face(carmen, 1974)

    selection = source.select(carmen)
    assert [c.year for c in selection.years] == [1974]
    assert selection.discarded == {
        source.SMALL: 1,
        source.PROFILE: 1,
        source.PENDING: 1,
        source.NO_LANDMARKS: 1,
    }
    assert not selection.enough
    assert len(selection.discarded_reasons()) == 4


def test_one_face_per_year_the_best_one_with_alternatives(carmen):
    small = make_face(carmen, 1980, h=90, sharpness=10)
    big = make_face(carmen, 1980, h=200, sharpness=80)
    turned = make_face(carmen, 1980, h=200, sharpness=80, turn=0.15)
    make_face(carmen, 1981)
    make_face(carmen, 1982)

    selection = source.select(carmen)
    assert selection.enough
    first = selection.years[0]
    assert [c.face for c in first.candidates] == [big, turned, small]
    assert [i.pk for i in selection.items()][0] == big.pk

    # «Cambiar» and «Sin cara este año».
    assert selection.items({1980: small.pk})[0].pk == small.pk
    assert [i.year for i in selection.items({1980: None})] == [1981, 1982]
    assert selection.items({1980: 999999})[0].pk == big.pk  # unknown pick: keep the best


def test_year_range(carmen):
    for year in (1950, 1960, 1970, 1980):
        make_face(carmen, year)
    selection = source.select(carmen, {"year_from": 1955, "year_to": 1975})
    assert [c.year for c in selection.years] == [1960, 1970]
    assert selection.discarded == {source.OUT_OF_RANGE: 2}
    assert (selection.first_year, selection.last_year) == (1950, 1980)


@override_settings(VIDEO_MAX_FRAMES=4)
def test_maximum_spread_over_the_whole_range(carmen):
    for year in range(1950, 1961):
        make_face(carmen, year)
    selection = source.select(carmen)
    assert [c.year for c in selection.years] == [1950, 1953, 1957, 1960]
    assert selection.total_years == 11


def test_selection_and_fingerprint(carmen):
    faces = [make_face(carmen, year) for year in (1990, 1995, 2000)]
    result = source.select(carmen)
    video = result.selection()
    assert video.title == "Abuela Carmen"
    assert (video.year_from, video.year_to) == (1990, 2000)
    assert [item.pk for item in video.items] == [f.pk for f in faces]

    before = result.fingerprint()
    assert source.select(carmen).fingerprint() == before
    make_face(carmen, 2005)
    assert source.select(carmen).fingerprint() != before


def test_spread_keeps_short_lists():
    assert source.spread([1, 2, 3], 5) == [1, 2, 3]


@override_settings(VIDEO_MANUAL_MIN_YEARS=2)
def test_two_years_are_enough_by_hand(carmen):
    make_face(carmen, 1980)
    make_face(carmen, 1990)
    assert source.select(carmen, manual=True).enough
    assert source.select(carmen, manual=True).min_years == 2
    assert not source.select(carmen).enough  # automatic videos keep three years
