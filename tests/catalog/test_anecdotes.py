"""Anecdotes (docs/spec/anecdotes.md): writing, hiding the names, who sees what, points,
reports, taking one out of the quiz, the pages and the grouped notification."""

import datetime

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role
from catalog.models import (
    Anecdote,
    AnecdoteReport,
    AnecdoteSeen,
    Face,
    Person,
    PersonNickname,
    Photo,
    Scan,
)
from catalog.services import anecdotes, vetoes
from catalog.services.names import name_key
from gamification.models import Achievement, ScoreEvent
from tests.conftest import make_user

pytestmark = pytest.mark.django_db

STORY = (
    "En la boda de la prima se quedó encerrada en el baño durante una hora y nadie la oía "
    "porque la orquesta tocaba pasodobles sin parar."
)


@pytest.fixture
def family(db):
    pepa = Person.objects.create(display_name="Josefa García López", honorific="Tita")
    PersonNickname.objects.create(person=pepa, text="Pepa", text_key=name_key("Pepa"))
    PersonNickname.objects.create(
        person=pepa, text="la Pepi de Sevilla", text_key=name_key("la Pepi de Sevilla")
    )
    rosa = Person.objects.create(display_name="Rosa Martín")
    luis = Person.objects.create(display_name="Luis Pérez")
    return pepa, rosa, luis


def write(user, protagonists, text=STORY, **extra):
    values = anecdotes.clean([p.pk for p in protagonists], text, **extra)
    return anecdotes.create(user, **values)


# ---------------------------------------------------------------------------
# Hiding the names
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Josefa García López bailó", "███ bailó"),
        ("La Tita Josefa García López bailó", "La ███ bailó"),
        ("josefa garcia se perdió", "███ ███ se perdió"),  # no accents, no case
        ("La Pepa llegó tarde", "La ███ llegó tarde"),
        ("Lo contó la Pepi de Sevilla", "Lo contó ███"),  # nickname of several words
        ("El primo García no vino", "El primo ███ no vino"),  # every word of the name
        ("Pepita no es Pepa", "Pepita no es ███"),  # whole words only
        ("Luis Pérez la llevó en coche", "Luis Pérez la llevó en coche"),  # not a protagonist
    ],
)
def test_names_are_hidden(family, text, expected):
    pepa, rosa, luis = family
    assert anecdotes.mask(text, [pepa]) == expected


def test_common_words_only_with_a_capital_initial(family):
    pepa, rosa, luis = family
    assert anecdotes.mask("Rosa le regaló una rosa", [rosa]) == "███ le regaló una rosa"
    assert anecdotes.mask("Martín y una rosa", [rosa]) == "███ y una rosa"


def test_several_protagonists(family):
    pepa, rosa, luis = family
    assert anecdotes.mask("Pepa y Luis se perdieron", [pepa, luis]) == "███ y ███ se perdieron"


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


def test_limits_of_protagonists_and_length(family):
    pepa, rosa, luis = family
    with pytest.raises(ValidationError) as error:
        anecdotes.clean([], STORY)
    assert "protagonists" in error.value.message_dict
    # No maximum of protagonists.
    six = [Person.objects.create(display_name=f"P{i}") for i in range(6)]
    assert len(anecdotes.clean([p.pk for p in six], STORY)["protagonists"]) == 6
    with pytest.raises(ValidationError) as error:
        anecdotes.clean([pepa.pk], "Muy corta")
    assert "text" in error.value.message_dict
    with pytest.raises(ValidationError):
        anecdotes.clean([pepa.pk], "x" * 1501)


def test_era_told_by_and_photo(family, alice):
    pepa, rosa, luis = family
    anecdote = write(alice, [pepa], era_year="1987", era_precision="decade", told_by_id=rosa.pk)
    assert anecdote.era_year == 1980 and anecdote.era_label == "Años 80"
    assert anecdote.told_by == rosa
    assert write(alice, [pepa], era_year="1988").era_label == "Hacia 1988"
    with pytest.raises(ValidationError):
        anecdotes.clean([pepa.pk], STORY, era_year="1500")


def test_merged_and_provisional_persons(family):
    pepa, rosa, luis = family
    old = Person.objects.create(display_name="Pepa vieja", merged_into=pepa)
    ghost = Person.objects.create(display_name="Nadie", is_provisional=True)
    assert anecdotes.clean([old.pk, ghost.pk, pepa.pk], STORY)["protagonists"] == [pepa]


def test_only_the_author_or_an_administrator_edits_and_deletes(family, alice, bob):
    pepa, rosa, luis = family
    anecdote = write(alice, [pepa])
    values = anecdotes.clean([rosa.pk], STORY)
    with pytest.raises(PermissionDenied):
        anecdotes.edit(bob, anecdote, **values)
    with pytest.raises(PermissionDenied):
        anecdotes.delete(bob, anecdote)
    anecdotes.edit(make_user("boss", Role.ADMIN), anecdote, **values)
    assert list(anecdote.protagonists.all()) == [rosa]
    anecdotes.delete(alice, anecdote)
    assert not Anecdote.objects.exists()


# ---------------------------------------------------------------------------
# Points and badges
# ---------------------------------------------------------------------------


def test_points_for_writing_three_a_day_and_taken_back(family, alice):
    pepa, rosa, luis = family
    written = [write(alice, [pepa]) for _ in range(4)]
    events = ScoreEvent.objects.filter(user=alice, reason="anecdote")
    assert events.count() == 3 and set(events.values_list("points", flat=True)) == {10}
    short = write(alice, [pepa], text="Una anécdota corta de más de cuarenta letras, ¿eh?")
    assert not events.filter(ref_id=str(short.pk)).exists()  # under 100 characters
    anecdotes.delete(alice, written[0])
    assert events.count() == 2


def test_the_author_gets_a_point_per_guess_five_at_most(family, alice):
    pepa, rosa, luis = family
    anecdote = write(alice, [pepa])
    for index in range(7):
        anecdotes.answered(make_user(f"g{index}"), anecdote, right=True)
    anecdotes.answered(make_user("wrong"), anecdote, right=False)
    assert ScoreEvent.objects.filter(user=alice, reason="anecdote_guessed").count() == 5


def test_storyteller_badge(family, alice, monkeypatch):
    pepa, rosa, luis = family
    monkeypatch.setattr(anecdotes, "POINTS_PER_DAY", 99)
    for _ in range(10):
        write(alice, [pepa])
    assert Achievement.objects.filter(user=alice, code="anecdote_teller").exists()


# ---------------------------------------------------------------------------
# Who plays what
# ---------------------------------------------------------------------------


def test_playable_excludes_own_hidden_vetoed_and_reported(family, alice, bob):
    pepa, rosa, luis = family
    own = write(bob, [pepa])
    hidden = write(alice, [pepa])
    hidden.hidden_from_quiz = True
    hidden.save()
    vetoed = write(alice, [luis])
    vetoes.veto(bob, luis)
    reported = write(alice, [rosa])
    anecdotes.report(make_user("carol2"), reported, "No era Rosa")
    fine = write(alice, [rosa, pepa])
    bob.refresh_from_db()
    playable = list(anecdotes.playable_for(bob))
    assert playable == [fine]
    assert own not in playable and vetoed not in playable


def test_unseen_first_and_the_person_page_hides_them_a_while(family, alice, bob):
    pepa, rosa, luis = family
    first, second, third = (write(alice, [p]) for p in family)
    anecdotes.mark_seen(bob, [first], AnecdoteSeen.Source.QUIZ)
    assert list(anecdotes.playable_for(bob)) == [second, third, first]
    anecdotes.mark_seen(bob, [second], AnecdoteSeen.Source.PERSON)
    assert second not in anecdotes.playable_for(bob)
    AnecdoteSeen.objects.filter(anecdote=second).update(
        seen_at=timezone.now() - datetime.timedelta(days=31)
    )
    assert second in anecdotes.playable_for(bob)


def test_a_protagonist_can_play_their_own_anecdote(family, alice, bob):
    pepa, rosa, luis = family
    pepa.user = bob
    pepa.save()
    anecdote = write(alice, [pepa])
    assert anecdote in anecdotes.playable_for(bob)


# ---------------------------------------------------------------------------
# Reports and privacy
# ---------------------------------------------------------------------------


def test_reports_author_decides_or_an_administrator_after_14_days(family, alice, bob):
    pepa, rosa, luis = family
    anecdote = write(alice, [pepa])
    with pytest.raises(ValidationError):
        anecdotes.report(alice, anecdote, "Es mía")  # the author just edits it
    anecdotes.report(bob, anecdote, "Era Rosa")
    anecdotes.report(bob, anecdote, "Era Rosa")  # one open report per user
    assert anecdotes.open_reports(anecdote).count() == 1
    assert not anecdotes.for_administrators().exists()
    AnecdoteReport.objects.update(created_at=timezone.now() - datetime.timedelta(days=15))
    assert list(anecdotes.for_administrators()) == [anecdote]
    with pytest.raises(PermissionDenied):
        anecdotes.keep(bob, anecdote)
    anecdotes.correct(make_user("boss", Role.ADMIN), anecdote, [rosa.pk])
    assert list(anecdote.protagonists.all()) == [rosa]
    assert AnecdoteReport.objects.get().status == AnecdoteReport.Status.RESOLVED


def test_keeping_the_protagonists_dismisses_the_reports(family, alice, bob):
    pepa, rosa, luis = family
    anecdote = write(alice, [pepa])
    anecdotes.report(bob, anecdote, "Era Rosa")
    anecdotes.keep(alice, anecdote)
    assert AnecdoteReport.objects.get().status == AnecdoteReport.Status.DISMISSED
    assert anecdote in anecdotes.playable_for(bob)


def test_a_protagonist_takes_it_out_of_the_quiz(family, alice, bob):
    pepa, rosa, luis = family
    anecdote = write(alice, [pepa])
    with pytest.raises(PermissionDenied):
        anecdotes.hide_from_quiz(bob, anecdote)
    pepa.user = bob
    pepa.save()
    bob.refresh_from_db()
    anecdotes.hide_from_quiz(bob, anecdote)
    anecdote.refresh_from_db()
    assert anecdote.hidden_from_quiz
    assert anecdote not in anecdotes.playable_for(make_user("other"))


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------


def test_the_page_never_spoils_the_game(client, family, alice, bob):
    pepa, rosa, luis = family
    own = write(bob, [luis], text="Luis Pérez " + STORY)
    other = write(alice, [pepa], text="La Pepa " + STORY)
    client.force_login(bob)
    html = client.get(reverse("anecdote_list")).content.decode()
    assert "Luis Pérez " in html  # their own one, complete
    assert "La ███" in html and "La Pepa" not in html
    assert reverse("anecdote_guess", args=[other.pk]) in html
    # «Ver sin jugar» reveals it from then on.
    client.post(reverse("anecdote_reveal", args=[other.pk]))
    assert "La Pepa" in client.get(reverse("anecdote_list")).content.decode()
    # Filtering by person only with what is already complete.
    html = client.get(reverse("anecdote_list") + f"?person={pepa.pk}").content.decode()
    assert f'id="anecdote-{other.pk}"' in html and f'id="anecdote-{own.pk}"' not in html


def test_the_person_page_shows_them_complete_and_counts_them_seen(client, family, alice, bob):
    pepa, rosa, luis = family
    anecdote = write(alice, [pepa], text="La Pepa " + STORY)
    client.force_login(bob)
    html = client.get(reverse("person_detail", args=[pepa.pk])).content.decode()
    assert "La Pepa" in html and 'id="anecdote-sheet"' in html
    seen = AnecdoteSeen.objects.get(user=bob, anecdote=anecdote)
    assert seen.source == AnecdoteSeen.Source.PERSON
    assert anecdote not in anecdotes.playable_for(bob)


def test_write_preview_and_publish(client, family, alice):
    pepa, rosa, luis = family
    client.force_login(alice)
    form = client.get(reverse("anecdote_form") + f"?person={pepa.pk}").content.decode()
    assert f'name="persons" value="{pepa.pk}"' in form
    data = {"persons": [pepa.pk], "text": "La Pepa " + STORY, "teller": "me"}
    preview = client.post(reverse("anecdote_save"), data).content.decode()
    assert "La ███" in preview and not Anecdote.objects.exists()
    edit = client.post(reverse("anecdote_save"), {**data, "action": "edit"}).content.decode()
    assert "Ver cómo queda" in edit
    response = client.post(reverse("anecdote_save"), {**data, "confirm": "1"})
    anecdote = Anecdote.objects.get()
    assert response.status_code == 204
    assert response["HX-Redirect"].endswith(f"#anecdote-{anecdote.pk}")
    assert anecdote.author == alice


def test_form_errors_come_back_in_the_form(client, family, alice):
    pepa, rosa, luis = family
    client.force_login(alice)
    html = client.post(reverse("anecdote_save"), {"text": "corta", "teller": "me"}).content
    assert "Elige al menos un protagonista." in html.decode()
    html = client.post(
        reverse("anecdote_save"), {"persons": [pepa.pk], "text": STORY, "teller": "person"}
    ).content.decode()
    assert "Elige quién la cuenta." in html


def test_photos_of_the_protagonists(client, family, alice, data_dirs):
    pepa, rosa, luis = family
    scan = Scan.objects.create(reviewed=True, sha256="z" * 64, file_name="z.jpg")
    hers = Photo.objects.create(scan=scan, file_name="z0.jpg", index=0, width=80, height=60)
    other = Photo.objects.create(scan=scan, file_name="z1.jpg", index=1, width=80, height=60)
    Face.objects.create(photo=hers, x=1, y=1, w=10, h=10, person=pepa)
    client.force_login(alice)
    html = client.get(reverse("anecdote_photos") + f"?persons={pepa.pk}").content.decode()
    assert f'value="{hers.pk}"' in html and f'value="{other.pk}"' not in html
    from_photo = client.get(reverse("anecdote_form") + f"?photo={hers.pk}").content.decode()
    assert f'name="persons" value="{pepa.pk}"' in from_photo


def test_administration_lists_the_late_reports(client, family, alice, bob):
    pepa, rosa, luis = family
    anecdote = write(alice, [pepa])
    anecdotes.report(bob, anecdote, "Era Rosa")
    AnecdoteReport.objects.update(created_at=timezone.now() - datetime.timedelta(days=15))
    admin = make_user("boss", Role.ADMIN)
    client.force_login(admin)
    assert "1 por decidir" in client.get(reverse("admin_home")).content.decode()
    html = client.get(reverse("admin_anecdotes")).content.decode()
    assert "Era Rosa" in html
    client.post(reverse("anecdote_keep", args=[anecdote.pk]))
    assert not anecdotes.for_administrators().exists()


# ---------------------------------------------------------------------------
# Grouped notification
# ---------------------------------------------------------------------------


def test_new_anecdotes_notification_never_names_anyone(family, alice, bob):
    from notifications.models import NotificationSettings
    from notifications.services import digest

    pepa, rosa, luis = family
    prefs = NotificationSettings.for_user(bob)
    prefs.anecdotes_sent_at = timezone.now() - datetime.timedelta(hours=1)
    prefs.save()
    write(alice, [pepa])
    write(alice, [rosa, luis])
    write(bob, [luis])  # their own one: not for them
    found = [d for d in digest.collect(bob, prefs) if d.kind == "anecdotes"]
    assert len(found) == 1 and found[0].counts == {"anecdotes": 2}
    payload = found[0].payload()
    assert payload["body"] == "Hay 2 anécdotas nuevas para adivinar"
    assert payload["url"] == reverse("quiz_home")
    assert "Pepa" not in str(payload) and "Rosa" not in str(payload)


def test_five_protagonists_play_with_four_wrong_options(alice):
    import random

    from gamification.services import quiz

    people = [Person.objects.create(display_name=f"Persona {i}") for i in range(12)]
    anecdote = write(alice, people[:5])
    question = quiz._anecdote_question(anecdote, random.Random(3), quiz._AnecdoteContext())
    assert question["choose"] == 5
    assert len(question["options"]) == 9
    assert question["text"] == "¿Quiénes son? Elige 5"
