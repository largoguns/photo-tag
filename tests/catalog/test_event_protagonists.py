"""Events catalogued before their protagonists (docs/spec/events.md)."""

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from accounts.models import AuditLog
from catalog.models import EventLinkSkip, EventType, Person, PersonNickname, PhotoEvent, Proposal
from catalog.services import event_people, photo_events, vetoes, voting
from tests.helpers import add_event, events, persons
from tests.videos.conftest import make_job, make_photo
from videos.models import VideoJob

pytestmark = pytest.mark.django_db
EVENT = Proposal.Kind.EVENT


@pytest.fixture
def types(db):
    return {name: EventType.objects.get(name=name) for name in ("Cumpleaños", "Boda", "Navidad")}


def person(name, honorific=""):
    return Person.objects.create(display_name=name, honorific=honorific)


def page(client, photo, **params):
    return client.get(
        reverse("photo_detail", args=[photo.pk]), {"edit": 1, **params}
    ).content.decode()


# --- Suggestion ---------------------------------------------------------------------------


def test_one_maria_is_suggested(types):
    maria = person("María")
    assert event_people.suggest(types["Cumpleaños"], "Cumpleaños de María") == [maria]
    assert event_people.suggest(types["Cumpleaños"], "cumpleanos DE maria") == [maria]


def test_with_two_marias_the_one_in_the_photo_wins(types):
    person("María")
    in_photo = person("María")
    photo = make_photo(faces=[(10, 10, 50, 50, in_photo)])
    assert event_people.suggest(types["Cumpleaños"], "Cumpleaños de María", [photo]) == [in_photo]
    assert event_people.suggest(types["Cumpleaños"], "Cumpleaños de María", [make_photo()]) == [
        None
    ]


def test_a_wedding_has_two_places(types):
    luis, ana = person("Luis"), person("Ana")
    assert event_people.suggest(types["Boda"], "Boda de Luis y Ana") == [luis, ana]
    assert event_people.suggest(types["Boda"], "Boda de Luis, Ana") == [luis, ana]
    assert event_people.suggest(types["Boda"], "Boda de Luis y Nadie") == [luis, None]
    assert event_people.suggest(types["Boda"], "Boda de Luis") == [None, None]


def test_unreadable_descriptions_suggest_nothing(types):
    person("Casa")
    assert event_people.suggest(types["Cumpleaños"], "Fiesta en casa") == [None]
    assert event_people.suggest(types["Navidad"], "Navidad de Casa") == []  # no protagonists


def test_honorific_nickname_and_english(types):
    pepa = person("Pepa", honorific="Tita")
    lolo = person("Manuel")
    PersonNickname.objects.create(person=lolo, text="Lolo", text_key="lolo")
    assert event_people.suggest(types["Cumpleaños"], "Cumpleaños de la Tita Pepa") == [pepa]
    assert event_people.suggest(types["Cumpleaños"], "Cumpleaños de Lolo") == [lolo]
    assert event_people.suggest(types["Cumpleaños"], "Birthday of Pepa") == [pepa]


# --- Photo panel and view mode --------------------------------------------------------------


def test_the_panel_shows_the_protagonists_without_the_vetoed(client, types, alice):
    ana, luis = person("Ana"), person("Luis")
    photo = make_photo()
    add_event(photo, types["Boda"], "Boda de Luis y Ana", [luis, ana])
    client.force_login(alice)
    html = page(client, photo)
    assert 'class="chip protagonist-chip"' in html
    assert reverse("person_detail", args=[ana.pk]) in html
    assert "Sin enlazar a sus personas" not in html
    vetoes.veto(alice, ana)
    html = client.get(reverse("photo_detail", args=[photo.pk]), {"edit": 1}).content.decode()
    chips = html.split('class="chips event-protagonists"', 1)[1].split("</ul>", 1)[0]
    assert reverse("person_detail", args=[luis.pk]) in chips
    assert reverse("person_detail", args=[ana.pk]) not in chips


def test_an_unlinked_event_offers_to_link_with_the_suggestion(client, types, alice):
    maria = person("María")
    photo = make_photo()
    event = add_event(photo, types["Cumpleaños"], "Cumpleaños de María")
    add_event(photo, types["Navidad"], "Nochebuena")  # no protagonists: nothing to say
    client.force_login(alice)
    html = page(client, photo)
    assert html.count("Sin enlazar a sus personas") == 1
    assert f'data-open-sheet="event-sheet-{event.pk}"' in html
    sheet = html.split(f'id="event-sheet-{event.pk}"', 1)[1].split("</dialog>", 1)[0]
    assert 'value="María"' in sheet and f'name="subject1_id" value="{maria.pk}"' in sheet


def test_linking_from_the_photo_is_a_proposal(client, types, alice, bob):
    maria = person("María")
    photo = make_photo()
    event = add_event(photo, types["Cumpleaños"], "Cumpleaños de Maria")
    client.force_login(alice)
    client.post(
        reverse("propose_event", args=[photo.pk]),
        {
            "action": "replace",
            "target": event.pk,
            "event_type": types["Cumpleaños"].pk,
            "subject1": "María",
            "subject1_id": maria.pk,
        },
    )
    proposal = Proposal.objects.get()
    assert proposal.status == Proposal.Status.OPEN and proposal.target_event == event
    voting.cast_vote(bob, proposal, 1)
    assert persons(photo) == [maria]
    assert events(photo) == [(types["Cumpleaños"], "Cumpleaños de María")]


def test_view_mode_shows_the_protagonists(client, types, alice):
    from catalog.models import Location, Photo

    ana = person("Ana")
    photo = make_photo(year=1990, faces=[(10, 10, 50, 50, ana)])
    add_event(photo, types["Cumpleaños"], "Cumpleaños de Ana", [ana])
    Photo.objects.filter(pk=photo.pk).update(
        status=Photo.Status.CATALOGED, location=Location.objects.create(name="C", name_key="c")
    )
    client.force_login(alice)
    html = client.get(reverse("photo_detail", args=[photo.pk])).content.decode()
    facts = html.split('class="photo-facts"', 1)[1]
    assert 'class="chip protagonist-chip"' in facts


# --- Duplicates ----------------------------------------------------------------------------


def test_the_duplicate_says_who_is_linked(types, alice):
    from django.core.exceptions import ValidationError

    maria = person("María")
    photo = make_photo()
    add_event(photo, types["Cumpleaños"], "Cumpleaños de María", [maria])
    with pytest.raises(ValidationError, match="La foto ya tiene «Cumpleaños de María», con María."):
        voting.create_proposal(
            alice, photo, EVENT, event_type=types["Cumpleaños"], event_persons=[maria]
        )
    other = person("María")  # a namesake: a proposal, as always
    proposal = voting.create_proposal(
        alice, photo, EVENT, event_type=types["Cumpleaños"], event_persons=[other]
    )
    assert proposal.value["persons"] == [other.pk]


def test_the_form_preview_counts_the_photos_of_namesakes():
    from django.conf import settings

    js = (settings.BASE_DIR / "static" / "js" / "app.js").read_text()
    preview = js.split("function updateEventPreview(form)", 1)[1].split("\n  }\n", 1)[0]
    assert "photosText(person.photos" in preview and "namesakes > 1" in preview


# --- Administration ------------------------------------------------------------------------


@pytest.fixture
def old_events(types):
    """Two photos of «Cumpleaños de Maria» (one already linked), a wedding with a clear
    suggestion and a birthday nobody can tell."""
    maria, luis, ana = person("María"), person("Luis"), person("Ana")
    rows = [make_photo(types["Cumpleaños"], "Cumpleaños de Maria") for _ in range(2)]
    linked = make_photo()
    add_event(linked, types["Cumpleaños"], "Cumpleaños de Maria", [maria])
    wedding = make_photo(types["Boda"], "Boda de Luis y Ana")
    grandma = make_photo(types["Cumpleaños"], "Cumpleaños de la abuela")
    return {
        "maria": maria,
        "luis": luis,
        "ana": ana,
        "rows": rows,
        "linked": linked,
        "wedding": wedding,
        "grandma": grandma,
    }


def test_the_list_and_its_counter(client, admin_user, old_events):
    pending, reviewed = event_people.unlinked_events()
    found = {row.description: (row.photo_count, row.suggested) for row in pending}
    assert found == {
        "Cumpleaños de Maria": (2, True),
        "Boda de Luis y Ana": (1, True),
        "Cumpleaños de la abuela": (1, False),
    }
    assert reviewed == [] and event_people.unlinked_count() == 3
    client.force_login(admin_user)
    assert "3 por enlazar" in client.get(reverse("admin_home")).content.decode()
    html = client.get(reverse("admin_unlinked_events")).content.decode()
    assert "Cumpleaños de la abuela" in html and "Sin sugerencia" in html
    assert "Enlazar todos los sugeridos" in html and "Se cambian 3 fotos" in html


def test_only_administrators(client, alice, old_events):
    client.force_login(alice)
    assert client.get(reverse("admin_unlinked_events")).status_code == 403
    with pytest.raises(PermissionDenied):
        event_people.link(alice, EventType.objects.get(name="Boda"), "Boda de Luis y Ana", [])


def test_linking_an_event_renames_it_and_moves_its_videos(admin_user, types, old_events):
    job = make_job(
        admin_user,
        source_type=VideoJob.SourceType.EVENT,
        event_type=types["Cumpleaños"],
        event_description="Cumpleaños de Maria",
    )
    maria = old_events["maria"]
    linked = event_people.link(admin_user, types["Cumpleaños"], "cumpleaños de maria", [maria])
    assert linked == 2
    for photo in old_events["rows"]:
        assert persons(photo) == [maria]
        assert events(photo) == [(types["Cumpleaños"], "Cumpleaños de María")]
    job.refresh_from_db()
    assert job.event_description == "Cumpleaños de María"
    log = AuditLog.objects.get(action="event.link_protagonists")
    assert log.details["photos"] == 2 and log.details["videos"] == 1
    assert all(p.decided_by == admin_user for p in Proposal.objects.all())


def test_linking_leaves_photos_that_already_had_protagonists(admin_user, types, old_events):
    other = person("Marta")
    event_people.link(admin_user, types["Cumpleaños"], "Cumpleaños de Maria", [other])
    assert persons(old_events["linked"]) == [old_events["maria"]]


def test_link_all_the_suggested(client, admin_user, types, old_events):
    client.force_login(admin_user)
    response = client.post(reverse("admin_unlinked_events"), {"action": "link_all"}, follow=True)
    assert "2 eventos enlazados (3 fotos)." in response.content.decode()
    assert persons(old_events["wedding"]) == [old_events["luis"], old_events["ana"]]
    pending, _ = event_people.unlinked_events()
    assert [row.description for row in pending] == ["Cumpleaños de la abuela"]


def test_link_one_from_the_screen_with_chosen_persons(client, admin_user, types, old_events):
    pepe = person("Pepe")
    client.force_login(admin_user)
    client.post(
        reverse("admin_unlinked_events"),
        {
            "action": "link",
            "event_type": types["Cumpleaños"].pk,
            "d": "Cumpleaños de la abuela",
            "subject1": "Pepe",
            "subject1_id": pepe.pk,
        },
    )
    assert persons(old_events["grandma"]) == [pepe]


def test_leave_it_and_undo(client, admin_user, types, old_events):
    client.force_login(admin_user)
    data = {"event_type": types["Cumpleaños"].pk, "d": "Cumpleaños de la abuela"}
    client.post(reverse("admin_unlinked_events"), {**data, "action": "skip"})
    pending, reviewed = event_people.unlinked_events()
    assert [row.description for row in reviewed] == ["Cumpleaños de la abuela"]
    assert event_people.unlinked_count() == 2
    assert EventLinkSkip.objects.get().created_by == admin_user
    assert "Deshacer" in client.get(reverse("admin_unlinked_events")).content.decode()
    client.post(reverse("admin_unlinked_events"), {**data, "action": "unskip"})
    assert event_people.unlinked_count() == 3
    logs = AuditLog.objects.filter(action="event.link_protagonists_skip")
    assert [log.details["undo"] for log in logs.order_by("pk")] == [False, True]


def test_the_suggestion_skips_vetoed_people_in_the_form(client, types, alice):
    maria = person("María")
    photo = make_photo()
    event = add_event(photo, types["Cumpleaños"], "Cumpleaños de María")
    vetoes.veto(alice, maria)
    client.force_login(alice)
    sheet = page(client, photo).split(f'id="event-sheet-{event.pk}"', 1)[1].split("</dialog>")[0]
    assert 'name="subject1_id"' not in sheet and 'value="María"' not in sheet
    assert PhotoEvent.objects.get().pk == event.pk
    assert photo_events.person_ids(event) == []
