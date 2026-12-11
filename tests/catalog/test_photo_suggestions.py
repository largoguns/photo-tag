import datetime
from io import StringIO

import numpy as np
import pytest
from django.core.management import call_command
from django.urls import reverse

from catalog.models import EventType, Face, Location, Person, Photo, Proposal, Scan
from catalog.services import photo_suggestions as ps
from catalog.services import voting
from scanner.services import scene
from tests.helpers import add_event

pytestmark = pytest.mark.django_db


def vec(*components):
    """A normalized scene fingerprint from its first components (stored as float16)."""
    vector = np.zeros(scene.SCENE_DIM, dtype=np.float32)
    vector[: len(components)] = components
    return scene.to_bytes(vector / np.linalg.norm(vector))


def new_scan():
    return Scan.objects.create(
        reviewed=True, sha256=f"{Scan.objects.count() + 1:064d}", file_name="s.png"
    )


def make_photo(scan=None, embedding=None, features=None, **accepted):
    scan = scan or new_scan()
    photo = Photo.objects.create(
        scan=scan,
        file_name=f"p{Photo.objects.count()}.jpg",
        index=scan.photos.count(),
        width=800,
        height=600,
        scene_embedding=embedding,
        print_features=features,
    )
    if "year" in accepted:
        precision = accepted.pop("precision", Photo.DatePrecision.YEAR)
        accepted["date_precision"] = precision
        accepted["date_value"] = datetime.date(accepted.pop("year"), 1, 1)
    event_type = accepted.pop("event_type", None)
    description = accepted.pop("event_description", "")
    if accepted:
        Photo.objects.filter(pk=photo.pk).update(**accepted)
        photo.refresh_from_db()
    if event_type is not None:
        add_event(photo, event_type, description)
    return photo


def with_people(photo, *people):
    for person in people:
        Face.objects.create(photo=photo, x=10, y=10, w=50, h=50, person=person)
    return photo


@pytest.fixture
def navidad(db):
    return EventType.objects.get(name="Navidad")


@pytest.fixture
def casa(db):
    return Location.objects.create(name="Casa de los abuelos", name_key="casa de los abuelos")


def suggest(photo):
    return ps.suggestions_for_photo(photo, ps.SceneIndex())


# --- Signals -----------------------------------------------------------------------------


def test_same_scan_suggests_the_event_of_its_sister_photo(boda):
    scan = new_scan()
    make_photo(scan, event_type=boda, event_description="Boda de Luis y Ana")
    target = make_photo(scan)

    (suggestion,) = suggest(target)["event"]

    assert (suggestion.event_type, suggestion.description) == (boda, "Boda de Luis y Ana")
    assert suggestion.reason == "scan" and suggestion.reason_label == "Mismo escaneo"
    assert suggestion.text == "Boda · Boda de Luis y Ana"


def test_a_similar_scene_suggests_the_location_and_an_unrelated_one_does_not(casa):
    reference = make_photo(embedding=vec(1, 0.1), location=casa)
    similar = make_photo(embedding=vec(1, 0.2))
    unrelated = make_photo(embedding=vec(0, 1))

    (suggestion,) = suggest(similar)["location"]
    assert suggestion.location == casa and suggestion.strong
    assert suggestion.reason == "visual" and suggestion.reference_id == reference.pk
    assert suggest(unrelated)["location"] == []


def test_the_same_people_suggest_the_event(navidad):
    ana = Person.objects.create(display_name="Ana")
    luis = Person.objects.create(display_name="Luis")
    with_people(make_photo(event_type=navidad), ana, luis)
    target = with_people(make_photo(), ana, luis)

    (suggestion,) = suggest(target)["event"]
    assert suggestion.event_type == navidad and suggestion.reason == "people"


def test_similar_prints_help_with_the_year_only_with_another_signal():
    features = {
        "colorfulness": 2,
        "a": 1,
        "b": 12,
        "lightness": 120,
        "contrast": 40,
        "aspect": 1.4,
        "border": 0.9,
        "size_cm": 9,
    }
    scan = new_scan()
    make_photo(scan, features=features, year=1962)
    make_photo(features=features, year=1962)  # same kind of print, another scan
    alone = make_photo(features=features)
    sister = make_photo(scan, features=features)

    assert suggest(alone)["date"] == []  # a print alone is not enough
    first = suggest(sister)["date"][0]
    assert (first.precision, first.year) == ("year", 1962)


def test_signals_combine_into_a_stronger_score(boda):
    scan = new_scan()
    ana = Person.objects.create(display_name="Ana")
    with_people(make_photo(scan, event_type=boda), ana)
    only_scan = make_photo(scan)
    scan_and_people = with_people(make_photo(scan), ana)

    assert suggest(scan_and_people)["event"][0].score > suggest(only_scan)["event"][0].score


def test_the_best_scored_value_comes_first(boda, navidad):
    scan = new_scan()
    make_photo(scan, embedding=vec(0, 1), event_type=boda)  # same scan only
    make_photo(embedding=vec(1, 0.05), event_type=navidad)  # the same scene
    target = make_photo(scan, embedding=vec(1, 0.04))

    events = [s.event_type for s in suggest(target)["event"]]
    assert events == [navidad, boda]


def test_a_photo_never_suggests_its_own_value(boda, navidad):
    scan = new_scan()
    make_photo(scan, event_type=boda)
    target = make_photo(scan, event_type=navidad)

    found = ps.suggestions_for_photo(target, ps.SceneIndex(), hide_accepted=True)
    assert [s.event_type for s in found["event"]] == [boda]


# --- Date estimate -------------------------------------------------------------------------


def neighbour(score, year, precision="year"):
    return (score, "visual", 1, (precision, year))


def test_close_years_suggest_the_year_and_then_its_decade():
    close = [neighbour(0.9, 1985), neighbour(0.8, 1984), neighbour(0.7, 1986)]
    estimates = ps.estimate_dates(close)

    assert [(e[0], e[1]) for e in estimates] == [("year", 1985), ("decade", 1980)]


def test_scattered_years_suggest_only_the_decade():
    scattered = [neighbour(0.9, 1981), neighbour(0.8, 1988), neighbour(0.8, 1975)]
    estimates = ps.estimate_dates(scattered)

    assert [(e[0], e[1]) for e in estimates] == [("decade", 1980)]


def test_neighbours_dated_by_decade_suggest_a_decade():
    estimates = ps.estimate_dates([neighbour(0.9, 1970, "decade"), neighbour(0.8, 1970, "decade")])

    assert [(e[0], e[1]) for e in estimates] == [("decade", 1970)]


def test_no_dated_neighbours_no_estimate():
    assert ps.estimate_dates([]) == []


# --- Exclusions ------------------------------------------------------------------------------


def test_fields_already_accepted_get_no_suggestions(boda, casa):
    scan = new_scan()
    make_photo(scan, event_type=boda, location=casa, year=1980)
    target = make_photo(scan, event_type=boda, location=casa, year=1981)

    assert suggest(target) == {"event": [], "date": [], "location": []}


def test_values_already_proposed_are_not_suggested_again(boda, casa, alice):
    scan = new_scan()
    make_photo(scan, event_type=boda, location=casa, year=1980)
    target = make_photo(scan)
    voting.create_proposal(alice, target, Proposal.Kind.EVENT, event_type=boda)
    voting.create_proposal(alice, target, Proposal.Kind.LOCATION, location=casa)
    voting.create_proposal(
        alice, target, Proposal.Kind.DATE, value={"precision": "year", "year": 1980}
    )

    found = suggest(target)
    assert found["event"] == [] and found["location"] == []
    assert [(s.precision, s.year) for s in found["date"]] == [("decade", 1980)]


def test_inactive_or_provisional_entries_are_not_suggested(boda, casa):
    scan = new_scan()
    make_photo(scan, event_type=boda, location=casa)
    target = make_photo(scan)
    EventType.objects.filter(pk=boda.pk).update(active=False)
    Location.objects.filter(pk=casa.pk).update(is_provisional=True)

    found = suggest(target)
    assert found["event"] == [] and found["location"] == []


def test_discarded_photos_are_not_references(boda):
    scan = new_scan()
    make_photo(scan, event_type=boda, discarded=True)
    assert suggest(make_photo(scan))["event"] == []


# --- Selection (batch tagging) -----------------------------------------------------------------


def test_selection_suggests_what_part_of_it_already_has(boda):
    scan = new_scan()
    tagged = make_photo(scan, event_type=boda, year=1990)
    others = [make_photo(scan), make_photo(scan)]

    found = ps.suggestions_for_selection([tagged, *others], ps.SceneIndex())

    event = found["event"][0]
    assert event.event_type == boda and event.have == 1
    assert event.reason_label == "Ya la tienen 1 de las seleccionadas"
    assert (found["date"][0].precision, found["date"][0].year) == ("year", 1990)
    assert found["date"][0].have == 1


# --- Photo view ---------------------------------------------------------------------------------


@pytest.fixture
def sisters(db, data_dirs, boda, casa):
    scan = new_scan()
    reference = make_photo(scan, event_type=boda, location=casa, year=1985)
    target = make_photo(scan)
    return reference, target


def test_photo_view_shows_the_suggestions_in_their_panels(client, alice, sisters):
    reference, target = sisters
    client.force_login(alice)

    html = client.get(reverse("photo_detail", args=[target.pk]), {"edit": "1"}).content.decode()

    assert "Sugerencias por fotos parecidas" in html
    assert "¿Boda?" in html and "¿Casa de los abuelos?" in html and "¿1985?" in html
    assert f"/photos/{reference.pk}/image/400/" in html  # the photo it looks like


def test_tapping_a_suggestion_creates_an_ordinary_proposal(client, alice, admin_user, sisters):
    _reference, target = sisters
    client.force_login(alice)
    response = client.post(
        reverse("propose_location", args=[target.pk]),
        {"location": "Casa de los abuelos", "panel": "location"},
        HTTP_HX_REQUEST="true",
    )
    assert response.status_code == 200
    proposal = Proposal.objects.get(photo=target, kind=Proposal.Kind.LOCATION)
    assert proposal.is_open and proposal.votes.count() == 1

    client.force_login(admin_user)
    client.post(reverse("propose_date", args=[target.pk]), {"precision": "year", "year": "1985"})
    target.refresh_from_db()
    assert target.date_value.year == 1985  # an administrator saves it at once


def test_evaluate_command_reports_each_field(boda):
    scan = new_scan()
    make_photo(scan, event_type=boda)
    make_photo(scan, event_type=boda)
    out = StringIO()
    call_command("evaluate_suggestions", "--signals", stdout=out)
    report = out.getvalue()
    assert "all signals" in report and "only visual" in report
    assert "event     photos=2 suggested=100% top1=100% top3=100%" in report
