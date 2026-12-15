"""«Limpiar caras»: quit every detected face except the ones that matter (faces-cleanup)."""

import re
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditLog
from catalog.models import Face, Person, Photo
from catalog.services import face_cleanup, voting
from scanner.services import pipeline
from tests.conftest import make_user
from tests.helpers import add_event

pytestmark = pytest.mark.django_db


def crowd(photo, count):
    """`photo` with `count` automatic faces with no person, each larger than the last."""
    photo.faces.all().delete()
    for index in range(count):
        size = 10 + index * 2
        Face.objects.create(
            photo=photo, x=(index % 10) * 70, y=(index // 10) * 100, w=size, h=size, score=0.9
        )
    return list(photo.faces.order_by("pk"))


def edit(client, photo, **params):
    response = client.get(reverse("photo_detail", args=[photo.pk]), {"edit": "1", **params})
    assert response.status_code == 200
    return response.content.decode()


def clean(client, photo, keep=()):
    return client.post(reverse("photo_faces_clean", args=[photo.pk]), {"keep": list(keep)})


@pytest.fixture
def named(photo):
    return Person.objects.create(display_name="Marta")


# --- Notice -------------------------------------------------------------------------------


def test_the_notice_appears_above_the_threshold(client, photo, admin_user, settings):
    settings.FACES_CLEANUP_THRESHOLD = 12
    client.force_login(admin_user)
    crowd(photo, 12)
    assert "data-clean-faces-chip" not in edit(client, photo)
    crowd(photo, 13)
    html = edit(client, photo)
    assert "data-clean-faces-chip" in html and "13 caras detectadas" in html
    assert "panel=clean-faces" in html


def test_a_collaborator_never_sees_the_notice_nor_the_mode(client, photo, alice):
    crowd(photo, 20)
    client.force_login(alice)
    assert "data-clean-faces-chip" not in edit(client, photo)
    assert "data-clean-faces" not in edit(client, photo, panel="clean-faces")


def test_improve_menu_offers_it_from_two_faces_with_no_person(client, photo, admin_user, named):
    client.force_login(admin_user)
    faces = crowd(photo, 2)
    assert "data-clean-faces-open" in edit(client, photo)
    faces[0].person = named
    faces[0].save()
    assert "data-clean-faces-open" not in edit(client, photo)


# --- The mode -----------------------------------------------------------------------------


def test_the_mode_lists_the_faces_largest_first_with_the_same_ids(client, photo, admin_user):
    faces = crowd(photo, 5)
    client.force_login(admin_user)
    html = edit(client, photo, panel="clean-faces")
    grid = html.split('class="clean-grid"', 1)[1].split("</ul>", 1)[0]
    grid_ids = [int(pk) for pk in re.findall(r'class="clean-crop[^"]*" data-face="(\d+)"', grid)]
    assert grid_ids == [face.pk for face in reversed(faces)]  # largest first
    frame = html.split('class="photo-frame', 1)[1].split('class="draw-rect"', 1)[0]
    photo_ids = {int(pk) for pk in re.findall(r'clean-face[^"]*" data-face="(\d+)"', frame)}
    assert photo_ids == set(grid_ids)
    assert 'aria-pressed="false"' in frame and "se quita" in frame
    assert "Las 5 más grandes" in html and "Quitar 5 caras" in html


def test_named_and_proposed_faces_are_kept_and_locked(client, photo, admin_user, named):
    faces = crowd(photo, 4)
    faces[0].person = named
    faces[0].save()
    faces[1].status = Face.Status.PROPOSED
    faces[1].save()
    client.force_login(admin_user)
    html = edit(client, photo, panel="clean-faces")
    for face in faces[:2]:
        assert re.search(rf'clean-face kept locked" data-face="{face.pk}" disabled', html)
        assert f'name="keep" value="{face.pk}"' not in html
    assert 'title="Ya tiene nombre"' in html
    assert "Quitar 2 caras" in html


def test_no_dialog_inside_a_tab_panel(client, photo, admin_user):
    crowd(photo, 14)
    Face.objects.filter(photo=photo).update(ignored=False)
    face = photo.faces.first()
    face.ignored = True
    face.save()
    client.force_login(admin_user)
    for params in ({}, {"panel": "clean-faces"}):
        html = edit(client, photo, **params)
        for panel in re.findall(r'role="tabpanel".*?</section>', html, flags=re.S):
            assert "<dialog" not in panel


# --- Applying -----------------------------------------------------------------------------


def test_it_ignores_exactly_the_faces_with_no_person_not_kept(
    client, photo, admin_user, named, monkeypatch
):
    faces = crowd(photo, 8)
    faces[0].person = named
    faces[0].save()
    faces[1].status = Face.Status.PROPOSED
    faces[1].save()
    faces[2].ignored = True
    faces[2].save()
    calls = []
    real = voting.refresh_photo_status
    monkeypatch.setattr(voting, "refresh_photo_status", lambda p: calls.append(p) or real(p))
    client.force_login(admin_user)

    response = clean(client, photo, keep=[faces[3].pk, faces[4].pk, faces[0].pk])

    assert response.status_code == 302
    quit_ids = {face.pk for face in faces[5:]}
    assert set(Face.objects.filter(ignored=True).values_list("pk", flat=True)) == quit_ids | {
        faces[2].pk
    }
    for face in Face.objects.filter(pk__in=quit_ids):
        assert face.ignored_by == admin_user and face.ignored_at is not None
    assert Face.objects.get(pk=faces[0].pk).person == named
    assert Face.objects.get(pk=faces[1].pk).status == Face.Status.PROPOSED
    assert len(calls) == 1
    entry = AuditLog.objects.get(action="faces.clean")
    assert entry.user == admin_user and entry.target_id == str(photo.pk)
    assert sorted(entry.details["ignored"]) == sorted(quit_ids)
    assert sorted(entry.details["kept"]) == sorted([faces[3].pk, faces[4].pk])


def test_the_photo_can_become_cataloged(client, photo, admin_user, named, boda):
    add_event(photo, boda)
    faces = crowd(photo, 5)
    faces[0].person = named
    faces[0].save()
    voting.refresh_photo_status(photo)
    assert photo.status == Photo.Status.PENDING
    client.force_login(admin_user)
    clean(client, photo)
    photo.refresh_from_db()
    assert photo.status == Photo.Status.CATALOGED


def test_after_applying_the_mode_closes_with_an_undo_toast(client, photo, admin_user):
    crowd(photo, 6)
    client.force_login(admin_user)
    response = client.post(
        reverse("photo_faces_clean", args=[photo.pk]), {"keep": []}, HTTP_HX_REQUEST="true"
    )
    html = response.content.decode()
    assert "data-clean-faces" not in html.replace("data-clean-faces-open", "")
    assert "6 caras quitadas" in html and "Deshacer" in html
    assert "panel=clean-faces" not in response["HX-Replace-Url"]
    # Quitted faces are not drawn on the photo any more.
    assert 'class="face-box status-active' not in html
    # The toast shows once.
    assert "caras quitadas" not in edit(client, photo)


def test_a_collaborator_gets_403(client, photo, alice):
    crowd(photo, 5)
    client.force_login(alice)
    assert clean(client, photo).status_code == 403
    assert not Face.objects.filter(ignored=True).exists()


# --- «Deshacer» ---------------------------------------------------------------------------


def _undo(client, photo, entry):
    return client.post(reverse("photo_faces_clean_undo", args=[photo.pk]), {"entry": entry.pk})


def test_undo_unignores_exactly_those_faces(client, photo, admin_user):
    faces = crowd(photo, 5)
    before = faces[0]
    before.ignored = True
    before.save()
    client.force_login(admin_user)
    clean(client, photo, keep=[faces[1].pk])
    entry = AuditLog.objects.get(action="faces.clean")

    assert _undo(client, photo, entry).status_code == 302

    assert list(Face.objects.filter(ignored=True).values_list("pk", flat=True)) == [before.pk]
    assert AuditLog.objects.filter(action="faces.clean_undo").exists()
    assert _undo(client, photo, entry).status_code == 403  # once


def test_undo_is_refused_after_ten_minutes_or_for_another_admin(client, photo, admin_user):
    crowd(photo, 4)
    client.force_login(admin_user)
    clean(client, photo)
    entry = AuditLog.objects.get(action="faces.clean")

    client.force_login(make_user("other", admin_user.role))
    assert _undo(client, photo, entry).status_code == 403

    client.force_login(admin_user)
    AuditLog.objects.filter(pk=entry.pk).update(created_at=timezone.now() - timedelta(minutes=11))
    assert _undo(client, photo, entry).status_code == 403
    assert Face.objects.filter(ignored=True).count() == 4


# --- «Caras quitadas» ---------------------------------------------------------------------


def test_removed_faces_are_listed_and_restored(client, photo, admin_user, alice):
    faces = crowd(photo, 4)
    client.force_login(admin_user)
    clean(client, photo, keep=[faces[0].pk])
    html = edit(client, photo)
    section = html.split('id="removed-faces"', 1)[1].split("</details>", 1)[0]
    assert "Caras quitadas" in html and ">3</span>" in section
    for face in faces[1:]:
        assert reverse("face_ignore", args=[face.pk]) in section
    assert "Recuperar todas" in section

    client.post(reverse("face_ignore", args=[faces[1].pk]), {"ignored": "0"})
    assert not Face.objects.get(pk=faces[1].pk).ignored

    client.post(reverse("photo_faces_restore", args=[photo.pk]))
    assert not Face.objects.filter(ignored=True).exists()
    assert AuditLog.objects.filter(action="face.unignore").count() == 3

    client.force_login(alice)
    assert 'id="removed-faces"' not in edit(client, photo)
    assert client.post(reverse("photo_faces_restore", args=[photo.pk])).status_code == 403


# --- Reprocessing and recropping ----------------------------------------------------------


def _detected(*boxes):
    return [SimpleNamespace(x=x, y=y, w=w, h=h, score=0.9) for x, y, w, h in boxes]


def test_a_redetected_face_over_an_ignored_one_comes_back_ignored(photo, admin_user):
    photo.faces.all().delete()
    Face.objects.create(
        photo=photo,
        x=100,
        y=100,
        w=80,
        h=80,
        ignored=True,
        ignored_by=admin_user,
        ignored_at=timezone.now(),
    )
    Face.objects.create(photo=photo, x=400, y=100, w=80, h=80)

    pipeline._refresh_faces(
        photo,
        (photo.width, photo.height),
        _detected(
            (104, 102, 80, 80),  # over the ignored one
            (402, 98, 80, 80),  # over the normal one
            (600, 400, 60, 60),  # a new one
        ),
    )

    faces = {(f.x, f.y): f for f in photo.faces.all()}
    assert faces[(104, 102)].ignored and faces[(104, 102)].ignored_by == admin_user
    assert not faces[(402, 98)].ignored
    assert not faces[(600, 400)].ignored


def test_a_face_drawn_by_hand_is_never_ignored_automatically(photo, admin_user):
    photo.faces.all().delete()
    Face.objects.create(photo=photo, x=100, y=100, w=80, h=80, ignored=True)
    pipeline._create_faces(photo, [], ignored=[((100, 100, 80, 80), admin_user.pk, timezone.now())])
    manual = Face.objects.create(photo=photo, x=100, y=100, w=80, h=80, source=Face.Source.MANUAL)
    pipeline._refresh_faces(photo, (photo.width, photo.height), _detected())
    manual.refresh_from_db()
    assert not manual.ignored


def test_the_service_refuses_when_nothing_would_be_removed(photo, admin_user):
    faces = crowd(photo, 2)
    with pytest.raises(ValidationError):
        face_cleanup.clean(admin_user, photo, [f.pk for f in faces])
