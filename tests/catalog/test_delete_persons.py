"""Deleting people, the bin, «Limpiar personas» and ignored faces
(docs/spec/delete-persons.md)."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditLog
from catalog.models import (
    Anecdote,
    DeletedPerson,
    Face,
    FileCleanup,
    Person,
    PersonNickname,
    Photo,
    PhotoStory,
    Proposal,
    Relationship,
    UnnamedFaceGroup,
)
from catalog.services import family_sites, home, person_deletion, voting
from gamification.models import ScoreEvent
from tests.helpers import add_event

pytestmark = pytest.mark.django_db


@pytest.fixture
def vecino(photo, alice):
    """«El vecino»: one face in one photo, created by Alicia."""
    person = Person.objects.create(display_name="El Vecino", created_by=alice)
    face = photo.faces.first()
    face.person = person
    face.save()
    return person


@pytest.fixture
def ana(db):
    return Person.objects.create(display_name="Ana")


def make_video(person):
    from videos.models import VideoJob

    return VideoJob.objects.create(
        source_type=VideoJob.SourceType.PERSON,
        person=person,
        title="Vídeo",
        status=VideoJob.Status.DONE,
        video_key="videos/x.mp4",
        thumbnail_key="videos/x.jpg",
    )


# --- Deleting ---------------------------------------------------------------------------


def test_deleting_removes_the_person_from_everything(
    vecino, ana, photo, boda, alice, bob, admin_user
):
    face = photo.faces.get(person=vecino)
    other_face = photo.faces.exclude(pk=face.pk).get()
    open_proposal = voting.create_proposal(
        bob, photo, Proposal.Kind.FACE_IDENTITY, face=other_face, person=vecino
    )
    add_event(photo, boda, "Boda del vecino", persons=[vecino])
    PersonNickname.objects.create(person=vecino, text="Vecinito", text_key="vecinito")
    story = PhotoStory.objects.create(photo=photo, author=alice, told_by=vecino, text="x")
    story.persons.add(vecino)
    video = make_video(vecino)

    record = person_deletion.delete(admin_user, vecino, ignore_faces=True)

    assert not Person.objects.filter(pk=vecino.pk).exists()
    face.refresh_from_db()
    assert face.person is None and face.ignored and face.ignored_by == admin_user
    open_proposal.refresh_from_db()
    assert open_proposal.status == Proposal.Status.CANCELLED and open_proposal.decided_at
    assert not photo.events.get().people.exists()  # the event stays, without them
    assert not PersonNickname.objects.exists()
    story.refresh_from_db()
    assert story.told_by is None and not story.persons.exists()
    assert not type(video).objects.filter(pk=video.pk).exists()
    assert set(FileCleanup.objects.filter(kind="video").values_list("name", flat=True)) == {
        "videos/x.mp4",
        "videos/x.jpg",
    }
    entry = AuditLog.objects.get(action="person.delete")
    assert entry.details["name"] == "El Vecino" and entry.details["impact"]["faces"] == 1
    assert record.snapshot["faces"] == [face.pk]


def test_without_ignoring_the_faces_stay_suggestible(vecino, photo, admin_user):
    face = photo.faces.get(person=vecino)
    person_deletion.delete(admin_user, vecino, ignore_faces=False)
    face.refresh_from_db()
    assert face.person is None and not face.ignored


def test_the_author_of_a_cancelled_proposal_hears_about_it(vecino, photo, bob, admin_user):
    from notifications.models import NotificationSettings
    from notifications.services import digest

    other_face = photo.faces.exclude(person=vecino).get()
    voting.create_proposal(bob, photo, Proposal.Kind.FACE_IDENTITY, face=other_face, person=vecino)
    prefs = NotificationSettings.for_user(bob)
    prefs.resolved_sent_at = timezone.now() - datetime.timedelta(minutes=1)
    prefs.save()

    person_deletion.delete(admin_user, vecino)

    resolved = [d for d in digest.collect(bob, prefs) if d.kind == "resolved"]
    assert resolved and resolved[0].counts["cancelled"] == 1
    assert "anulada" in resolved[0].body()


def test_people_merged_into_it_go_too(vecino, admin_user):
    twin = Person.objects.create(display_name="Vecino", merged_into=vecino)
    person_deletion.delete(admin_user, vecino)
    assert not Person.objects.filter(pk=twin.pk).exists()


def test_points_are_kept(vecino, photo, alice, admin_user):
    ScoreEvent.objects.create(user=alice, points=10, reason="proposal.face")
    person_deletion.delete(admin_user, vecino)
    assert ScoreEvent.objects.get(user=alice).points == 10


# --- Blockers ---------------------------------------------------------------------------


def test_a_linked_user_blocks(vecino, alice, admin_user, client):
    vecino.user = alice
    vecino.save()
    assert person_deletion.blockers(vecino)
    client.force_login(admin_user)
    sheet = client.get(reverse("person_delete", args=[vecino.pk])).content.decode()
    assert "Desvincúlala primero desde Usuarios" in sheet and "disabled" in sheet

    client.post(reverse("person_delete", args=[vecino.pk]), {"ignore_faces": "1"})
    assert Person.objects.filter(pk=vecino.pk).exists()


def test_the_only_protagonist_of_an_anecdote_blocks(vecino, ana, alice, admin_user):
    anecdote = Anecdote.objects.create(text="Se cayó a la piscina", author=alice)
    anecdote.protagonists.add(vecino)
    assert person_deletion.blockers(vecino)
    anecdote.protagonists.add(ana)
    assert not person_deletion.blockers(vecino)
    person_deletion.delete(admin_user, vecino)
    assert list(anecdote.protagonists.all()) == [ana]


def test_the_only_seed_of_a_website_blocks(vecino, ana, admin_user):
    site = family_sites.save(admin_user, {"name": "Rama del vecino", "seeds": [vecino.pk]})
    assert person_deletion.blockers(vecino)
    site.seeds.add(ana)
    person_deletion.delete(admin_user, vecino)
    assert list(site.seeds.all()) == [ana]


# --- Relationships and the bin ----------------------------------------------------------


def test_relationships_go_and_come_back(vecino, ana, photo, admin_user):
    low, high = sorted([vecino, ana], key=lambda p: p.pk)
    Relationship.objects.create(person_from=low, person_to=high, kind="cousin")
    assert person_deletion.impact(vecino).relations == 1

    record = person_deletion.delete(admin_user, vecino)
    assert not Relationship.objects.exists()

    person, missing = person_deletion.restore(admin_user, record)

    relation = Relationship.objects.get()
    assert {relation.person_from_id, relation.person_to_id} == {person.pk, ana.pk}
    assert relation.person_from_id < relation.person_to_id  # canonical order
    face = Face.objects.get(pk=record.snapshot["faces"][0])
    assert face.person == person and not face.ignored
    assert "Las propuestas anuladas no se recuperan." in missing
    assert AuditLog.objects.filter(action="person.restore").exists()


def test_restoring_reports_what_cannot_be_linked_back(vecino, photo, admin_user):
    record = person_deletion.delete(admin_user, vecino)
    face = Face.objects.get(pk=record.snapshot["faces"][0])
    face.person = Person.objects.create(display_name="Otro")
    face.save()

    person, missing = person_deletion.restore(admin_user, record)

    assert not person.faces.exists()
    assert any("caras ya no se pudieron enlazar" in line for line in missing)


def test_the_snapshot_is_deleted_after_30_days(vecino, admin_user, settings):
    record = person_deletion.delete(admin_user, vecino)
    assert person_deletion.purge() == 0
    DeletedPerson.objects.filter(pk=record.pk).update(
        deleted_at=timezone.now() - datetime.timedelta(days=settings.DELETED_PERSON_KEEP_DAYS + 1)
    )
    assert person_deletion.purge() == 1


# --- Ignored faces ----------------------------------------------------------------------


def test_ignored_faces_are_never_suggested_and_count_as_resolved(photo, boda, admin_user):
    add_event(photo, boda)
    faces = list(photo.faces.all())
    voting.refresh_photo_status(photo)
    assert photo.status != Photo.Status.CATALOGED
    for face in faces:
        person_deletion.ignore_face(admin_user, face)
    photo.refresh_from_db()
    assert photo.status == Photo.Status.CATALOGED
    UnnamedFaceGroup.objects.create(face=faces[0], photo_count=3, computed_at=timezone.now())
    assert home.next_step(admin_user)["kind"] != "face"
    assert "cara" not in str(home._missing(photo))


def test_a_name_accepted_for_an_ignored_face_clears_it(photo, ana, admin_user):
    face = photo.faces.first()
    person_deletion.ignore_face(admin_user, face)
    voting.create_proposal(admin_user, photo, Proposal.Kind.FACE_IDENTITY, face=face, person=ana)
    face.refresh_from_db()
    assert face.person == ana and not face.ignored


def test_admins_ignore_and_unignore_from_the_photo(client, photo, admin_user, alice):
    face = photo.faces.first()
    client.force_login(alice)
    assert client.post(reverse("face_ignore", args=[face.pk])).status_code == 403
    client.force_login(admin_user)
    content = client.get(reverse("photo_detail", args=[photo.pk]), {"edit": "1"}).content.decode()
    assert "No sugerir esta cara" in content

    client.post(reverse("face_ignore", args=[face.pk]), {"ignored": "1"})
    face.refresh_from_db()
    assert face.ignored
    content = client.get(reverse("photo_detail", args=[photo.pk]), {"edit": "1"}).content.decode()
    # Not drawn on the photo any more (faces-cleanup): in Actividad → «Caras quitadas».
    assert 'class="face-box status-active' not in content.split(f'data-face="{face.pk}"')[0][-300:]
    assert 'id="removed-faces"' in content and "Recuperar" in content

    client.post(reverse("face_ignore", args=[face.pk]), {"ignored": "0"})
    face.refresh_from_db()
    assert not face.ignored
    assert AuditLog.objects.filter(action__in=["face.ignore", "face.unignore"]).count() == 2


# --- «Limpiar personas» -----------------------------------------------------------------


def test_candidates_follow_the_criteria(vecino, ana, photo, admin_user):
    assert list(person_deletion.candidates()) == [vecino]  # Ana has no photos
    low, high = sorted([vecino, ana], key=lambda p: p.pk)
    relation = Relationship.objects.create(person_from=low, person_to=high, kind="cousin")
    assert not person_deletion.candidates().exists()
    relation.delete()
    person_deletion.keep(admin_user, vecino)
    assert not person_deletion.candidates().exists()


def test_bulk_delete_sums_the_impact_and_skips_the_blocked(
    client, vecino, ana, photo, admin_user, alice
):
    other = photo.faces.exclude(person=vecino).get()
    other.person = ana
    other.save()
    ana.user = alice
    ana.save()
    client.force_login(admin_user)
    url = reverse("admin_people_bulk_delete")

    page = client.post(url, {"ids": [vecino.pk, ana.pk]}).content.decode()
    assert "Se saltan" in page and "Desvincúlala" in page and "Sale en 1 foto" in page
    assert Person.objects.filter(pk=vecino.pk).exists()  # only the confirmation

    client.post(url, {"ids": [vecino.pk, ana.pk], "confirm": "1", "ignore_faces": "1"})
    assert not Person.objects.filter(pk=vecino.pk).exists()
    assert Person.objects.filter(pk=ana.pk).exists()


def test_screens_are_for_administrators_only(client, vecino, alice, admin_user):
    client.force_login(alice)
    for url in [
        reverse("admin_people_cleanup"),
        reverse("person_delete", args=[vecino.pk]),
        reverse("admin_people_bulk_delete") + f"?ids={vecino.pk}",
    ]:
        assert client.get(url).status_code == 403, url
    assert client.post(reverse("person_keep", args=[vecino.pk])).status_code == 403

    client.force_login(admin_user)
    for tab in ["candidates", "provisional", "bin"]:
        assert client.get(reverse("admin_people_cleanup") + f"?tab={tab}").status_code == 200
    person_page = client.get(reverse("person_detail", args=[vecino.pk])).content.decode()
    assert "Eliminar persona" in person_page


def test_deleting_from_the_sheet_and_recovering_from_the_bin(client, vecino, ana, admin_user):
    client.force_login(admin_user)
    sheet = client.get(reverse("person_delete", args=[vecino.pk])).content.decode()
    assert "Sale en 1 foto" in sheet and "Podrás recuperarla durante 30 días" in sheet

    client.post(reverse("person_delete", args=[vecino.pk]), {"ignore_faces": "1"})
    record = DeletedPerson.objects.get()
    page = client.get(reverse("admin_people_cleanup") + "?tab=bin").content.decode()
    assert "El Vecino" in page

    response = client.post(reverse("admin_person_restore", args=[record.pk]))
    restored = Person.objects.get(display_name="El Vecino")
    assert response.url == reverse("person_detail", args=[restored.pk])
    record.refresh_from_db()
    assert record.restored_person == restored


def test_a_lookalike_suggests_merging(vecino, admin_user):
    twin = Person.objects.create(display_name="El Vecino Pepe")
    assert twin in person_deletion.lookalikes(vecino)
