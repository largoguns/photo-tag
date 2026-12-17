"""What each gallery tile says is left to catalogue, and the «Le falta» filter."""

import datetime
import re

import pytest
from django.http import QueryDict
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import translation

from catalog.models import Face, Location, Person, Photo, Proposal
from catalog.services import gallery, voting
from tests.catalog.test_colorize_jobs import another_photo
from tests.helpers import add_event

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture
def place(db):
    return Location.objects.create(name="Madrid", name_key="madrid")


def complete(photo, boda, place):
    """Every face named, an event, a date and a place."""
    person = Person.objects.create(display_name="Ana")
    photo.faces.update(person=person)
    add_event(photo, boda)
    Photo.objects.filter(pk=photo.pk).update(
        date_value=datetime.date(1990, 1, 1),
        date_precision=Photo.DatePrecision.YEAR,
        location=place,
        status=Photo.Status.CATALOGED,
    )


def tile(user, photo):
    """The tile of `photo` as the gallery renders it."""
    block = gallery.Block(index=0, key="x", label="x", header=True, ids=[photo.pk])
    shown = gallery.block_photos(block, user)[0]
    return shown, render_to_string("catalog/_justified_item.html", {"photo": shown})


def marks(html):
    found = re.findall(r'class="jitem-miss miss-(\w+)"', html)
    return found


def ids(params, user):
    return set(gallery.gallery_queryset(QueryDict(params), user).values_list("pk", flat=True))


# --- The marks on the tile --------------------------------------------------------------


def test_a_photo_with_everything_missing(photo, alice):
    shown, html = tile(alice, photo)

    assert marks(html) == ["faces", "event", "date", "place"]
    assert re.search(r'miss-faces">.*?<span>2</span>', html)  # how many faces
    text = "2 caras sin identificar, falta el evento, falta la fecha, falta el lugar"
    assert shown.missing_text == text
    assert f'role="img" aria-label="{text}"' in html
    # It says what is missing: no more «Por catalogar» beside it.
    assert 'class="jitem-status pending"' not in html
    assert "<span>4</span></span>" in html  # the total, for narrow tiles


def test_only_faces_or_only_date_and_place(photo, alice, boda, place):
    add_event(photo, boda)
    Photo.objects.filter(pk=photo.pk).update(date_value=datetime.date(1990, 1, 1), location=place)
    assert marks(tile(alice, photo)[1]) == ["faces"]

    photo.faces.update(person=Person.objects.create(display_name="Ana"))
    Photo.objects.filter(pk=photo.pk).update(date_value=None, location=None)
    assert marks(tile(alice, photo)[1]) == ["date", "place"]


def test_a_complete_photo_shows_nothing(photo, alice, boda, place):
    complete(photo, boda, place)
    html = tile(alice, photo)[1]

    assert "jitem-missing" not in html and "jitem-status" not in html


def test_ignored_and_proposed_faces_do_not_count(photo, alice, bob):
    first, second = photo.faces.order_by("pk")
    Face.objects.filter(pk=first.pk).update(ignored=True)
    voting.create_proposal(bob, photo, Proposal.Kind.FACE_IDENTITY, face=second, person_name="Rosa")

    assert "faces" not in marks(tile(alice, photo)[1])
    assert photo.pk not in ids("missing=faces", alice)


def test_a_pending_photo_with_nothing_missing_keeps_por_catalogar(photo, alice, boda, place):
    complete(photo, boda, place)
    Photo.objects.filter(pk=photo.pk).update(status=Photo.Status.PENDING)
    html = tile(alice, photo)[1]

    assert 'class="jitem-status pending"' in html and "jitem-missing" not in html


def test_the_has_marks_move_up_a_row_when_there_are_marks():
    from django.conf import settings

    css = (settings.BASE_DIR / "static" / "css" / "app.css").read_text()
    assert ".jitem-missing ~ .jitem-color:not(.jitem-now) { bottom: 36px; }" in css
    assert "@container (max-width: 110px)" in css


def test_the_gallery_does_not_ask_once_per_tile(
    client, photo, alice, django_assert_max_num_queries
):
    for index in range(1, 9):
        another_photo(photo, index)
    client.force_login(alice)
    url = reverse("gallery") + "?block=0"
    client.get(url, HTTP_HX_REQUEST="true")  # warm the session and caches

    with django_assert_max_num_queries(25) as counted:
        client.get(url, HTTP_HX_REQUEST="true")
    few = len(counted.captured_queries)
    for index in range(9, 25):
        another_photo(photo, index)
    with django_assert_max_num_queries(few):
        content = client.get(url, HTTP_HX_REQUEST="true").content.decode()
    assert content.count('class="jitem-missing"') == 25


# --- The «Le falta» filter ------------------------------------------------------------------


@pytest.fixture
def four(photo, alice, boda, place):
    """No faces to name / no event / no date / no place: each missing one thing."""
    a, b, c, d = photo, *(another_photo(photo, i) for i in (1, 2, 3))
    for item in (a, b, c, d):
        add_event(item, boda)
        Photo.objects.filter(pk=item.pk).update(
            date_value=datetime.date(1990, 1, 1), location=place
        )
    # Only `a` has faces (the fixture's two, without a name).
    Photo.objects.filter(pk=b.pk).first().events.all().delete()
    Photo.objects.filter(pk=c.pk).update(date_value=None)
    Photo.objects.filter(pk=d.pk).update(location=None)
    return a, b, c, d


def test_each_option_filters_its_photos(four, alice):
    a, b, c, d = four

    assert ids("missing=faces", alice) == {a.pk}
    assert ids("missing=event", alice) == {b.pk}
    assert ids("missing=date", alice) == {c.pk}
    assert ids("missing=place", alice) == {d.pk}
    assert ids("missing=date&missing=place", alice) == {c.pk, d.pk}  # any of them
    assert ids("missing=date&status=cataloged", alice) == set()  # and the other blocks
    assert ids("missing=nonsense", alice) == {a.pk, b.pk, c.pk, d.pk}  # dropped


def test_the_panel_counts_and_the_phone_sheet(client, four, alice):
    counts = gallery.facet_counts(QueryDict("missing=date"), alice)[gallery.MISSING]
    assert counts == {"faces": 1, "event": 1, "date": 1, "place": 1}

    client.force_login(alice)
    content = client.get(reverse("gallery"), {"missing": "place"}).content.decode()
    panel = content.split('id="filter-missing-title"', 1)[1].split("</section>", 1)[0]
    assert panel.count('name="missing"') == 4
    assert re.search(r'name="missing" value="place" checked', panel)
    # The phone: its chip says what is chosen, its sheet offers the four.
    assert 'data-open-sheet="sheet-missing"' in content and "Sin ubicación" in content
    sheet = content.split('id="sheet-missing"', 1)[1].split("</dialog>", 1)[0]
    assert sheet.count('class="option"') == 5  # «Todos» and the four
    assert "missing=date" in sheet


def test_a_ticked_option_can_be_unticked(client, four, alice):
    """The panel keeps as hidden fields only what it does not show: «Le falta» is its own,
    so unticking a tile drops it (it was kept, and repeated, as a hidden field)."""
    client.force_login(alice)
    content = client.get(
        reverse("gallery"), {"missing": "faces", "decade": "1990"}
    ).content.decode()
    form = content.split('class="gallery-filter-form"', 1)[1].split("</form>", 1)[0]

    assert '<input type="hidden" name="missing"' not in form
    assert '<input type="hidden" name="decade" value="1990">' in form  # not in the panel's tiles
