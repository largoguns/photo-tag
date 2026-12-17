"""Inside each year, the gallery keeps the photos of one event (or one place) together:
year → event type → description → place (gallery-order-by-event-and-place.md)."""

import datetime

import pytest
from django.http import QueryDict
from django.utils import timezone

from catalog.models import EventType, Location, Photo, PhotoEvent
from catalog.services import gallery
from tests.catalog.test_colorize_jobs import another_photo

pytestmark = pytest.mark.django_db
YEAR = Photo.DatePrecision.YEAR
EXACT = Photo.DatePrecision.EXACT
DECADE = Photo.DatePrecision.DECADE


def dated(photo, day, precision=YEAR, **extra):
    Photo.objects.filter(pk=photo.pk).update(date_value=day, date_precision=precision, **extra)
    return photo


def event(photo, event_type, description, minutes=0):
    return PhotoEvent.objects.create(
        photo=photo,
        event_type=event_type,
        description=description,
        accepted_at=timezone.now() + datetime.timedelta(minutes=minutes),
    )


def order(user, params=""):
    return list(gallery.gallery_queryset(QueryDict(params), user).values_list("pk", flat=True))


@pytest.fixture
def birthday(db):
    return EventType.objects.update_or_create(name="Cumpleaños", defaults={"order": 1})[0]


@pytest.fixture
def trip(db):
    return EventType.objects.update_or_create(name="Viaje", defaults={"order": 2})[0]


@pytest.fixture
def catch_all(db):
    return EventType.objects.update_or_create(
        name="Misceláneo", defaults={"is_catch_all": True, "order": 99}
    )[0]


@pytest.fixture
def benidorm(db):
    return Location.objects.create(name="Benidorm", name_key="benidorm")


@pytest.fixture
def year_1992(photo, birthday, benidorm):
    """In 1992, uploaded in this order: a birthday photo, a pool photo in Benidorm, a lone
    photo, another Benidorm one and, far apart, the second birthday photo."""
    first, pool, lone, beach = photo, *(another_photo(photo, i) for i in (1, 2, 3))
    second = another_photo(photo, 4)
    day = datetime.date(1992, 1, 1)
    for item in (first, pool, lone, beach, second):
        dated(item, day)
    for item in (pool, beach):
        Photo.objects.filter(pk=item.pk).update(location=benidorm)
    event(first, birthday, "María 1992")
    event(second, birthday, "maría  1992")  # the same event: the key ignores case and spaces
    return first, pool, lone, beach, second


def test_the_event_and_the_place_sit_together(year_1992, alice):
    first, pool, lone, beach, second = year_1992

    assert order(alice) == [first.pk, second.pk, pool.pk, beach.pk, lone.pk]


def test_a_described_catch_all_event_groups_and_a_bare_one_goes_next(photo, catch_all, alice):
    """The «Tarde de fotos» case: three photos of «Misceláneo — Tarde de fotos» uploaded
    with a bare «Misceláneo» among them."""
    first, bare, third, fourth = photo, *(another_photo(photo, i) for i in (1, 2, 3))
    for item in (first, bare, third, fourth):
        dated(item, datetime.date(1992, 1, 1))
    for item in (first, third, fourth):
        event(item, catch_all, "Tarde de fotos")
    event(bare, catch_all, "")

    assert order(alice) == [first.pk, third.pk, fourth.pk, bare.pk]


def test_year_then_type_then_description_then_place(photo, birthday, catch_all, benidorm, alice):
    """Uploaded mixed: the groups of one type sit together, in the types' order, the
    described ones first; then the photos without an event, by place."""
    photos = [photo, *(another_photo(photo, i) for i in range(1, 9))]
    for item in photos:
        dated(item, datetime.date(1992, 1, 1))
    lone, tarde, ana, beach, bare_misc, ana_2, bare_birthday, tarde_2, pool = photos
    event(tarde, catch_all, "Tarde de fotos")
    event(tarde_2, catch_all, "Tarde de fotos")
    event(bare_misc, catch_all, "")
    event(ana, birthday, "Ana")
    event(ana_2, birthday, "Ana")
    event(bare_birthday, birthday, "")  # a birthday whose persons are not linked yet
    Photo.objects.filter(pk__in=[beach.pk, pool.pk]).update(location=benidorm)

    assert order(alice) == [
        *(ana.pk, ana_2.pk, bare_birthday.pk),  # Cumpleaños: «Ana», then without description
        *(tarde.pk, tarde_2.pk, bare_misc.pk),  # Misceláneo (last type): described first
        *(lone.pk, beach.pk, pool.pk),  # no event: the album order, Benidorm together
    ]


def test_two_events_of_one_type_follow_the_album(photo, birthday, alice):
    a, b, c, d = photo, *(another_photo(photo, i) for i in (1, 2, 3))
    for item in (a, b, c, d):
        dated(item, datetime.date(1992, 1, 1))
    event(a, birthday, "Luis")
    event(b, birthday, "Ana")
    event(c, birthday, "Luis")
    event(d, birthday, "Ana")

    assert order(alice) == [a.pk, c.pk, b.pk, d.pk]  # «Luis» starts first in the album


def test_a_photo_with_two_events_goes_with_its_proper_one_first_accepted(
    photo, birthday, trip, catch_all, alice
):
    a, b, c = photo, another_photo(photo, 1), another_photo(photo, 2)
    for item in (a, b, c):
        dated(item, datetime.date(1992, 1, 1))
    event(a, trip, "Roma")
    event(b, birthday, "Ana")
    event(c, catch_all, "Tarde de fotos", minutes=-5)  # a catch-all loses to a proper one
    event(c, trip, "Roma", minutes=5)
    event(c, birthday, "Ana", minutes=1)  # accepted first: c goes with b

    assert order(alice) == [b.pk, c.pk, a.pk]  # Cumpleaños before Viaje (types' order)
    PhotoEvent.objects.filter(photo=c, event_type=birthday).update(
        accepted_at=timezone.now() + datetime.timedelta(minutes=10)
    )
    assert order(alice) == [b.pk, a.pk, c.pk]


def test_inside_a_group_newest_date_first_then_the_scan(photo, birthday, alice):
    a, b, c, d = photo, *(another_photo(photo, i) for i in (1, 2, 3))
    dated(a, datetime.date(1992, 3, 1), EXACT)
    dated(b, datetime.date(1992, 6, 1), EXACT)
    dated(c, datetime.date(1992, 3, 1), EXACT)
    dated(d, datetime.date(1992, 1, 1))
    for item in (a, b, c, d):
        event(item, birthday, "Ana")

    assert order(alice) == [b.pk, a.pk, c.pk, d.pk]


def test_a_group_with_a_later_date_comes_first_among_its_rank(photo, benidorm, alice):
    a, b, c = photo, another_photo(photo, 1), another_photo(photo, 2)
    dated(a, datetime.date(1992, 1, 1))
    dated(b, datetime.date(1992, 1, 1))
    dated(c, datetime.date(1992, 8, 15), EXACT)
    Photo.objects.filter(pk__in=[b.pk, c.pk]).update(location=benidorm)

    # Benidorm's group reaches August: before the lone photo; inside it, August first.
    assert order(alice) == [c.pk, b.pk, a.pk]


def test_the_sections_do_not_change(photo, birthday, alice):
    y93, y92, decade, undated, y92b = (photo, *(another_photo(photo, i) for i in (1, 2, 3, 4)))
    dated(y93, datetime.date(1993, 1, 1))
    dated(y92, datetime.date(1992, 1, 1))
    dated(y92b, datetime.date(1992, 1, 1))
    dated(decade, datetime.date(1990, 1, 1), DECADE)
    dated(undated, None, "")
    # The same event across sections does not pull photos out of their year.
    for item in (y93, y92b, decade, undated):
        event(item, birthday, "Ana")

    # (In 1992 the photo with the event goes before the one without.)
    assert order(alice) == [y93.pk, y92b.pk, y92.pk, decade.pk, undated.pk]
    keys = [block.key for block in gallery.blocks(gallery.gallery_queryset(QueryDict(""), alice))]
    assert keys == ["y1993", "y1992", "d1990", "none"]


# --- Going back to the gallery, and previous / next --------------------------------------


def test_focus_block_opens_at_the_photo_or_its_nearest_neighbour(year_1992, benidorm, alice):
    first, pool, lone, beach, second = year_1992
    params = QueryDict(f"location={benidorm.pk}")
    photos = gallery.gallery_queryset(params, alice)
    all_blocks = gallery.blocks(photos, size=1)  # one photo a block: [pool, beach]

    assert [block.ids for block in all_blocks] == [[pool.pk], [beach.pk]]
    assert gallery.focus_block(all_blocks, beach.pk) == 1  # in the gallery: its block
    # Filtered out: the block of the previous one in the whole order that is shown
    # (second → pool), else of the next one (first → pool).
    assert gallery.focus_block(all_blocks, second.pk) == 0
    assert gallery.focus_block(all_blocks, first.pk) == 0
    assert gallery.focus_block(all_blocks, lone.pk) == 1
    assert gallery.focus_block(all_blocks, 999_999) is None


def test_previous_and_next_follow_the_new_order(year_1992, alice):
    first, pool, lone, beach, second = year_1992

    assert gallery.neighbours(first, "", alice) == (None, second.pk)
    assert gallery.neighbours(second, "", alice) == (first.pk, pool.pk)
    assert gallery.neighbours(beach, "", alice) == (pool.pk, lone.pk)
