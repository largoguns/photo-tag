"""The «Anécdotas» quiz kind (docs/spec/anecdotes.md)."""

import random

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from catalog.models import AnecdoteGuess, AnecdoteSeen
from catalog.services import anecdotes, vetoes
from gamification.models import Achievement, QuizAttempt, ScoreEvent
from gamification.services import quiz
from tests.conftest import make_user
from tests.gamification.test_quiz import album  # noqa: F401  (fixture)

# The game as it was: with ANECDOTE_GAME on (story mode: test_anecdote_story_mode.py).
pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("anecdote_game")]

Kind = QuizAttempt.Kind
STORY = (
    "Aquel verano se subió al tejado para coger los higos de la vecina y tuvieron que "
    "bajarle los bomberos del pueblo entre aplausos."
)


@pytest.fixture
def stories(album, bob):  # noqa: F811
    """Ten anecdotes by Bob: eight of one protagonist, one of two and one of four."""
    ana, luis, carmen, pepe, lola, paco, rosa, juan, marta, pedro, *_ = album
    groups = [[p] for p in (ana, luis, carmen, pepe, lola, paco, rosa, marta)]
    groups += [[carmen, paco], [ana, luis, pepe, lola]]
    written = []
    for group in groups:
        values = anecdotes.clean([p.pk for p in group], f"{group[0].display_name}. {STORY}")
        written.append(anecdotes.create(bob, **values))
    return written


def test_needs_ten_playable_anecdotes(album, alice, bob, settings):  # noqa: F811
    info = quiz.availability(Kind.ANECDOTES, alice)
    assert not info.ready and "hay 0 de 10" in str(info.missing)
    assert "¿Cuentas una?" in str(info.missing)
    values = anecdotes.clean([album[0].pk], STORY)
    anecdotes.create(bob, **values)
    assert quiz.availability(Kind.ANECDOTES, alice).have == 1
    assert quiz.availability(Kind.ANECDOTES, bob).have == 0  # never their own
    settings.QUIZ_ANECDOTES_MIN = 1
    assert quiz.availability(Kind.ANECDOTES, alice).ready


def test_questions_hide_the_names_and_never_send_the_anecdote_id(stories, alice):
    attempt = quiz.start(alice, Kind.ANECDOTES, rng=random.Random(2))
    assert len(attempt.questions) == 10
    for question in attempt.questions:
        public = quiz.public_question(question)
        assert "anecdote_id" not in public and "answer" not in public
        assert public["story"].startswith("███. ")


def test_one_or_several_protagonists(stories, alice):
    attempt = quiz.start(alice, Kind.ANECDOTES, rng=random.Random(3))
    by_size = {len(q["options"]): q for q in attempt.questions}
    single = by_size[4]
    assert isinstance(single["answer"], int) and "choose" not in single
    assert single["text"] == "¿De quién es esta anécdota?"
    two = by_size[6]
    assert two["choose"] == 2 and two["text"] == "¿Quiénes son? Elige 2"
    assert len(two["answer"]) == 2 and two["answer"] == sorted(two["answer"])
    four = by_size[8]
    assert four["choose"] == 4
    for question in attempt.questions:
        labels = [option["label"] for option in question["options"]]
        assert len(set(labels)) == len(labels)  # never namesakes


def test_a_multiple_answer_must_be_exact(stories, alice):
    attempt = quiz.start(alice, Kind.ANECDOTES, rng=random.Random(4))
    index = next(i for i, q in enumerate(attempt.questions) if q.get("choose") == 2)
    for _ in range(index):
        attempt, *_rest = quiz.answer(attempt, attempt.questions[len(attempt.answers)]["answer"])
    question = attempt.questions[index]
    with pytest.raises(ValidationError):
        quiz.answer(attempt, question["answer"][:1])  # only one of two
    wrong = next(i for i in range(6) if i not in question["answer"])
    attempt, _q, chosen, right = quiz.answer(attempt, [question["answer"][1], wrong])
    assert not right and chosen == sorted([question["answer"][1], wrong])


def test_wrong_options_come_from_the_family_first(stories, alice):
    """Carmen's anecdote: her siblings (Pepe, Lola), partner (Paco) or children first."""
    album_names = {"Pepe", "Lola", "Paco", "Rosa", "Juan", "Ana", "Luis"}
    attempt = quiz.start(alice, Kind.ANECDOTES, rng=random.Random(5))
    carmen = next(
        q
        for q in attempt.questions
        if isinstance(q["answer"], int) and q["options"][q["answer"]]["label"] == "Carmen"
    )
    wrong = {o["label"] for i, o in enumerate(carmen["options"]) if i != carmen["answer"]}
    assert wrong <= album_names


def test_answering_reveals_records_and_gives_the_author_a_point(client, stories, alice, bob):
    client.force_login(alice)
    client.post(reverse("quiz_start"), {"kind": Kind.ANECDOTES})
    attempt = QuizAttempt.objects.get(user=alice)
    question = attempt.questions[0]
    client.get(reverse("quiz_play", args=[attempt.pk]))
    data = (
        {"pick_sent": "1", "pick": question["answer"]}
        if question.get("choose")
        else {"option": question["answer"]}
    )
    html = client.post(reverse("quiz_answer", args=[attempt.pk]), data).content.decode()
    assert "¡Correcto!" in html
    anecdote = next(a for a in stories if a.pk == question["anecdote_id"])
    assert anecdote.text in html  # the whole anecdote, names included
    assert AnecdoteSeen.objects.get(user=alice, anecdote=anecdote).solved
    assert AnecdoteGuess.objects.filter(user=alice, anecdote=anecdote).exists()
    assert ScoreEvent.objects.filter(user=bob, reason="anecdote_guessed").count() == 1


def test_the_page_choose_form(client, stories, alice):
    client.force_login(alice)
    attempt = quiz.start(alice, Kind.ANECDOTES, rng=random.Random(6))
    index = next(i for i, q in enumerate(attempt.questions) if q.get("choose"))
    attempt.questions = [attempt.questions[index]]
    attempt.save()
    html = client.get(reverse("quiz_play", args=[attempt.pk])).content.decode()
    assert 'data-quiz-choose="' in html and 'name="pick"' in html
    response = client.post(
        reverse("quiz_answer", args=[attempt.pk]), {"pick_sent": "1"}, follow=True
    )
    assert "Elige" in response.content.decode()  # nothing chosen: asked again


def test_guess_one_from_the_page_without_points(client, stories, alice):
    client.force_login(alice)
    anecdote = stories[0]
    response = client.post(reverse("anecdote_guess", args=[anecdote.pk]))
    attempt = QuizAttempt.objects.get(user=alice)
    assert response.url == reverse("quiz_play", args=[attempt.pk])
    assert len(attempt.questions) == 1 and not attempt.scored
    question = attempt.questions[0]
    quiz.answer(attempt, question["answer"])
    attempt.refresh_from_db()
    assert attempt.is_finished
    html = client.get(reverse("quiz_play", args=[attempt.pk])).content.decode()
    assert "Volver a las anécdotas" in html


def test_cannot_guess_their_own_one(stories, bob):
    with pytest.raises(ValidationError):
        quiz.start_single(bob, stories[0])


def test_vetoed_protagonists_leave_the_quiz(stories, alice, album):  # noqa: F811
    vetoes.veto(alice, album[0])  # Ana: in two anecdotes
    alice.refresh_from_db()
    assert quiz.availability(Kind.ANECDOTES, alice).have == 8


def test_perfect_quizzes_unlock_the_confidant(stories, alice, settings):
    settings.QUIZ_ANECDOTES_MIN = 10
    for seed in range(3):  # every anecdote comes again: the ones seen longest ago first
        attempt = quiz.start(alice, Kind.ANECDOTES, rng=random.Random(seed))
        for question in attempt.questions:
            attempt, *_ = quiz.answer(attempt, question["answer"])
        assert attempt.correct == 10
    assert Achievement.objects.filter(user=alice, code="quiz_anecdotes").exists()


def test_a_reported_anecdote_leaves_the_quiz_until_decided(stories, alice, bob):
    anecdotes.report(make_user("carol3"), stories[0], "No es así")
    assert quiz.availability(Kind.ANECDOTES, alice).have == 9
    anecdotes.keep(bob, stories[0])
    assert quiz.availability(Kind.ANECDOTES, alice).have == 10
