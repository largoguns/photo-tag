"""Removing a vote and withdrawing your own proposal
(suggestions-faces-withdraw-compare.md, 2)."""

import datetime

import numpy as np
import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditLog
from catalog.models import (
    CatalogSettings,
    Face,
    Person,
    Photo,
    Proposal,
    Scan,
    Vote,
)
from catalog.services import similarity, voting
from notifications.models import NotificationSettings
from notifications.services import digest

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


# --- 2.1 Removing a vote ----------------------------------------------------------------


@pytest.fixture
def strict_votes(db):
    conf = CatalogSettings.load()
    conf.vote_min_approvals, conf.vote_approval_ratio = 2, 0.75
    conf.save()


def test_voting_the_same_again_removes_the_vote_and_re_evaluates(
    strict_votes, people, alice, bob, carol
):
    carmen, *_ = people
    face = make_face(make_photo("q"), unit(1, 0))
    proposal = voting.create_proposal(
        alice, face.photo, Kind.FACE_IDENTITY, face=face, person=carmen
    )
    voting.cast_vote(carol, proposal, Vote.DOWN)
    voting.cast_vote(bob, proposal, Vote.UP)  # 2 up, 1 down: 0.67 < 0.75, still open
    assert Proposal.objects.get(pk=proposal.pk).is_open

    proposal = voting.cast_vote(carol, proposal, Vote.DOWN)  # the same again: taken away

    assert not Vote.objects.filter(proposal=proposal, user=carol).exists()
    assert AuditLog.objects.filter(user=carol, action="vote.removed").exists()
    assert proposal.status == Proposal.Status.ACCEPTED  # 2 up, 0 down


def test_removing_a_vote_on_a_closed_proposal_does_nothing(people, alice, bob):
    carmen, *_ = people
    face = make_face(make_photo("q"), unit(1, 0))
    proposal = voting.create_proposal(
        alice, face.photo, Kind.FACE_IDENTITY, face=face, person=carmen
    )
    voting.cast_vote(bob, proposal, Vote.UP)  # accepted

    with pytest.raises(ValidationError):
        voting.cast_vote(bob, proposal, Vote.UP)
    assert Vote.objects.filter(proposal=proposal, user=bob).exists()


def test_a_pressed_vote_says_it_removes_it(client, people, alice, data_dirs):
    carmen, *_ = people
    face = make_face(make_photo("q"), unit(1, 0))
    voting.create_proposal(alice, face.photo, Kind.FACE_IDENTITY, face=face, person=carmen)
    client.force_login(alice)

    content = client.get(
        reverse("photo_detail", args=[face.photo_id]), {"edit": "1", "face": face.pk}
    ).content.decode()

    assert "Quitar tu voto a favor de" in content
    assert "Toca otra vez para quitar tu voto" in content


# --- 2.2 Withdrawing a proposal --------------------------------------------------------


def test_the_author_withdraws_a_proposal_nobody_else_voted(people, alice):
    carmen, *_ = people
    face = make_face(make_photo("q"), unit(1, 0))
    proposal = voting.create_proposal(
        alice, face.photo, Kind.FACE_IDENTITY, face=face, person=carmen
    )
    assert similarity.suggestions_for_face(face) == []  # proposed: not suggested
    prefs = NotificationSettings.for_user(alice)
    prefs.resolved_sent_at = timezone.now() - datetime.timedelta(days=1)

    voting.withdraw(alice, proposal)

    proposal.refresh_from_db()
    assert proposal.status == Proposal.Status.CANCELLED
    assert proposal.decided_at is not None
    assert not proposal.votes.exists()
    assert AuditLog.objects.filter(user=alice, action="proposal.withdrawn").exists()
    assert [s.person for s in similarity.suggestions_for_face(face)] == [carmen]
    assert not [d for d in digest.collect(alice, prefs) if d.kind == "resolved"]


def test_a_proposal_someone_else_voted_cannot_be_withdrawn(strict_votes, people, alice, bob):
    carmen, *_ = people
    face = make_face(make_photo("q"), unit(1, 0))
    proposal = voting.create_proposal(
        alice, face.photo, Kind.FACE_IDENTITY, face=face, person=carmen
    )
    voting.cast_vote(bob, proposal, Vote.DOWN)

    with pytest.raises(ValidationError) as error:
        voting.withdraw(alice, proposal)

    assert "Ya la ha votado alguien más" in error.value.messages[0]
    assert Proposal.objects.get(pk=proposal.pk).is_open


def test_only_the_author_withdraws(client, people, alice, bob, data_dirs):
    carmen, *_ = people
    face = make_face(make_photo("q"), unit(1, 0))
    proposal = voting.create_proposal(
        alice, face.photo, Kind.FACE_IDENTITY, face=face, person=carmen
    )
    with pytest.raises(PermissionDenied):
        voting.withdraw(bob, proposal)
    client.force_login(bob)

    response = client.post(reverse("withdraw_proposal", args=[proposal.pk]))

    assert response.status_code == 403
    assert Proposal.objects.get(pk=proposal.pk).is_open


def test_withdrawing_from_the_photo_page(client, people, alice, data_dirs):
    carmen, *_ = people
    face = make_face(make_photo("q"), unit(1, 0))
    proposal = voting.create_proposal(
        alice, face.photo, Kind.FACE_IDENTITY, face=face, person=carmen
    )
    client.force_login(alice)
    page = client.get(
        reverse("photo_detail", args=[face.photo_id]), {"edit": "1", "face": face.pk}
    ).content.decode()
    assert reverse("withdraw_proposal", args=[proposal.pk]) in page

    response = client.post(
        reverse("withdraw_proposal", args=[proposal.pk]),
        {"selected_face": face.pk},
        HTTP_HX_REQUEST="true",
    )

    assert response.status_code == 200
    assert Proposal.objects.get(pk=proposal.pk).status == Proposal.Status.CANCELLED
    assert "¿Es Abuela Carmen?" in response.content.decode()  # suggested again


def test_withdrawing_a_drawn_face_takes_the_face_away(client, alice, data_dirs):
    photo = make_photo("drawn")
    proposal = voting.create_proposal(
        alice, photo, Kind.ADD_FACE, value={"x": 100, "y": 100, "w": 80, "h": 80}
    )

    voting.withdraw(alice, proposal)

    proposal.face.refresh_from_db()
    assert proposal.face.status == Face.Status.REJECTED
