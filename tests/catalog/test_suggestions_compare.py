"""Faces in the person suggestions and comparing a suggestion side by side
(suggestions-faces-withdraw-compare.md, 1 and 3)."""

import datetime
import re

import numpy as np
import pytest
from django.urls import reverse

from catalog import presenters
from catalog.models import (
    Face,
    Location,
    Person,
    Photo,
    Proposal,
    Scan,
)
from catalog.services import similarity, vetoes
from tests.helpers import add_event

pytestmark = pytest.mark.django_db
Kind = Proposal.Kind


def unit(*components):
    vector = np.zeros(128, dtype=np.float32)
    vector[: len(components)] = components
    return (vector / np.linalg.norm(vector)).tobytes()


def make_photo(name, **fields):
    scan = Scan.objects.create(reviewed=True, sha256=name.ljust(64, "0"), file_name=f"{name}.jpg")
    return Photo.objects.create(
        scan=scan, file_name=f"{name}.jpg", index=0, width=800, height=600, **fields
    )


def make_face(photo, embedding=None, person=None, **extra):
    return Face.objects.create(
        photo=photo, x=10, y=10, w=50, h=50, embedding=embedding, person=person, **extra
    )


@pytest.fixture
def people(db):
    carmen = Person.objects.create(display_name="Abuela Carmen")
    paco = Person.objects.create(display_name="Tío Paco")
    first = make_face(make_photo("ref1"), unit(1, 0), carmen)
    second = make_face(make_photo("ref2"), unit(0.9, 0.1), carmen)
    make_face(make_photo("ref3"), unit(0, 1), paco)
    return carmen, paco, first, second


# --- 1. The face in the person suggestions ----------------------------------------------


def test_each_suggestion_carries_the_best_matching_face_of_its_person(people):
    carmen, paco, first, second = people

    near_first = similarity.suggestions_for_face(make_face(make_photo("q1"), unit(1, 0)))
    near_second = similarity.suggestions_for_face(make_face(make_photo("q2"), unit(0.9, 0.1)))
    both = similarity.suggestions_for_face(make_face(make_photo("q3"), unit(1, 1)))

    assert [(s.person, s.face_id) for s in near_first] == [(carmen, first.pk)]
    assert [(s.person, s.face_id) for s in near_second] == [(carmen, second.pk)]
    by_person = {s.person: s.face_id for s in both}
    assert by_person[paco] == Face.objects.get(person=paco).pk
    assert by_person[carmen] in (first.pk, second.pk)


def test_without_an_indexed_face_the_suggestion_shows_the_avatar_or_nothing(people, alice):
    carmen, paco, first, _second = people
    pet_like = Person.objects.create(display_name="Sin caras")
    unindexed = make_face(make_photo("plain"), None, carmen)  # no embedding: not in the index
    Person.objects.filter(pk=carmen.pk).update(avatar_face=unindexed)
    carmen.refresh_from_db()
    suggestions = [
        similarity.Suggestion(person=carmen, score=0.9),
        similarity.Suggestion(person=pet_like, score=0.9),
    ]

    presenters.suggestion_faces(suggestions, alice)

    assert suggestions[0].face_id == unindexed.pk
    assert suggestions[1].face_id is None


def test_a_face_the_user_must_not_see_is_never_shown(people, alice, bob):
    carmen, paco, first, second = people
    Person.objects.filter(pk=carmen.pk).update(avatar_face=second)
    # Someone proposes that Carmen's best face is Paco, whom Alice vetoed: it is blurred for her.
    Proposal.objects.create(
        photo=first.photo, face=first, kind=Kind.FACE_IDENTITY, person=paco, author=bob
    )
    vetoes.veto(alice, paco)
    alice.refresh_from_db()
    suggestion = similarity.Suggestion(person=carmen, score=0.9, face_id=first.pk)

    presenters.suggestion_faces([suggestion], alice)

    assert suggestion.face_id == second.pk


def test_the_photo_panel_shows_the_face_and_a_compare_button(client, people, alice, data_dirs):
    _carmen, _paco, first, _second = people
    face = make_face(make_photo("q"), unit(1, 0))
    client.force_login(alice)

    content = client.get(reverse("photo_detail", args=[face.photo_id]), {"edit": "1"}).content
    content = content.decode()

    assert reverse("face_image", args=[first.pk]) in content
    query = f"?field=face&amp;face={face.pk}&amp;match={first.pk}"
    compare_url = reverse("photo_compare", args=[face.photo_id]) + query
    assert compare_url in content
    assert "¿Es Abuela Carmen?" in content


# --- 3. Comparing side by side -----------------------------------------------------------


@pytest.fixture
def scene(db, boda):
    """A photo to catalogue and three photos with «Boda · Luis y Ana» in El Retiro."""
    retiro = Location.objects.create(name="El Retiro")
    luis = Person.objects.create(display_name="Luis")
    mine = make_photo("mine")
    refs = []
    for index in range(3):
        ref = make_photo(f"wed{index}", location=retiro, date_precision=Photo.DatePrecision.YEAR)
        Photo.objects.filter(pk=ref.pk).update(date_value=datetime.date(1980 + index, 1, 1))
        ref.refresh_from_db()
        add_event(ref, boda, "Luis y Ana")
        make_face(ref, None, luis)
        refs.append(ref)
    return mine, refs, retiro, luis


def compare(client, photo, **params):
    return client.get(reverse("photo_compare", args=[photo.pk]), params)


def test_comparing_an_event_shows_both_photos_their_context_and_the_paging(
    client, scene, alice, boda
):
    mine, refs, _retiro, _luis = scene
    client.force_login(alice)

    response = compare(
        client, mine, field="event", ref=refs[0].pk, event_type=boda.pk, description="Luis y Ana"
    )

    content = response.content.decode()
    assert response.status_code == 200
    assert "Tu foto" in content and "Foto parecida" in content
    for photo in [mine, *refs]:
        assert reverse("photo_image", args=[photo.pk, "1600"]) in content
    assert content.count("data-compare-item") == 3
    assert re.search(r"<span data-compare-index>1</span> de 3", content)
    assert "Luis" in content and "El Retiro" in content and "1980" in content
    assert "Sí, es este evento" in content


def test_the_confirm_form_posts_the_same_fields_as_the_suggestion(client, scene, alice, boda):
    mine, refs, retiro, _luis = scene
    client.force_login(alice)

    event = compare(
        client, mine, field="event", ref=refs[0].pk, event_type=boda.pk, description="Luis y Ana"
    ).content.decode()
    place = compare(client, mine, field="location", ref=refs[0].pk, location=retiro.pk)
    date = compare(client, mine, field="date", ref=refs[0].pk, precision="year", year="1980")

    assert f'action="{reverse("propose_event", args=[mine.pk])}"' in event
    assert f'name="event_type" value="{boda.pk}"' in event
    assert 'name="description" value="Luis y Ana"' in event
    assert 'name="location" value="El Retiro"' in place.content.decode()
    date = date.content.decode()
    assert 'name="precision" value="year"' in date and 'name="year" value="1980"' in date
    assert date.count("data-compare-item") == 1  # dates: only the reference


def test_a_reference_the_user_cannot_see_answers_404(client, scene, alice, boda):
    mine, refs, _retiro, _luis = scene
    Photo.objects.filter(pk=refs[0].pk).update(discarded=True)
    client.force_login(alice)

    response = compare(
        client, mine, field="event", ref=refs[0].pk, event_type=boda.pk, description="Luis y Ana"
    )

    assert response.status_code == 404
    assert compare(client, mine, field="nope", ref=refs[1].pk).status_code == 404


def test_paged_photos_leave_out_the_ones_the_user_cannot_see(client, scene, alice, boda):
    mine, refs, _retiro, _luis = scene
    Photo.objects.filter(pk=refs[2].pk).update(discarded=True)
    client.force_login(alice)

    content = compare(
        client, mine, field="event", ref=refs[0].pk, event_type=boda.pk, description="Luis y Ana"
    ).content.decode()

    assert content.count("data-compare-item") == 2
    assert reverse("photo_image", args=[refs[2].pk, "1600"]) not in content


def test_comparing_faces_pages_only_faces_of_the_matched_person(client, people, alice):
    carmen, paco, first, second = people
    face = make_face(make_photo("q"), unit(1, 0))
    client.force_login(alice)

    content = compare(client, face.photo, field="face", face=face.pk, match=first.pk)
    content = content.content.decode()

    assert content.count("data-compare-item") == 2  # Carmen's two faces
    assert reverse("face_image", args=[first.pk]) in content
    assert reverse("face_image", args=[second.pk]) in content
    paco_face = Face.objects.get(person=paco)
    assert reverse("face_image", args=[paco_face.pk]) not in content
    assert "Sí, es Abuela Carmen" in content
    assert f'action="{reverse("propose_identity", args=[face.pk])}"' in content


def test_a_match_the_user_cannot_see_answers_404(client, people, alice):
    _carmen, paco, first, _second = people
    face = make_face(make_photo("q"), unit(1, 0))
    vetoes.veto(alice, first.person)
    client.force_login(alice)

    assert (
        compare(client, face.photo, field="face", face=face.pk, match=first.pk).status_code == 404
    )


def test_the_compare_sheet_is_out_of_the_tab_panels(client, scene, alice, data_dirs):
    mine, *_ = scene
    client.force_login(alice)

    content = client.get(reverse("photo_detail", args=[mine.pk]), {"edit": "1"}).content.decode()

    assert 'id="compare-sheet"' in content
    for panel in re.findall(r'<section class="photo-tab.*?</section>', content, re.S):
        assert "<dialog" not in panel
