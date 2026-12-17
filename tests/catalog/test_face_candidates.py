"""«Puede que aparezca en»: only real faces, a robust score, the best person by a margin,
no junk and «No es <persona>» (fix-face-candidates-quality.md)."""

import re
from io import StringIO

import numpy as np
import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils import translation

from catalog.models import Face, FaceCandidateSkip, Person, Proposal
from catalog.services import face_quality, similarity, voting
from tests.catalog.test_similarity import make_face, make_photo, unit

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


def faces_of(person, *vectors, prefix="r"):
    """Accepted faces of `person`, one photo each."""
    return [
        make_face(make_photo(f"{prefix}{person.pk}-{index}"), vector, person)
        for index, vector in enumerate(vectors)
    ]


def candidates(person):
    return [candidate.face.pk for candidate in similarity.candidate_faces_for_person(person)]


@pytest.fixture
def adrian(db):
    person = Person.objects.create(display_name="Adrián")
    faces_of(person, unit(1, 0), unit(1, 0.05), unit(1, -0.05), prefix="a")
    return person


@pytest.fixture
def blanca(db):
    person = Person.objects.create(display_name="Blanca")
    faces_of(person, unit(0, 1), unit(0.05, 1), unit(-0.05, 1), prefix="b")
    return person


# --- What counts as a face -----------------------------------------------------------------


def test_ignored_faces_are_not_unknown(db):
    shown = make_face(make_photo("u1"), unit(1, 0))
    ignored = make_face(make_photo("u2"), unit(1, 0), ignored=True)

    pks = set(similarity._unknown_faces().values_list("pk", flat=True))

    assert shown.pk in pks and ignored.pk not in pks


@pytest.mark.parametrize(
    ("extra", "usable"),
    [
        ({"score": 0.95}, True),
        ({"score": None}, True),  # a box drawn by hand
        ({"score": 0.6}, False),  # the detector was not sure
        ({"w": 30, "h": 60}, False),  # too small
        ({"sharpness": 5.0}, False),  # blurred (limit 20 below)
        ({"sharpness": 50.0}, True),
        ({"landmarks": [[200, 30], [230, 30], [0, 0], [0, 0], [0, 0]]}, False),  # eyes outside
        ({"landmarks": [[20, 30], [24, 30], [0, 0], [0, 0], [0, 0]]}, False),  # a profile
        ({"landmarks": [[20, 30], [45, 30], [0, 0], [0, 0], [0, 0]]}, True),
        ({"landmarks": []}, True),  # points unknown
    ],
)
def test_the_quality_gate(settings, extra, usable):
    settings.FACE_CANDIDATE_MIN_SHARPNESS = 20.0
    values = {"photo": make_photo("g"), "x": 10, "y": 10, "w": 50, "h": 50, "embedding": unit(1)}
    face = Face.objects.create(**{**values, **extra})

    assert face_quality.is_usable(face) is usable
    in_query = Face.objects.filter(pk=face.pk).filter(face_quality.usable_q()).exists()
    assert in_query is (usable or "landmarks" in extra)  # the points are checked in Python


def test_the_measured_sharpness_is_used_when_the_setting_is_empty(settings):
    from catalog.models import CatalogSettings

    settings.FACE_CANDIDATE_MIN_SHARPNESS = None
    assert face_quality.min_sharpness() is None
    CatalogSettings.objects.update_or_create(pk=1, defaults={"face_candidate_min_sharpness": 12.5})
    assert face_quality.min_sharpness() == 12.5


# --- The score ------------------------------------------------------------------------------


def test_one_bad_reference_no_longer_drags_junk_in(adrian):
    faces_of(adrian, unit(0, 0, 1), prefix="bad")  # a poor reference: really a texture
    junk = make_face(make_photo("j"), unit(0, 0, 1))

    assert junk.pk not in candidates(adrian)  # the max would be 1.0; the top-3 mean is not
    near = make_face(make_photo("n"), unit(1, 0.02))
    assert near.pk in candidates(adrian)


def test_the_margin_between_the_best_two_people():
    params = similarity.Params(threshold=0.45, margin=0.05, top_k=3)
    close = np.array([[0.52, 0.50]], dtype=np.float32)
    clear = np.array([[0.60, 0.50]], dtype=np.float32)

    assert similarity.assign(close, [1, 2], params, {1, 2})[0] == {}
    found, _junk = similarity.assign(clear, [1, 2], params, {1, 2})
    assert found == {0: (1, pytest.approx(0.60))}


def test_the_junk_rule_is_off_by_default():
    # It dropped 46 % of the real faces on the family's photos (everyone looks a bit alike).
    assert similarity.Params().junk_people == 0
    scores = np.array([[0.70, 0.40, 0.39, 0.10]], dtype=np.float32)
    found, junk = similarity.assign(scores, [1, 2, 3, 4], similarity.Params(margin=0.0), {1})
    assert junk == set() and found == {0: (1, pytest.approx(0.70))}


def test_a_face_like_three_people_is_junk_when_the_rule_is_on(settings):
    settings.FACE_MATCH_THRESHOLD = 0.363
    params = similarity.Params(threshold=0.45, margin=0.0, top_k=3, junk_people=3)
    scores = np.array([[0.70, 0.40, 0.39, 0.10], [0.70, 0.20, 0.10, 0.10]], dtype=np.float32)

    found, junk = similarity.assign(scores, [1, 2, 3, 4], params, {1, 2, 3, 4})

    assert junk == {0} and found == {1: (1, pytest.approx(0.70))}


def test_only_the_best_person_gets_the_face(adrian, blanca):
    mostly_blanca = make_face(make_photo("mb"), unit(0.3, 1))

    assert mostly_blanca.pk in candidates(blanca)
    assert mostly_blanca.pk not in candidates(adrian)


def test_a_person_with_one_usable_reference_has_no_candidates(db):
    lone = Person.objects.create(display_name="Solo")
    faces_of(lone, unit(1, 0), prefix="s")
    faces_of(lone, unit(1, 0.01), prefix="small")
    Face.objects.filter(person=lone, photo__file_name__startswith="small").update(w=20, h=20)
    make_face(make_photo("q"), unit(1, 0))

    assert candidates(lone) == []


def test_a_face_being_named_for_someone_is_not_offered_to_others(adrian, blanca, alice):
    face = make_face(make_photo("named"), unit(1, 0.01))
    assert face.pk in candidates(adrian)

    voting.create_proposal(alice, face.photo, Proposal.Kind.FACE_IDENTITY, face=face, person=blanca)

    assert face.pk not in candidates(adrian)


# --- «No es <persona>» ----------------------------------------------------------------------


def test_no_es_hides_it_for_everyone_and_only_for_that_person(client, adrian, blanca, alice, bob):
    face = make_face(make_photo("x"), unit(1, 0.01))
    other = make_face(make_photo("y"), unit(0.01, 1))
    client.force_login(alice)
    url = reverse("face_candidate_skip", args=[adrian.pk, face.pk])

    response = client.post(url, HTTP_HX_REQUEST="true")

    assert response.status_code == 200 and response.content == b""
    assert FaceCandidateSkip.objects.filter(person=adrian, face=face, user=alice).exists()
    assert face.pk not in candidates(adrian)  # for anyone: skips are shared
    # A pair dismissed for Adrián does not stop the face that is Blanca's.
    client.post(reverse("face_candidate_skip", args=[adrian.pk, other.pk]))
    assert other.pk in candidates(blanca)
    client.force_login(bob)
    assert (
        "No es Adrián"
        not in client.get(reverse("person_detail", args=[adrian.pk])).content.decode()
    )


def test_the_person_page_offers_no_es_and_admins_can_undo(client, adrian, admin_user, alice):
    face = make_face(make_photo("x"), unit(1, 0.01))
    client.force_login(alice)
    page = client.get(reverse("person_detail", args=[adrian.pk])).content.decode()
    assert 'aria-label="No es Adrián"' in page
    assert reverse("face_candidate_skip", args=[adrian.pk, face.pk]) in page
    client.post(reverse("face_candidate_skip", args=[adrian.pk, face.pk]))
    undo = reverse("face_candidate_unskip", args=[adrian.pk, face.pk])

    assert client.post(undo).status_code in (302, 403)  # collaborators cannot undo
    assert FaceCandidateSkip.objects.exists()
    client.force_login(admin_user)
    page = client.get(reverse("person_detail", args=[adrian.pk])).content.decode()
    assert "Caras descartadas como Adrián" in page and undo in page
    client.post(undo)
    assert not FaceCandidateSkip.objects.exists()
    assert face.pk in candidates(adrian)


def test_the_photo_page_does_not_suggest_a_dismissed_person(adrian, alice):
    face = make_face(make_photo("x"), unit(1, 0.01))
    assert [s.person for s in similarity.suggestions_for_face(face)] == [adrian]

    FaceCandidateSkip.objects.create(person=adrian, face=face, user=alice)

    assert similarity.suggestions_for_face(face) == []


def test_muy_probable_only_for_the_first_and_with_a_margin(adrian, blanca):
    clear = make_face(make_photo("c"), unit(1, 0.05))
    between = make_face(make_photo("b"), unit(1, 1))  # as much Adrián as Blanca

    first, *rest = similarity.suggestions_for_face(clear)
    assert first.person == adrian and first.strong and not any(s.strong for s in rest)
    assert not any(s.strong for s in similarity.suggestions_for_face(between))


# --- The evaluation -------------------------------------------------------------------------


def test_the_eval_command_prints_the_breakdown_the_baseline_and_the_grid(adrian, blanca, settings):
    faces_of(adrian, unit(1, 0.1), unit(1, -0.1), prefix="a2")
    junk = make_face(make_photo("j"), unit(0.5, 0.5, 1))
    Face.objects.filter(pk=junk.pk).update(status=Face.Status.REJECTED)
    Face.objects.filter(person=adrian).update(sharpness=40.0)
    out = StringIO()

    call_command("face_candidates_eval", "--write-sharpness", stdout=out)

    text = out.getvalue()
    assert "FACE_CANDIDATE_MIN_SHARPNESS (measured): 40.0" in text
    # Where the 8 known faces go, all of them counted once.
    reasons = re.findall(r"^\s+(\d+)\s+[\d.]+%  (.+)$", text, re.M)
    assert {why for _count, why in reasons} >= {"offered to its person", "below the threshold"}
    assert (
        sum(int(count) for count, _why in reasons)
        == Face.objects.filter(person__isnull=False).count()
    )
    assert "baseline" in text and "prec@12" in text
    assert text.count(" off ") >= 1 and "0.45×5" in text  # the junk rules of the grid
    assert "Best recall at ≥95% precision:" in text
