"""Events of persons: birthdays, weddings… (docs/spec/events.md)."""

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from catalog.models import EventType, Person, Photo, PhotoEventPerson, Proposal
from catalog.services import batch_tagging, event_people, events, voting
from catalog.services.persons import merge_persons, rename_person
from tests.videos.conftest import make_job, make_photo
from videos.models import VideoJob

pytestmark = pytest.mark.django_db
EVENT = Proposal.Kind.EVENT


@pytest.fixture
def types(db):
    return {
        name: EventType.objects.get(name=name)
        for name in ("Boda", "Cumpleaños", "Bautizo", "Comunión", "Navidad")
    }


@pytest.fixture
def couple(db):
    return Person.objects.create(display_name="Luis"), Person.objects.create(
        display_name="Ana", honorific="Tía"
    )


def _wedding(admin, photo, couple, types):
    return voting.create_proposal(
        admin, photo, EVENT, event_type=types["Boda"], event_persons=list(couple)
    )


def test_standard_types_have_their_protagonists(types):
    assert {name: t.subjects for name, t in types.items()} == {
        "Boda": 2,
        "Cumpleaños": 1,
        "Bautizo": 1,
        "Comunión": 1,
        "Navidad": 0,
    }


def test_describe_with_display_names(types, couple):
    luis, ana = couple
    assert event_people.describe(types["Boda"], [luis, ana]) == "Boda de Luis y Ana"
    assert event_people.describe(types["Cumpleaños"], [ana]) == "Cumpleaños de Ana"  # no «Tía»


def test_check_the_number_and_distinct_persons(types, couple):
    luis, ana = couple
    with pytest.raises(ValidationError, match="dos personas"):
        event_people.check(types["Boda"], [luis])
    with pytest.raises(ValidationError, match="distintas"):
        event_people.check(types["Boda"], [luis, luis])
    with pytest.raises(ValidationError, match="de quién"):
        event_people.check(types["Bautizo"], [])
    event_people.check(types["Bautizo"], [ana])


def test_form_takes_ids_or_typed_names_and_creates_nobody_when_incomplete(types, couple, alice):
    luis, ana = couple
    data = {"subject1_id": str(luis.pk), "subject1": "Luis", "subject2": "Rosa Nueva"}
    persons = event_people.from_form(data, types["Boda"], alice)
    assert persons[0] == luis and persons[1].display_name == "Rosa Nueva"
    assert persons[1].is_provisional
    before = Person.objects.count()
    with pytest.raises(ValidationError):
        event_people.from_form({"subject1": "Otra Nueva"}, types["Boda"], alice)
    assert Person.objects.count() == before  # nobody created for half a wedding
    assert event_people.from_form({}, types["Boda"], alice) == []
    assert event_people.from_form({"subject1": "x"}, types["Navidad"], alice) == []


def test_proposal_makes_the_description_and_acceptance_links_the_persons(
    types, couple, admin_user, photo
):
    luis, ana = couple
    proposal = _wedding(admin_user, photo, couple, types)  # an admin's is accepted at once
    assert proposal.value["description"] == "Boda de Luis y Ana"
    assert proposal.value["persons"] == [luis.pk, ana.pk]
    photo.refresh_from_db()
    assert (photo.event_type, photo.event_description) == (types["Boda"], "Boda de Luis y Ana")
    assert event_people.persons_of(photo) == [luis, ana]
    with pytest.raises(ValidationError, match="ya está aceptado"):
        _wedding(admin_user, photo, couple, types)


def test_a_typed_description_is_ignored_and_persons_are_required(types, couple, alice, photo):
    with pytest.raises(ValidationError):
        voting.create_proposal(
            alice, photo, EVENT, event_type=types["Boda"], value={"description": "Mi boda"}
        )
    proposal = voting.create_proposal(
        alice,
        photo,
        EVENT,
        event_type=types["Bautizo"],
        event_persons=[couple[0]],
        value={"description": "lo que sea"},
    )
    assert proposal.value["description"] == "Bautizo de Luis"


def test_types_without_protagonists_are_unchanged(types, alice, photo):
    proposal = voting.create_proposal(
        alice, photo, EVENT, event_type=types["Navidad"], value={"description": "Cena  en casa"}
    )
    assert proposal.value == {"description": "Cena en casa", "event_name": "Navidad"}


def test_provisional_protagonists_follow_the_proposal(types, alice, bob, photo):
    rosa = voting.resolve_person("Rosa Nueva", alice)
    proposal = voting.create_proposal(
        alice, photo, EVENT, event_type=types["Cumpleaños"], event_persons=[rosa]
    )
    assert Person.objects.filter(pk=rosa.pk, is_provisional=True).exists()
    voting.admin_decide(make_admin(), proposal, accept=False)
    assert not Person.objects.filter(pk=rosa.pk).exists()  # nobody else needed her

    rosa = voting.resolve_person("Rosa Nueva", alice)
    proposal = voting.create_proposal(
        alice, photo, EVENT, event_type=types["Cumpleaños"], event_persons=[rosa]
    )
    voting.admin_decide(make_admin("admin3"), proposal, accept=True)
    rosa.refresh_from_db()
    assert not rosa.is_provisional and event_people.persons_of(photo) == [rosa]


def make_admin(username="admin2"):
    from accounts.models import Role
    from tests.conftest import make_user

    return make_user(username, Role.ADMIN)


def test_renaming_a_person_rewrites_photos_proposals_and_videos(
    types, couple, admin_user, alice, photo
):
    luis, ana = couple
    _wedding(admin_user, photo, couple, types)
    other = make_photo()
    open_one = voting.create_proposal(
        alice, other, EVENT, event_type=types["Cumpleaños"], event_persons=[ana]
    )
    job = make_job(
        alice,
        source_type=VideoJob.SourceType.EVENT,
        event_type=types["Boda"],
        event_description="Boda de Luis y Ana",
    )
    Photo.objects.filter(pk=photo.pk).update(catalog_changed_at=None)
    rename_person(admin_user, ana, "Ana María")
    photo.refresh_from_db()
    open_one.refresh_from_db()
    job.refresh_from_db()
    assert photo.event_description == "Boda de Luis y Ana María"
    assert photo.catalog_changed_at is not None  # exported again
    assert open_one.value["description"] == "Cumpleaños de Ana María"
    assert job.event_description == "Boda de Luis y Ana María"


def test_merging_a_person_moves_the_protagonist(types, couple, admin_user, alice, photo):
    luis, ana = couple
    copy = Person.objects.create(display_name="Anita")
    voting.create_proposal(
        admin_user, photo, EVENT, event_type=types["Boda"], event_persons=[luis, copy]
    )
    pending = voting.create_proposal(
        alice, make_photo(), EVENT, event_type=types["Comunión"], event_persons=[copy]
    )
    merge_persons(admin_user, copy, ana)
    photo.refresh_from_db()
    pending.refresh_from_db()
    assert event_people.persons_of(photo) == [luis, ana]
    assert photo.event_description == "Boda de Luis y Ana"
    assert pending.value["persons"] == [ana.pk]
    assert pending.value["description"] == "Comunión de Ana"


def test_a_known_event_brings_its_persons(types, couple, admin_user, alice, photo):
    _wedding(admin_user, photo, couple, types)
    other = make_photo()
    proposal = voting.create_proposal(
        alice, other, EVENT, event_type=types["Boda"], value={"description": "boda de luis y ana"}
    )
    assert proposal.value["persons"] == [p.pk for p in couple]  # like a suggestion
    assert event_people.events_of(couple[1]) == [(types["Boda"], "Boda de Luis y Ana")]


def test_batch_tagging_with_persons(types, couple, admin_user):
    rows = [make_photo(), make_photo()]
    batch_tagging.apply(
        admin_user,
        [p.pk for p in rows],
        event={"event_type": types["Cumpleaños"], "persons": [couple[1]]},
    )
    for photo in rows:
        photo.refresh_from_db()
        assert photo.event_description == "Cumpleaños de Ana"
        assert event_people.persons_of(photo) == [couple[1]]


def test_renaming_a_free_text_event_links_its_persons(types, couple, admin_user):
    luis, ana = couple
    rows = [make_photo(types["Boda"], "Boda de Luis y Ana") for _ in range(2)]
    renamed = events.rename(
        admin_user, types["Boda"], "Boda de Luis y Ana", types["Boda"], "", [luis, ana]
    )
    assert renamed.description == "Boda de Luis y Ana"
    assert all(event_people.persons_of(photo) == [luis, ana] for photo in rows)
    assert PhotoEventPerson.objects.count() == 4


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------


def test_photo_page_offers_person_fields(client, types, alice, photo):
    client.force_login(alice)
    html = client.get(reverse("photo_detail", args=[photo.pk])).content.decode()
    boda = types["Boda"]
    assert f'value="{boda.pk}" data-subjects="2" data-name="Boda"' in html
    assert 'data-person-field="subject1"' in html and 'data-person-field="subject2"' in html
    assert "data-event-description" in html


def test_propose_from_the_photo_page(client, types, couple, admin_user, photo):
    luis, ana = couple
    client.force_login(admin_user)
    client.post(
        reverse("propose_event", args=[photo.pk]),
        {
            "event_type": types["Boda"].pk,
            "subject1_id": luis.pk,
            "subject1": "Luis",
            "subject2": "Ana",
            "description": "ignorada",
        },
    )
    photo.refresh_from_db()
    assert photo.event_description == "Boda de Luis y Ana"
    assert event_people.persons_of(photo) == [luis, ana]


def test_event_and_person_pages_link_each_other(client, types, couple, admin_user, alice, photo):
    from catalog.services import vetoes

    luis, ana = couple
    _wedding(admin_user, photo, couple, types)
    event_url = reverse("event_detail", args=[types["Boda"].pk]) + "?d=Boda%20de%20Luis%20y%20Ana"
    client.force_login(alice)
    html = client.get(event_url).content.decode()
    assert reverse("person_detail", args=[luis.pk]) in html and "Tía Ana" in html
    person = client.get(reverse("person_detail", args=[ana.pk])).content.decode()
    assert "Sus eventos" in person and "Boda de Luis y Ana" in person
    vetoes.veto(alice, ana)
    html = client.get(event_url).content.decode()
    assert reverse("person_detail", args=[ana.pk]) not in html  # vetoed: no chip
    client.force_login(admin_user)
    html = client.get(event_url).content.decode()
    assert f'name="subject2_id" value="{ana.pk}"' in html  # the rename sheet is filled in
