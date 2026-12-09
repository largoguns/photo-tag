"""Data migration to PhotoEvent (docs/spec/multiple-events.md, «Migración de datos»)."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

pytestmark = pytest.mark.migration

BEFORE = [("catalog", "0031_photo_crop_covers")]
AFTER = [("catalog", "0034_remove_photo_event_fields")]


def migrate(target):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(target)
    return executor.loader.project_state(target).apps


@pytest.fixture
def old_apps(transactional_db):
    apps = migrate(BEFORE)
    yield apps
    migrate(executor_leaf())


def executor_leaf():
    executor = MigrationExecutor(connection)
    return executor.loader.graph.leaf_nodes()


def _old_data(apps):
    Scan = apps.get_model("catalog", "Scan")
    Photo = apps.get_model("catalog", "Photo")
    EventType = apps.get_model("catalog", "EventType")
    Person = apps.get_model("catalog", "Person")
    PhotoEventPerson = apps.get_model("catalog", "PhotoEventPerson")
    Proposal = apps.get_model("catalog", "Proposal")

    from tests.conftest import make_user

    user = make_user("old")  # accounts is not rolled back: the current model
    scan = Scan.objects.create(sha256="m" * 64, file_name="m.jpg")
    boda = EventType.objects.get(name="Boda")
    wedding = Photo.objects.create(
        scan=scan,
        file_name="m0.jpg",
        index=0,
        width=10,
        height=10,
        event_type=boda,
        event_description="Boda de Luis y Ana",
    )
    plain = Photo.objects.create(scan=scan, file_name="m1.jpg", index=1, width=10, height=10)
    luis = Person.objects.create(display_name="Luis")
    ana = Person.objects.create(display_name="Ana")
    PhotoEventPerson.objects.create(photo=wedding, person=luis, position=0)
    PhotoEventPerson.objects.create(photo=wedding, person=ana, position=1)
    accepted = Proposal.objects.create(
        photo=wedding,
        kind="event",
        status="accepted",
        event_type=boda,
        author_id=user.pk,
        value={"description": "Boda de Luis y Ana", "persons": [luis.pk, ana.pk]},
    )
    old = Proposal.objects.create(
        photo=wedding,
        kind="event",
        status="superseded",
        event_type=boda,
        author_id=user.pk,
        value={"description": "Otra boda"},
    )
    open_on_wedding = Proposal.objects.create(
        photo=wedding,
        kind="event",
        status="open",
        event_type=EventType.objects.get(name="Navidad"),
        author_id=user.pk,
        value={"description": "Nochebuena"},
    )
    open_on_plain = Proposal.objects.create(
        photo=plain,
        kind="event",
        status="open",
        event_type=boda,
        author_id=user.pk,
        value={"description": "Boda"},
    )
    return {
        "wedding": wedding.pk,
        "plain": plain.pk,
        "persons": [luis.pk, ana.pk],
        "accepted": accepted.pk,
        "old": old.pk,
        "open_on_wedding": open_on_wedding.pk,
        "open_on_plain": open_on_plain.pk,
    }


def test_events_protagonists_and_open_proposals_move_and_back(old_apps):
    ids = _old_data(old_apps)

    apps = migrate(AFTER)
    PhotoEvent = apps.get_model("catalog", "PhotoEvent")
    Proposal = apps.get_model("catalog", "Proposal")
    (event,) = PhotoEvent.objects.all()
    assert event.photo_id == ids["wedding"] and event.description == "Boda de Luis y Ana"
    assert event.description_key == "boda de luis y ana"
    assert event.proposal_id == ids["accepted"]  # the accepted proposal with that value
    people = event.people.order_by("position").values_list("person_id", flat=True)
    assert list(people) == ids["persons"]
    on_wedding = Proposal.objects.get(pk=ids["open_on_wedding"])
    assert (on_wedding.event_action, on_wedding.target_event_id) == ("replace", event.pk)
    on_plain = Proposal.objects.get(pk=ids["open_on_plain"])
    assert (on_plain.event_action, on_plain.target_event_id) == ("add", None)
    old = Proposal.objects.get(pk=ids["old"])
    assert (old.event_action, old.target_event_id) == ("add", None)

    apps = migrate(BEFORE)  # reversible while each photo has one event
    Photo = apps.get_model("catalog", "Photo")
    PhotoEventPerson = apps.get_model("catalog", "PhotoEventPerson")
    wedding = Photo.objects.get(pk=ids["wedding"])
    assert (wedding.event_type.name, wedding.event_description) == ("Boda", "Boda de Luis y Ana")
    assert (
        list(
            PhotoEventPerson.objects.filter(photo=wedding)
            .order_by("position")
            .values_list("person_id", flat=True)
        )
        == ids["persons"]
    )
