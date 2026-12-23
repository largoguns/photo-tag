"""The review of a visit and «Enviar a votación» (docs/spec/visits.md, 7)."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils import translation

from catalog.models import (
    EventType,
    Face,
    Person,
    PhotoStory,
    Proposal,
    Relationship,
    VisitSuggestion,
)
from catalog.services import stories, story_storage, visit_review
from tests.catalog import visit_helpers as make
from tests.helpers import add_event

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture
def papa(db):
    papa = make.person("José García", "Papá", birth=1952, sex="male")
    make.parent(papa, make.person("Rosario Gil", birth=1925, sex="female"))
    return papa


@pytest.fixture
def visit(alice, papa, data_dirs):
    """Two photos with their clips, waiting for the review."""
    photos = [make.photo(i, faces=[(papa, 100), (None, 600)]) for i in (1, 2)]
    visit = make.ready(alice, papa, photos, status="review", duration_seconds=1500)
    for index, row in enumerate(visit.photos.all()):
        key = f"stories/clip{index}.m4a"
        path = story_storage.path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"audio")
        row.story = PhotoStory.objects.create(
            photo=row.photo,
            author=alice,
            told_by=papa,
            status="draft",
            audio_key=key,
            duration_seconds=30,
            text="Esa es Lola.",
        )
        row.segments, row.transcript, row.save_story = [[0, 30]], "Esa es Lola.", index == 0
        row.transcribed, row.extraction = True, "done"
        row.save()
    return visit


def _lola(row, status="pending", name="Lola", **payload):
    return VisitSuggestion.objects.create(
        visit_photo=row,
        kind="new_person",
        payload={"token": "[N1]", "name": name, "choice": "", **payload},
        status=status,
    )


def _face(row, status="accepted", person=None):
    face = row.photo.faces.get(person=None)
    return VisitSuggestion.objects.create(
        visit_photo=row,
        kind="face_name",
        payload={"face": face.pk, "token": "[N1]", "person": person},
        quote="Esa es Lola.",
        status=status,
    )


def _cousin(row, papa, status="accepted"):
    return VisitSuggestion.objects.create(
        visit_photo=row,
        kind="relationship",
        payload={
            "a": {"token": "[N1]", "person": None},
            "b": {"token": "[YO]", "person": papa.pk},
            "role": "cousin",
        },
        status=status,
    )


def _date(row, status="accepted", year=1969):
    return VisitSuggestion.objects.create(
        visit_photo=row,
        kind="date",
        payload={"value": {"precision": "year", "year": year}, "age": 17, "person": 1},
        status=status,
    )


# --- Deciding ---------------------------------------------------------------------------


def test_the_page_says_it_in_words(client, alice, visit, papa):
    row = visit.photos.first()
    _lola(row), _face(row, "pending"), _cousin(row, papa, "pending"), _date(row, "pending")
    client.force_login(alice)
    body = client.get(reverse("visit_review", args=[visit.pk])).content.decode()
    for text in (
        "Visita a José García",
        "25 minutos",
        "4 propuestas por revisar",
        "La cara de la derecha es Lola (persona nueva)",
        "Lola es primo de José García",
        "Hacia 1969 (tenía 17)",
        "Guardar como anécdota «contada por José García»",
        "Enviar a votación",
    ):
        assert text in body, text


def test_accept_reject_and_take_it_back(client, alice, visit):
    date = _date(visit.photos.first(), "pending")
    client.force_login(alice)
    url = reverse("visit_suggestion", args=[visit.pk, date.pk])
    for action, status in (
        ("accept", "accepted"),
        ("reject", "rejected"),
        ("reject", "pending"),
    ):
        assert client.post(url, {"action": action}).status_code == 302
        date.refresh_from_db()
        assert date.status == status
    response = client.post(url, {"action": "accept"}, headers={"HX-Request": "true"})
    assert 'id="visit-review"' in response.content.decode()
    client.post(reverse("visit_accept_all", args=[visit.pk]))


def test_only_the_creator_and_administrators(client, alice, bob, admin_user, visit):
    date = _date(visit.photos.first())
    with pytest.raises(PermissionDenied):
        visit_review.send(bob, visit)
    client.force_login(bob)
    urls = [
        reverse("visit_suggestion", args=[visit.pk, date.pk]),
        reverse("visit_accept_all", args=[visit.pk]),
        reverse("visit_send", args=[visit.pk]),
        reverse("visit_story", args=[visit.pk, visit.photos.first().pk]),
    ]
    assert {client.post(url).status_code for url in urls} == {403}
    clip = reverse("visit_clip", args=[visit.pk, visit.photos.first().pk])
    assert client.get(clip).status_code == 403
    client.force_login(alice)
    assert client.get(clip).status_code == 200
    client.force_login(admin_user)
    assert client.get(clip).status_code == 200


def test_the_text_is_corrected_before_saving(client, alice, visit):
    row = visit.photos.first()
    client.force_login(alice)
    url = reverse("visit_story", args=[visit.pk, row.pk])
    client.post(url, {"text": "Esa es Lola, la del horno."})
    client.post(url, {"keep": "no"})
    row.refresh_from_db()
    row.story.refresh_from_db()
    assert row.transcript == row.story.text == "Esa es Lola, la del horno."
    assert not row.save_story and row.story.status == "draft"


# --- Sending ----------------------------------------------------------------------------


def test_send_creates_the_proposals_and_publishes_the_stories(alice, visit, papa):
    first, second = visit.photos.all()
    lola, face, cousin = _lola(first, "accepted"), _face(first), _cousin(first, papa)
    date, no = _date(first), _date(second, "rejected", 1980)
    forgotten = _date(second, "pending", 1981)
    assert stories.for_photo(first.photo, alice) == []

    result = visit_review.send(alice, visit)
    assert (result.sent, result.failed, result.stories) == (3, 0, 1)
    person = Person.objects.get(display_name="Lola")
    naming = Proposal.objects.get(kind="face_identity")
    assert naming.person == person and naming.author == alice
    assert naming.votes.get().user == alice and naming.votes.get().value == 1
    assert Proposal.objects.get(kind="date").value == {"precision": "year", "year": 1969}
    assert Relationship.objects.filter(kind="cousin").count() == 1
    for suggestion, status in (
        (lola, "sent"),
        (face, "sent"),
        (cousin, "sent"),
        (date, "sent"),
        (no, "rejected"),
        (forgotten, "rejected"),
    ):
        suggestion.refresh_from_db()
        assert suggestion.status == status
    face.refresh_from_db()
    assert face.proposal == naming

    (story,) = stories.for_photo(first.photo, alice)
    assert story.status == "ready" and story.told_by == papa
    assert story.visit_when and papa in story.shown_persons
    assert stories.for_photo(second.photo, alice) == []  # «No»
    page = stories.for_person_page(papa, alice)
    assert page["person_voices"] == [story] and page["person_stories"] == []
    visit.refresh_from_db()
    assert visit.status == "done"
    with pytest.raises(ValidationError):
        visit_review.send(alice, visit)


def test_the_photo_and_the_person_show_the_voice(client, alice, visit, papa):
    visit_review.send(alice, visit)
    photo = visit.photos.first().photo
    client.force_login(alice)
    body = client.get(reverse("story_section", args=[photo.pk])).content.decode()
    assert "Contada por José García" in body and "Visita del" in body
    body = client.get(reverse("person_detail", args=[papa.pk])).content.decode()
    assert "Voces" in body


def test_the_same_new_name_in_two_photos_is_one_person(alice, visit):
    for row in visit.photos.all():
        _lola(row, "accepted")
        _face(row)
    assert visit_review.send(alice, visit).failed == 0
    person = Person.objects.get(display_name="Lola")
    assert Proposal.objects.filter(kind="face_identity", person=person).count() == 2


def test_a_new_name_is_somebody_who_exists(client, alice, visit):
    lola = make.person("Dolores Ruiz")
    row = visit.photos.first()
    who, _naming = _lola(row), _face(row)
    client.force_login(alice)
    client.post(
        reverse("visit_suggestion", args=[visit.pk, who.pk]),
        {"action": "existing", "person_id": lola.pk},
    )
    visit_review.send(alice, visit)
    assert Proposal.objects.get(kind="face_identity").person == lola
    assert not Person.objects.filter(display_name="Lola").exists()


def test_a_name_the_family_has_needs_an_answer(alice, visit):
    make.person("Lola Pérez")
    row = visit.photos.first()
    who, naming = _lola(row, "accepted"), _face(row)
    assert visit_review.send(alice, visit).failed == 1
    naming.refresh_from_db()
    visit.refresh_from_db()
    assert naming.status == "accepted" and "Di quién es «Lola»" in naming.error
    assert visit.status == "review" and not Proposal.objects.exists()
    visit_review.who_is(alice, visit, who, None)  # somebody new
    assert visit_review.send(alice, visit).failed == 0
    assert Person.objects.filter(display_name="Lola").exists()


def test_rejecting_the_person_leaves_what_needs_them(alice, visit):
    row = visit.photos.first()
    _lola(row, "rejected")
    naming = _face(row)
    assert visit_review.send(alice, visit).failed == 1
    naming.refresh_from_db()
    assert "Has descartado a «Lola»" in naming.error
    assert not Person.objects.filter(display_name="Lola").exists()


def test_nothing_twice(alice, visit, papa):
    """What the photo already has makes no proposal."""
    row = visit.photos.first()
    Face.objects.filter(photo=row.photo, person=None).update(person=papa)
    face = row.photo.faces.first()
    VisitSuggestion.objects.create(
        visit_photo=row,
        kind="face_name",
        payload={"face": face.pk, "token": "[YO]", "person": papa.pk},
        status="accepted",
    )
    feria = EventType.objects.create(name="Romería del pueblo")
    add_event(row.photo, feria, "Romería 1969")
    VisitSuggestion.objects.create(
        visit_photo=row,
        kind="event",
        payload={"event_type": feria.pk, "description": "romería 1969", "people": []},
        status="accepted",
    )
    assert visit_review.send(alice, visit).failed == 0
    assert not Proposal.objects.exists()


def test_place_and_event(alice, visit, papa):
    row = visit.photos.first()
    boda = EventType.objects.get(name="Boda")
    VisitSuggestion.objects.create(
        visit_photo=row,
        kind="place",
        payload={"name": "La plaza", "locality": "Córdoba"},
        status="accepted",
    )
    _lola(row, "accepted")
    VisitSuggestion.objects.create(
        visit_photo=row,
        kind="event",
        payload={
            "event_type": boda.pk,
            "description": "",
            "people": [
                {"token": "[YO]", "person": papa.pk},
                {"token": "[N1]", "person": None},
            ],
        },
        status="accepted",
    )
    assert visit_review.send(alice, visit).failed == 0
    place = Proposal.objects.get(kind="location")
    assert place.location.name == "La plaza" and place.location.locality == "Córdoba"
    event = Proposal.objects.get(kind="event")
    assert event.value["description"] == "Boda de José García y Lola"


def test_an_administrator_settles_it(admin_user, visit):
    _date(visit.photos.first())
    visit_review.send(admin_user, visit)
    photo = visit.photos.first().photo
    photo.refresh_from_db()
    assert photo.date_value.year == 1969
