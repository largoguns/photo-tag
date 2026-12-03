"""Several events per photo (docs/spec/multiple-events.md)."""

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from catalog.models import EventType, Person, Photo, PhotoEvent, Proposal, Vote
from catalog.services import batch_tagging, events, photo_events, voting
from exporter.services import xmp
from gamification.models import ScoreEvent
from tests.helpers import add_event
from tests.helpers import events as events_of
from tests.videos.conftest import make_photo

pytestmark = pytest.mark.django_db
EVENT = Proposal.Kind.EVENT
Action = Proposal.EventAction
Status = Proposal.Status


@pytest.fixture
def types(db):
    return {
        name: EventType.objects.get(name=name)
        for name in ("Vacaciones", "Cumpleaños", "Navidad", "Boda", "Otro")
    }


@pytest.fixture
def ana(db):
    return Person.objects.create(display_name="Ana")


@pytest.fixture
def luis(db):
    return Person.objects.create(display_name="Luis")


def propose(user, photo, event_type=None, description="", persons=None, **kwargs):
    return voting.create_proposal(
        user,
        photo,
        EVENT,
        event_type=event_type,
        event_persons=persons,
        value={"description": description},
        **kwargs,
    )


def accept(proposal, voter):
    """A second vote: with the default thresholds (2 votes) the proposal is accepted."""
    proposal = voting.cast_vote(voter, proposal, Vote.UP)
    return proposal


# --- Adding ----------------------------------------------------------------------------


def test_a_birthday_is_added_to_the_holidays(photo, types, ana, alice, bob):
    add_event(photo, types["Vacaciones"], "Vacaciones en Benidorm")
    proposal = propose(alice, photo, types["Cumpleaños"], persons=[ana])
    assert proposal.event_action == Action.ADD and proposal.target_event is None
    assert accept(proposal, bob).status == Status.ACCEPTED
    assert events_of(photo) == [
        (types["Cumpleaños"], "Cumpleaños de Ana"),
        (types["Vacaciones"], "Vacaciones en Benidorm"),
    ]  # by the order of the types


def test_other_holidays_change_the_holidays(photo, types, alice, bob):
    holidays = add_event(photo, types["Vacaciones"], "Vacaciones en Benidorm")
    proposal = propose(alice, photo, types["Vacaciones"], "Vacaciones en Asturias")
    assert proposal.event_action == Action.REPLACE and proposal.target_event == holidays
    assert proposal.label() == "Cambiar el evento por Vacaciones — Vacaciones en Asturias"
    accept(proposal, bob)
    assert events_of(photo) == [(types["Vacaciones"], "Vacaciones en Asturias")]


def test_two_birthdays_in_one_photo(photo, types, ana, luis, admin_user):
    propose(admin_user, photo, types["Cumpleaños"], persons=[ana])
    propose(admin_user, photo, types["Cumpleaños"], persons=[luis])
    assert events_of(photo) == [
        (types["Cumpleaños"], "Cumpleaños de Ana"),
        (types["Cumpleaños"], "Cumpleaños de Luis"),
    ]
    with pytest.raises(ValidationError, match="ya tiene «Cumpleaños de Ana», con Ana"):
        propose(admin_user, photo, types["Cumpleaños"], persons=[ana])


def test_an_event_the_photo_has_cannot_be_added_again(photo, types, alice):
    add_event(photo, types["Navidad"], "Nochebuena")
    with pytest.raises(ValidationError, match="ya está aceptado"):
        propose(alice, photo, types["Navidad"], " nochebuena ")


def test_no_more_than_the_maximum(photo, types, ana, alice, settings):
    settings.PHOTO_MAX_EVENTS = 2
    add_event(photo, types["Vacaciones"], "Benidorm")
    add_event(photo, types["Navidad"], "Nochebuena")
    with pytest.raises(ValidationError, match="cambia o quita uno"):
        propose(alice, photo, types["Cumpleaños"], persons=[ana])
    # Changing one is still possible: it is not one more.
    assert propose(alice, photo, types["Vacaciones"], "Asturias").event_action == Action.REPLACE


def test_an_identical_open_proposal_gets_the_vote(photo, types, alice, bob):
    first = propose(alice, photo, types["Navidad"], "Nochebuena")
    again = propose(bob, photo, types["Navidad"], "Nochebuena")
    assert again.pk == first.pk and again.status == Status.ACCEPTED


# --- Changing and removing -------------------------------------------------------------


def test_removing_goes_through_the_votes(photo, types, alice, bob):
    holidays = add_event(photo, types["Vacaciones"], "Benidorm")
    proposal = propose(alice, photo, event_action=Action.REMOVE, target_event=holidays)
    assert proposal.label() == "Quitar el evento Vacaciones — Benidorm"
    assert proposal.status == Status.OPEN and events_of(photo)
    accept(proposal, bob)
    assert events_of(photo) == []
    assert proposal.label() == "Quitar el evento Vacaciones — Benidorm"  # still reads well


def test_removing_the_last_event_takes_the_photo_back_to_in_progress(photo, types, admin_user):
    for face in photo.faces.all():
        face.person = Person.objects.create(display_name=f"P{face.pk}")
        face.save()
    propose(admin_user, photo, types["Navidad"], "Nochebuena")
    photo.refresh_from_db()
    assert photo.status == Photo.Status.CATALOGED
    (event,) = photo_events.events_of(photo)
    propose(admin_user, photo, event_action=Action.REMOVE, target_event=event)
    photo.refresh_from_db()
    assert photo.status == Photo.Status.IN_PROGRESS


def test_change_and_remove_of_the_same_event_compete(photo, types, alice, bob, carol):
    holidays = add_event(photo, types["Vacaciones"], "Benidorm")
    change = propose(alice, photo, types["Vacaciones"], "Asturias", target_event=holidays)
    remove = propose(carol, photo, event_action=Action.REMOVE, target_event=holidays)
    other = propose(carol, photo, types["Navidad"], "Nochebuena")  # another event: no
    accept(change, bob)
    remove.refresh_from_db()
    other.refresh_from_db()
    assert remove.status == Status.SUPERSEDED
    assert other.status == Status.OPEN


def test_adds_of_a_type_without_protagonists_compete(photo, types, ana, luis, alice, bob):
    benidorm = propose(alice, photo, types["Vacaciones"], "Benidorm")
    asturias = propose(bob, photo, types["Vacaciones"], "Asturias")
    first = propose(alice, photo, types["Cumpleaños"], persons=[ana])
    second = propose(bob, photo, types["Cumpleaños"], persons=[luis])
    accept(benidorm, bob)
    accept(first, bob)
    for proposal in (asturias, second):
        proposal.refresh_from_db()
    assert asturias.status == Status.SUPERSEDED  # one holidays per photo
    assert second.status == Status.OPEN  # birthdays are voted on their own


def test_proposals_about_an_event_that_goes_are_superseded(photo, types, alice, bob, carol):
    holidays = add_event(photo, types["Vacaciones"], "Benidorm")
    pending = propose(carol, photo, types["Vacaciones"], "Asturias", target_event=holidays)
    accept(propose(alice, photo, event_action=Action.REMOVE, target_event=holidays), bob)
    pending.refresh_from_db()
    assert pending.status == Status.SUPERSEDED


def test_two_adds_that_would_go_over_the_maximum(photo, types, alice, bob, settings):
    settings.PHOTO_MAX_EVENTS = 2
    add_event(photo, types["Vacaciones"], "Benidorm")
    navidad = propose(alice, photo, types["Navidad"], "Nochebuena")
    boda = propose(alice, photo, types["Otro"], "Fiesta")  # both fit when proposed
    accept(navidad, bob)
    accept(boda, bob)
    boda.refresh_from_db()
    assert boda.status == Status.SUPERSEDED  # no room left when its turn came
    assert len(events_of(photo)) == 2


def test_an_add_whose_type_arrived_meanwhile_is_superseded(photo, types, alice, bob):
    first = propose(alice, photo, types["Vacaciones"], "Benidorm")
    second = propose(alice, photo, types["Navidad"], "Nochebuena")
    holiday = add_event(photo, types["Navidad"], "Cena")  # e.g. accepted through another way
    accept(second, bob)
    second.refresh_from_db()
    assert second.status == Status.SUPERSEDED
    assert holiday.pk in [e.pk for e in photo_events.events_of(photo)]
    assert first.status == Status.OPEN


def test_an_administrator_saves_at_once(photo, types, admin_user):
    holidays = add_event(photo, types["Vacaciones"], "Benidorm")
    removal = propose(admin_user, photo, event_action=Action.REMOVE, target_event=holidays)
    assert removal.status == Status.ACCEPTED and removal.decided_by == admin_user
    assert events_of(photo) == []


def test_the_form_posts_add_replace_and_remove(client, photo, types, alice):
    client.force_login(alice)
    url = reverse("propose_event", args=[photo.pk])
    client.post(url, {"event_type": types["Navidad"].pk, "description": "Nochebuena"})
    proposal = Proposal.objects.get()
    add_event(photo, types["Vacaciones"], "Benidorm")
    holidays = PhotoEvent.objects.get(event_type=types["Vacaciones"])
    data = {"action": "replace", "target": holidays.pk, "event_type": types["Vacaciones"].pk}
    client.post(url, {**data, "description": "Asturias"})
    client.post(url, {"action": "remove", "target": holidays.pk})
    actions = list(Proposal.objects.exclude(pk=proposal.pk).values_list("event_action", flat=True))
    assert sorted(actions) == ["remove", "replace"]
    response = client.post(url, {"action": "remove", "target": 999}, HTTP_HX_REQUEST="true")
    assert "ya no está en la foto" in response.content.decode()


# --- Panel and view mode -----------------------------------------------------------------


def test_the_panel_lists_each_event_with_change_and_remove(client, photo, types, alice):
    holidays = add_event(photo, types["Vacaciones"], "Benidorm")
    add_event(photo, types["Navidad"], "Nochebuena")
    propose(alice, photo, types["Vacaciones"], "Asturias")
    client.force_login(alice)
    html = client.get(reverse("photo_detail", args=[photo.pk]), {"edit": 1}).content.decode()
    assert "Eventos" in html and "Benidorm" in html and "Nochebuena" in html
    assert f'data-open-sheet="event-sheet-{holidays.pk}"' in html
    assert 'name="action" value="remove"' in html and "Cambiar el evento por" in html
    assert 'data-open-sheet="event-sheet-add"' in html  # «Añadir evento»
    assert f'data-replaces="{photo_events.label(holidays)}"' in html


def test_with_the_maximum_the_add_button_explains_why(client, photo, types, alice, settings):
    settings.PHOTO_MAX_EVENTS = 1
    add_event(photo, types["Navidad"], "Nochebuena")
    client.force_login(alice)
    html = client.get(reverse("photo_detail", args=[photo.pk]), {"edit": 1}).content.decode()
    assert 'data-open-sheet="event-sheet-add"' not in html
    assert "ya tiene el máximo de 1 evento" in html


def test_view_mode_lists_every_event(client, photo, types, alice):
    for face in photo.faces.all():
        face.person = Person.objects.create(display_name=f"P{face.pk}")
        face.save()
    add_event(photo, types["Vacaciones"], "Benidorm")
    add_event(photo, types["Navidad"], "Nochebuena")
    from catalog.models import Location

    Photo.objects.filter(pk=photo.pk).update(
        status=Photo.Status.CATALOGED,
        date_value="1990-01-01",
        date_precision=Photo.DatePrecision.YEAR,
        location=Location.objects.create(name="Casa", name_key="casa"),
    )
    client.force_login(alice)
    html = client.get(reverse("photo_detail", args=[photo.pk])).content.decode()
    facts = html.split('class="photo-facts"', 1)[1]
    assert facts.count('class="facts-event"') == 2


# --- Gallery, events screen, batch, export, videos ---------------------------------------


def test_gallery_filters_by_several_event_types(client, types, alice):
    both = make_photo(types["Vacaciones"], "Benidorm")
    add_event(both, types["Cumpleaños"], "Cumpleaños de Ana")
    only_holidays = make_photo(types["Vacaciones"], "Asturias")
    client.force_login(alice)
    url = reverse("gallery")
    html = client.get(f"{url}?event={types['Vacaciones'].pk}&event={types['Cumpleaños'].pk}")
    html = html.content.decode()
    assert "Vacaciones +1" in html and "1 foto" in html
    html = client.get(f"{url}?event={types['Vacaciones'].pk}").content.decode()
    assert "2 fotos" in html
    assert Photo.objects.with_event_types([types["Vacaciones"]]).count() == 2
    assert list(Photo.objects.with_event_types([types["Vacaciones"], types["Cumpleaños"]])) == [
        both
    ]
    assert only_holidays.pk != both.pk


def test_a_photo_counts_in_each_of_its_events(types, ana, luis):
    photo = make_photo(types["Cumpleaños"], "Cumpleaños de Ana", year=1990)
    add_event(photo, types["Cumpleaños"], "Cumpleaños de Luis")
    add_event(photo, types["Vacaciones"], "Benidorm")
    rows, type_rows = events.collect()
    assert {row.description: row.photo_count for row in rows} == {
        "Cumpleaños de Ana": 1,
        "Cumpleaños de Luis": 1,
        "Benidorm": 1,
    }
    counts = {row.event_type.name: (row.photo_count, row.event_count) for row in type_rows}
    assert counts == {"Cumpleaños": (1, 2), "Vacaciones": (1, 1)}


def test_renaming_into_an_event_the_photo_has_joins_them(types, admin_user):
    navidad = types["Navidad"]
    joined = make_photo(navidad, "Cena")
    add_event(joined, types["Vacaciones"], "Benidorm")
    add_event(joined, types["Boda"], "Boda vieja")  # Boda has protagonists in the defaults
    alone = make_photo(types["Boda"], "Boda vieja")
    EventType.objects.filter(pk=types["Boda"].pk).update(subjects=0)
    boda = EventType.objects.get(pk=types["Boda"].pk)
    renamed = events.rename(admin_user, boda, "Boda vieja", navidad, "cena")
    assert (renamed.photos, renamed.merged) == (2, 0)
    assert events_of(joined) == [(navidad, "Cena"), (types["Vacaciones"], "Benidorm")]
    assert events_of(alone) == [(navidad, "cena")]


def test_renaming_skips_a_photo_with_another_event_of_that_type(types, admin_user):
    photo = make_photo(types["Navidad"], "Nochebuena")
    add_event(photo, types["Vacaciones"], "Benidorm")
    renamed = events.rename(
        admin_user, types["Navidad"], "Nochebuena", types["Vacaciones"], "Ibiza"
    )
    assert (renamed.photos, renamed.skipped) == (0, 1)
    assert events_of(photo) == [(types["Navidad"], "Nochebuena"), (types["Vacaciones"], "Benidorm")]


def test_xmp_has_every_event(photo, types):
    add_event(photo, types["Vacaciones"], "Vacaciones en Benidorm")
    add_event(photo, types["Navidad"], "Nochebuena")
    tags = xmp.tags(photo)
    assert {"Eventos/Vacaciones", "Eventos/Vacaciones/Vacaciones en Benidorm"} <= set(tags)
    assert {"Eventos/Navidad", "Eventos/Navidad/Nochebuena"} <= set(tags)
    args = xmp.exiftool_args(photo, "out.xmp")
    descriptions = [a for a in args if a.startswith("-XMP-dc:Description=")]
    assert descriptions in (
        ["-XMP-dc:Description=Vacaciones en Benidorm · Nochebuena"],
        ["-XMP-dc:Description=Nochebuena · Vacaciones en Benidorm"],
    )


def test_changing_an_event_counts_as_a_catalog_change(photo, types, admin_user):
    add_event(photo, types["Navidad"], "Nochebuena")
    Photo.objects.filter(pk=photo.pk).update(catalog_changed_at=None)
    propose(admin_user, photo, types["Vacaciones"], "Benidorm")
    photo.refresh_from_db()
    assert photo.catalog_changed_at is not None


def test_a_photo_is_in_the_video_of_each_of_its_events(alice, bob, types):
    from videos.services import creation, freshness
    from videos.services.sources.event import event_photos

    rows = [make_photo(types["Navidad"], "Nochebuena", year=1985) for _ in range(8)]
    for row in rows[:3]:
        add_event(row, types["Vacaciones"], "Benidorm")
    assert set(event_photos(types["Navidad"], "nochebuena")) == set(rows)
    assert set(event_photos(types["Vacaciones"], "Benidorm")) == set(rows[:3])

    job = creation.create_event_video(alice, types["Navidad"], "Nochebuena", {})
    assert not freshness.is_stale(job)
    event = PhotoEvent.objects.get(photo=rows[0], event_type=types["Navidad"])
    change = propose(alice, rows[0], types["Navidad"], "Cena de Navidad", target_event=event)
    accept(change, bob)
    assert freshness.is_stale(job)  # the photo left the event


def test_batch_reports_no_room(admin_user, types, settings):
    settings.PHOTO_MAX_EVENTS = 1
    full = make_photo(types["Vacaciones"], "Benidorm")
    result = batch_tagging.apply(
        admin_user, [full.pk], event={"event_type": types["Navidad"], "description": "Cena"}
    )["event"]
    assert (result.saved, result.full) == (0, 1)


# --- Points -------------------------------------------------------------------------------


def test_points_for_adding_changing_and_removing(photo, types, alice, bob, carol):
    def points(user, reason):
        return sum(
            ScoreEvent.objects.filter(user=user, reason=reason).values_list("points", flat=True)
        )

    added = accept(propose(alice, photo, types["Vacaciones"], "Benidorm"), bob)
    assert points(alice, "proposal.event") == 10
    holidays = PhotoEvent.objects.get()
    accept(propose(carol, photo, types["Vacaciones"], "Asturias", target_event=holidays), bob)
    added.refresh_from_db()
    assert added.status == Status.SUPERSEDED  # its event was changed: points back
    assert points(alice, "proposal.event") == 0 and points(carol, "proposal.event") == 10
    holidays.refresh_from_db()
    accept(propose(alice, photo, event_action=Action.REMOVE, target_event=holidays), bob)
    assert points(alice, "proposal.event_remove") == 5
    assert points(carol, "proposal.event") == 0
