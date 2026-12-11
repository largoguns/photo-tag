"""The eye games (docs/spec/quiz-eyes.md): «¿De quién son estos ojos?» and «De pequeño a
mayor». Strips are made by hand here (their cutting: tests/scanner/test_eye_crops.py)."""

import datetime
import random

import numpy as np
import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from catalog.models import EyeCrop, Face, Person, Photo, Scan
from catalog.services import relationships, vetoes
from gamification.models import QuizAttempt
from gamification.services import quiz
from scanner.services import eye_crops, images

pytestmark = pytest.mark.django_db
Kind = QuizAttempt.Kind

NAMES = [
    "Ana", "Luis", "Carmen", "Pepe", "Lola", "Paco",
    "Rosa", "Juan", "Marta", "Pedro", "Elena", "Jorge",
]  # fmt: skip


def _photo(scan, index, year):
    file_name = f"eyes_{index:03}.jpg"
    images.save_photo(np.full((60, 80, 3), 120, np.uint8), file_name)
    return Photo.objects.create(
        scan=scan,
        file_name=file_name,
        index=index,
        width=80,
        height=60,
        date_value=datetime.date(year, 6, 1),
        date_precision=Photo.DatePrecision.YEAR,
    )


def _strip(face, age, photo):
    key = f"{face.pk}-v{eye_crops.VERSION}-0.jpg"
    path = eye_crops.strip_path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\xd8strip")
    return EyeCrop.objects.create(
        face=face,
        person=face.person,
        box=[[10, 10], [70, 10], [70, 30], [10, 30]],
        image_key=key,
        width_px=300,
        sharpness=100,
        age=age,
        is_child=age is not None and age < eye_crops.CHILD_AGE,
        usable=True,
        version=eye_crops.VERSION,
        image_version=photo.image_version,
    )


def make_people(names, child=(), grown=(), start=0):
    """People born in 1950 + 2·i with a strip of a grown-up (in 1990 + i) and, for those
    in `child`, one of when they were 6; those in `grown` also get the child one, in
    another photo, for «De pequeño a mayor»."""
    scan, _created = Scan.objects.get_or_create(
        sha256="y" * 64, defaults={"reviewed": True, "file_name": "eyes.jpg"}
    )
    people = []
    for offset, name in enumerate(names):
        i = start + offset
        person = Person.objects.create(
            display_name=name,
            birth_date=datetime.date(1950 + 2 * i, 1, 1),
            birth_precision="year",
        )
        old = _photo(scan, 2 * i, 1990 + i)
        face = Face.objects.create(photo=old, x=10, y=10, w=40, h=40, person=person)
        _strip(face, 1990 + i - (1950 + 2 * i), old)
        if name in child or name in grown:
            young = _photo(scan, 2 * i + 1, 1950 + 2 * i + 6)
            face = Face.objects.create(photo=young, x=10, y=10, w=40, h=40, person=person)
            _strip(face, 6, young)
        people.append(person)
    return people


@pytest.fixture
def family(data_dirs, alice):
    """12 people with grown-up eyes, 5 of them also as children: Ana and Luis are
    Carmen's, Pepe's and Lola's parents."""
    people = make_people(NAMES, child=NAMES[:5])
    ana, luis, carmen, pepe, lola, *_rest = people
    for child in (carmen, pepe, lola):
        relationships.add(alice, child, "parent", other=ana)
        relationships.add(alice, child, "parent", other=luis)
    return people


# --- «¿De quién son estos ojos?» ------------------------------------------------------------


def test_eyes_need_eight_people(data_dirs, alice):
    make_people(NAMES[:7])
    info = quiz.availability(Kind.EYES, alice)
    assert not info.ready
    assert str(info.missing) == "Faltan ojos bien visibles: hay 7 personas de 8."
    with pytest.raises(ValidationError):
        quiz.start(alice, Kind.EYES)
    make_people(NAMES[7:8], start=7)
    assert quiz.availability(Kind.EYES, alice).ready
    attempt = quiz.start(alice, Kind.EYES, rng=random.Random(2))
    assert len(attempt.questions) == quiz.QUESTIONS  # some people come back


def test_ten_people_some_children_names_without_faces(family, alice):
    attempt = quiz.start(alice, Kind.EYES, rng=random.Random(1))
    questions = attempt.questions
    assert len(questions) == 10
    names = [q["options"][q["answer"]]["label"] for q in questions]
    assert len(set(names)) == 10
    children = [q for q in questions if q["subtitle"]]
    assert len(children) == 3 and all(q["points"] == 2 for q in children)
    assert all(q["points"] == 1 for q in questions if not q["subtitle"])
    for question in questions:
        labels = [option["label"] for option in question["options"]]
        assert len(labels) == 4 and len(set(labels)) == 4
        assert all(option["avatar"] == "" for option in question["options"])
        crop = EyeCrop.objects.get(pk=question["eye_crop_id"])
        assert crop.person.shown_name == labels[question["answer"]]
        assert question["crops"] == [crop.pk] and question["photo_id"] == crop.face.photo_id


def test_lures_are_close_family_first(family, alice):
    attempt = quiz.start(alice, Kind.EYES, rng=random.Random(3))
    for question in attempt.questions:
        right = question["options"][question["answer"]]["label"]
        if right == "Carmen":  # her parents and siblings are the lures
            wrong = {o["label"] for o in question["options"]} - {right}
            assert wrong <= {"Ana", "Luis", "Pepe", "Lola"}


def test_child_eyes_are_worth_double_and_other_kinds_keep_their_points(family, alice):
    attempt = quiz.start(alice, Kind.EYES, rng=random.Random(1))
    for question in attempt.questions:
        attempt, *_ = quiz.answer(attempt, question["answer"])
    assert attempt.correct == 10
    assert attempt.points == 3 * 2 + 7 * 1


def test_vetoed_people_and_recently_seen_strips_are_left_out(family, alice):
    vetoes.veto(alice, family[2])
    attempt = quiz.start(alice, Kind.EYES, rng=random.Random(1))
    labels = {o["label"] for q in attempt.questions for o in q["options"]}
    assert "Carmen" not in labels

    def left():
        with quiz.hiding(alice):
            return {strip.pk for strip in quiz._eye_strips()}

    # Seen: only the questions reached (an abandoned quiz does not use up the rest).
    first, second = (q["crops"][0] for q in attempt.questions[:2])
    assert first not in left() and second in left()
    for question in attempt.questions:
        attempt, *_ = quiz.answer(attempt, question["answer"])
    seen = {pk for q in attempt.questions for pk in q["crops"]}
    assert not seen & left()
    # After QUIZ_EYES_SEEN_DAYS they come back.
    QuizAttempt.objects.update(created_at=attempt.created_at - datetime.timedelta(days=61))
    assert seen <= left()
    assert quiz.availability(Kind.EYES, alice).have == 11


def test_strip_and_photo_only_for_the_player_and_the_photo_after_answering(
    client, family, alice, bob
):
    attempt = quiz.start(alice, Kind.EYES, rng=random.Random(1))
    client.force_login(alice)
    page = client.get(reverse("quiz_play", args=[attempt.pk])).content.decode()
    question = attempt.questions[0]
    for secret in ("eye_crop_id", "photo_id", '"answer"', f"/photos/{question['photo_id']}/"):
        assert secret not in page
    strip = reverse("quiz_eye_strip", args=[attempt.pk, 0, 0])
    assert strip in page
    assert client.get(strip).status_code == 200
    assert client.get(reverse("quiz_eye_strip", args=[attempt.pk, 1, 0])).status_code == 404
    photo = reverse("quiz_eye_photo", args=[attempt.pk, 0])
    assert client.get(photo).status_code == 403
    assert client.get(reverse("quiz_image", args=[attempt.pk, 0, 5])).status_code == 404
    answered = client.post(
        reverse("quiz_answer", args=[attempt.pk]),
        {"option": question["answer"]},
        HTTP_HX_REQUEST="true",
    ).content.decode()
    assert "¡Correcto!" in answered and photo in answered and "quiz-eyes-open" in answered
    assert client.get(photo).status_code == 200
    client.force_login(bob)
    assert client.get(strip).status_code == 404
    assert client.get(photo).status_code == 404


def test_caption_with_the_name_age_and_year(client, family, alice):
    attempt = quiz.start(alice, Kind.EYES, rng=random.Random(1))
    index = next(i for i, q in enumerate(attempt.questions) if q["subtitle"])
    for question in attempt.questions[:index]:
        attempt, *_ = quiz.answer(attempt, question["answer"])
    client.force_login(alice)
    question = attempt.questions[index]
    answered = client.post(
        reverse("quiz_answer", args=[attempt.pk]), {"option": question["answer"]}
    ).content.decode()
    name = question["options"][question["answer"]]["label"]
    born = Person.objects.get(display_name=name).birth_date.year
    assert f"{name} · Tenía unos 6 años · {born + 6}" in answered
    assert "+2 puntos" in answered


# --- «De pequeño a mayor» --------------------------------------------------------------------


@pytest.fixture
def grown(data_dirs, alice):
    """12 people with eyes as a child (6) and as a grown-up (40 years old or so)."""
    return make_people(NAMES, grown=NAMES)


def test_grown_needs_six_people_with_both_and_says_so(data_dirs, alice):
    make_people(NAMES[:5], grown=NAMES[:5])
    make_people(NAMES[5:9], start=5)  # grown-ups only: they do not count
    info = quiz.availability(Kind.EYES_GROWN, alice)
    assert not info.ready and "fecha de nacimiento" in str(info.missing)
    assert "hay 5 de 6" in str(info.missing)


def test_grown_strips_must_be_ten_years_apart_in_different_photos(data_dirs, alice):
    (ana,) = make_people(["Ana"], grown=["Ana"])
    assert set(quiz._grown_pool()) == {ana.pk}
    EyeCrop.objects.filter(person=ana, is_child=False).update(age=14)
    assert quiz._grown_pool() == {}


def test_five_questions_of_three_pairs_and_a_lure(grown, alice):
    attempt = quiz.start(alice, Kind.EYES_GROWN, rng=random.Random(1))
    assert len(attempt.questions) == quiz.QUESTIONS_GROWN == 5
    people = set()
    for question in attempt.questions:
        assert question["pairs"] and len(question["answer"]) == 3
        assert len(question["options"]) == 4 and len(question["crops"]) == 7
        young = EyeCrop.objects.in_bulk(question["crops"][:3])
        grown_ups = [EyeCrop.objects.get(pk=pk) for pk in question["crops"][3:]]
        for k, right in enumerate(question["answer"]):
            child = young[question["crops"][k]]
            assert child.is_child and grown_ups[right].person_id == child.person_id
            assert grown_ups[right].age - child.age >= 10
        trio = {young[pk].person_id for pk in question["crops"][:3]}
        assert len(trio) == 3
        if len(people) < len(NAMES):  # nobody comes back until all 12 have been
            assert not trio & people
        people |= trio


def test_points_per_pair_and_perfect_only_with_everything(grown, alice):
    attempt = quiz.start(alice, Kind.EYES_GROWN, rng=random.Random(1))
    first = attempt.questions[0]
    one_wrong = [first["answer"][1], first["answer"][0], first["answer"][2]]
    attempt, _q, _c, right = quiz.answer(attempt, one_wrong)
    assert not right and attempt.points == 1 and attempt.correct == 0
    for question in attempt.questions[1:]:
        attempt, *_ = quiz.answer(attempt, question["answer"])
    assert attempt.points == 1 + 4 * 3 and attempt.correct == 4
    # Every child strip was just seen: they come back after QUIZ_EYES_SEEN_DAYS.
    assert not quiz.availability(Kind.EYES_GROWN, alice).ready
    QuizAttempt.objects.update(created_at=attempt.created_at - datetime.timedelta(days=61))
    perfect = quiz.start(alice, Kind.EYES_GROWN, rng=random.Random(5))
    for question in perfect.questions:
        perfect, *_ = quiz.answer(perfect, question["answer"])
    assert perfect.correct == 5 and perfect.points == 15


def test_grown_page_answers_and_names_with_ages(client, grown, alice):
    attempt = quiz.start(alice, Kind.EYES_GROWN, rng=random.Random(1))
    client.force_login(alice)
    page = client.get(reverse("quiz_play", args=[attempt.pk])).content.decode()
    assert "data-eyes-board" in page and page.count('name="match"') == 3
    for name in NAMES:
        assert f">{name}<" not in page
    question = attempt.questions[0]
    response = client.post(
        reverse("quiz_answer", args=[attempt.pk]),
        {"match": [str(v) for v in question["answer"]]},
    ).content.decode()
    assert "quiz-eyes-pair right" in response and "6 años →" in response
    with pytest.raises(ValidationError, match="mirada de mayor"):
        quiz.answer(attempt, [0])


def test_quiz_page_lists_both_eye_games(client, family, alice):
    client.force_login(alice)
    page = client.get(reverse("quiz_home")).content.decode()
    assert "¿De quién son estos ojos?" in page and "De pequeño a mayor" in page
    assert page.index("¿Quién se esconde?") < page.index("¿De quién son estos ojos?")
    assert page.index("De pequeño a mayor") < page.index("Apodos")
