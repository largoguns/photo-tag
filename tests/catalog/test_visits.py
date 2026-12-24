"""«Visitas»: preparing, permissions, the phone and the upload (docs/spec/visits.md, 1-5)."""

import datetime
import re

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils import timezone, translation

from catalog.models import (
    EventType,
    FaceAge,
    FileCleanup,
    Location,
    Person,
    PhotoStory,
    Proposal,
    Visit,
)
from catalog.services import qr, vetoes, visit_storage, visits
from tests.catalog import visit_helpers as make
from tests.helpers import add_event

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture
def papa(db):
    """Papá, born in 1952, whose mother is Rosario."""
    papa = make.person("José García", "Papá", birth=1952, sex="male")
    make.parent(papa, make.person("Rosario Gil", birth=1925, sex="female"))
    return papa


def rosario():
    return Person.objects.get(display_name="Rosario Gil")


# --- Suggesting -------------------------------------------------------------------------


def test_suggests_the_photos_where_they_appear_or_their_close_family(papa):
    stranger = make.person("Otro")
    mine = make.photo(1, faces=[(papa, 100)])
    hers = make.photo(2, 1960, faces=[(rosario(), 100)])
    before_birth = make.photo(3, 1940, faces=[(rosario(), 100)])
    alien = make.photo(4, faces=[(stranger, 100), (None, 300)])
    found = visits.suggest_photos(papa)
    assert found == [mine, hers]
    assert before_birth not in found and alien not in found


def test_priorities_decide_the_order(papa):
    located = {"location": Location.objects.create(name="Casa", name_key="casa")}
    faces = make.photo(1, 1990, faces=[(papa, 100), (None, 300)], **located)
    undated = make.photo(2, faces=[(papa, 100)], **located)
    young = make.photo(3, 1970, faces=[(papa, 100)], **located)
    assert visits.suggest_photos(papa, [visits.FACES], n=1) == [faces]
    assert visits.suggest_photos(papa, [visits.DATE], n=1) == [undated]
    assert visits.suggest_photos(papa, [visits.YOUNG], n=1) == [young]


def test_without_stories_priority(papa, alice):
    told = make.photo(1, faces=[(papa, 100)])
    PhotoStory.objects.create(photo=told, author=alice, text="x", status="ready")
    untold = make.photo(2, faces=[(papa, 100)])
    assert visits.suggest_photos(papa, [visits.STORIES], n=1) == [untold]
    assert "stories" not in visits.gaps_of(told)


def test_skips_what_was_asked_unless_it_still_lacks_the_same(papa, alice):
    same, changed = (make.photo(i, faces=[(papa, 100)]) for i in (1, 2))
    visit = make.ready(alice, papa, [same, changed], status=Visit.Status.DONE)
    visit.photos.update(segments=[[0, 30]])
    changed.date_value, changed.date_precision = datetime.date(1970, 1, 1), "year"
    changed.save()
    assert visits.suggest_photos(papa) == [same]
    # A photo they never got to is offered again.
    visit.photos.update(segments=[])
    assert set(visits.suggest_photos(papa)) == {same, changed}


def test_never_a_photo_with_somebody_vetoed(papa, alice):
    exhusband = make.person("Ex")
    make.photo(1, faces=[(papa, 100), (exhusband, 300)])
    clean = make.photo(2, faces=[(papa, 100)])
    vetoes.veto(alice, exhusband)
    alice.refresh_from_db()
    assert visits.suggest_photos(papa, user=alice) == [clean]


def test_people_have_a_place_in_the_tree_and_are_alive(papa, alice):
    make.person("Sin árbol")
    dead = rosario()
    dead.death_date, dead.death_precision = datetime.date(2001, 1, 1), "year"
    dead.save()
    assert visits.people(alice) == [papa]
    vetoes.veto(alice, papa)
    alice.refresh_from_db()
    assert visits.people(alice) == []


def test_the_most_visited_go_first(papa, alice):
    assert visits.people(alice) == [rosario(), papa]  # the eldest
    make.ready(alice, papa, [])
    assert visits.people(alice) == [papa, rosario()]


# --- Questions --------------------------------------------------------------------------


def test_questions_say_where_the_face_is_and_agree(papa, alice):
    photo = make.photo(1, faces=[(papa, 360), (None, 20), (None, 700)])
    left, right = photo.faces.filter(person=None).order_by("x")
    Proposal.objects.create(
        photo=photo,
        face=left,
        kind="face_identity",
        person=make.person("Lola", sex="female"),
        author=alice,
    )
    Proposal.objects.create(
        photo=photo,
        face=right,
        kind="face_identity",
        person=make.person("Luis", sex="male"),
        author=alice,
    )
    FaceAge.objects.create(face=right, low=6, high=9, confidence=0.9, model_version="x")
    questions = visits.questions_for(photo, papa, {"faces": 2})
    assert questions == [
        "¿Quién es la mujer de la izquierda?",
        "¿Quién es el niño de la derecha?",
        "¿Qué recuerdas de ese día?",
    ]


def test_an_unknown_face_is_the_person(papa):
    photo = make.photo(1, faces=[(None, 360)])
    assert visits.questions_for(photo, papa)[0] == "¿Quién es la persona de la foto?"


def test_questions_follow_the_gaps(papa):
    photo = make.photo(1, faces=[(papa, 100)])
    assert visits.questions_for(photo, papa, {"date": True, "place": True}) == [
        "¿Cuántos años tenías aquí?",
        "¿Dónde estabais?",
        "¿Qué recuerdas de ese día?",
    ]
    hers = make.photo(2, faces=[(rosario(), 100)])
    assert visits.questions_for(hers, papa, {"event": ""})[0] == "¿Qué celebraban?"


@pytest.mark.parametrize("sex, word", [("male", "arreglado"), ("female", "arreglada")])
def test_gendered_words(db, sex, word):
    who = make.person("Alguien", sex=sex)
    photo = make.photo(1, faces=[(who, 100)])
    add_event(photo, EventType.objects.get(name="Boda"), "Boda de Luis y Ana")
    assert f"¿Por qué ibas tan {word}?" in visits.questions_for(photo, who, {})


# --- Preparing --------------------------------------------------------------------------


def test_prepare_from_the_page(client, alice, papa):
    make.photo(1, faces=[(papa, 100), (None, 300)])
    extra = make.photo(2, faces=[(None, 100)])
    client.force_login(alice)
    assert "José García" in client.get(reverse("visit_new")).content.decode()
    client.post(reverse("visit_new"), {"person": papa.pk, "priorities": ["faces"]})
    visit = Visit.objects.get()
    assert visit.status == "draft" and visit.priorities == ["faces"]
    body = client.get(reverse("visit_new")).content.decode()
    assert "1 foto · unos 3 minutos" in body and "1 cara sin nombre" in body

    url = reverse("visit_photos", args=[visit.pk])
    client.post(url, {"action": "add", "photo": [extra.pk]})
    first, second = visit.photos.all()
    assert second.photo == extra
    client.post(url, {"action": "up", "row": second.pk})
    assert list(visit.photos.values_list("pk", flat=True)) == [second.pk, first.pk]
    client.post(url, {"action": "questions", "row": first.pk, "questions": " ¿Y el perro? \n\n"})
    first.refresh_from_db()
    assert first.questions == ["¿Y el perro?"]
    client.post(url, {"action": "remove", "row": second.pk})
    assert visit.photos.count() == 1

    response = client.post(reverse("visit_ready", args=[visit.pk]))
    assert response.url == reverse("visit_detail", args=[visit.pk])
    visit.refresh_from_db()
    assert visit.status == "ready"


def test_one_draft_per_user(alice, bob, papa):
    make.photo(1, faces=[(papa, 100)])
    visits.prepare(alice, papa)
    visits.prepare(bob, papa)
    latest = visits.prepare(alice, papa)
    assert Visit.objects.filter(created_by=alice).get() == latest
    assert Visit.objects.count() == 2


def test_not_ready_without_photos(alice, papa):
    visit = visits.prepare(alice, papa)
    with pytest.raises(ValidationError):
        visits.make_ready(alice, visit)


def test_the_picker_offers_the_other_photos(client, alice, papa):
    inside = make.photo(1, faces=[(papa, 100)])
    visit = make.ready(alice, papa, [inside], status="draft")
    mine, other = make.photo(2, faces=[(papa, 100)]), make.photo(3)
    client.force_login(alice)
    url = reverse("visit_picker", args=[visit.pk])
    page = client.get(url).context["page"]
    assert list(page) == [mine]
    assert set(client.get(url, {"who": "all"}).context["page"]) == {mine, other}


# --- Permissions ------------------------------------------------------------------------


def test_who_can_do_what(client, alice, bob, admin_user, papa):
    visit = make.ready(alice, papa, [make.photo(1, faces=[(papa, 100)])])
    page = reverse("visit_detail", args=[visit.pk])
    assert client.get(page).status_code == 302  # signed out
    client.force_login(bob)  # anyone runs it, only its creator changes it
    assert client.get(page).status_code == 200
    assert make.send_chunk(client, visit, 0).status_code == 200
    for name in ("visit_prepare", "visit_review"):
        assert client.get(reverse(name, args=[visit.pk])).status_code == 403
    assert client.post(reverse("visit_delete", args=[visit.pk])).status_code == 403
    assert visits.can_manage(admin_user, visit) and visits.can_manage(alice, visit)


def test_a_draft_is_only_of_who_prepares_it(client, bob, alice, papa):
    visit = make.ready(alice, papa, [], status="draft")
    client.force_login(bob)
    assert client.get(reverse("visit_prepare", args=[visit.pk])).status_code == 404


def test_vetoes(client, alice, bob, papa):
    exhusband = make.person("Ex")
    with_ex = make.photo(1, faces=[(papa, 100), (exhusband, 300)])
    clean = make.photo(2, faces=[(papa, 100)])
    visit = make.ready(alice, papa, [with_ex, clean])
    vetoes.veto(bob, exhusband)
    client.force_login(bob)
    data = client.get(reverse("visit_detail", args=[visit.pk])).context["data"]
    assert [item["id"] for item in data["photos"]] == [clean.pk]
    vetoes.veto(bob, papa)
    assert client.get(reverse("visit_detail", args=[visit.pk])).status_code == 404
    assert not client.get(reverse("visit_list")).context["visits"]


# --- The phone --------------------------------------------------------------------------


def test_the_phone_page_has_all_it_needs(client, alice, papa):
    photo = make.photo(1, faces=[(papa, 100), (None, 400)])
    visit = make.ready(alice, papa, [photo])
    client.force_login(alice)
    response = client.get(reverse("visit_detail", args=[visit.pk]))
    body = response.content.decode()
    assert "Avisa a José García de que vas a grabar." in body
    data = response.context["data"]
    faces = data["photos"][0]["faces"]
    assert [face["name"] for face in faces] == ["José García", ""]
    assert faces[0]["x"] == 0.125 and data["bitrate"] == 32000
    [version] = data["photos"][0]["versions"]  # it only has the original
    assert "/1600/original/?v=" in version["src"] and version["kind"] == "original"
    assert "__fv" not in body  # versions of the faces filled in, also inside the JSON


def test_the_qr_is_read_back():
    import cv2
    import numpy as np

    url = "https://album.example/visits/12/"
    dark = np.pad(qr.matrix(url), 4)
    image = np.where(dark, 0, 255).astype("uint8").repeat(8, 0).repeat(8, 1)
    assert cv2.QRCodeDetector().detectAndDecode(image)[0] == url
    assert qr.svg(url).startswith("<svg")


# --- The upload -------------------------------------------------------------------------


@pytest.fixture
def visit(alice, papa, data_dirs):
    photos = [make.photo(i, faces=[(papa, 100)]) for i in (1, 2)]
    return make.ready(alice, papa, photos)


def test_chunks_are_idempotent(client, alice, visit):
    client.force_login(alice)
    for data in (b"one", b"one", b"one again"):
        assert make.send_chunk(client, visit, 0, data=data).status_code == 200
    ((take, path),) = visit_storage.chunks(visit).values()
    assert take == 0 and path.read_bytes() == b"one again"
    visit.refresh_from_db()
    assert visit.status == "recording"
    state = client.get(reverse("visit_state", args=[visit.pk])).json()
    assert state["received"] == [0] and state["waiting"] and state["csrf"]


def test_finish_refuses_a_missing_chunk(client, alice, visit):
    client.force_login(alice)
    make.send_chunk(client, visit, 0)
    make.send_chunk(client, visit, 2)
    response = make.send_finish(client, visit, chunks=4)
    assert response.status_code == 409
    assert response.json() == {
        "error": "Faltan 2 trozos de la grabación.",
        "missing": [1, 3],
    }
    visit.refresh_from_db()
    assert visit.status == "recording"


def test_finish_saves_segments_and_marks(client, alice, visit):
    client.force_login(alice)
    first, second = (row.photo for row in visit.photos.all())
    face = first.faces.get()
    make.send_chunk(client, visit, 0)
    make.send_chunk(client, visit, 1, take=1)
    response = make.send_finish(
        client,
        visit,
        segments=[
            {"photo": first.pk, "start": 0, "end": 8},
            {"photo": second.pk, "start": 8, "end": 12},
            {"photo": first.pk, "start": 12, "end": 20},
            {"photo": 999999, "start": 0, "end": 5},
        ],
        marks=[
            {"at": 3, "photo": first.pk, "face": face.pk},
            {"at": 9, "photo": second.pk, "face": face.pk},  # not of that photo
        ],
    )
    assert response.status_code == 200
    visit.refresh_from_db()
    assert visit.status == "uploaded"
    assert visit.started_at.isoformat() == "2026-12-23T10:00:00+00:00"
    assert [row.segments for row in visit.photos.all()] == [[[0, 8], [12, 20]], [[8, 12]]]
    assert list(visit.marks.values_list("at_seconds", "photo", "face")) == [
        (3, first.pk, face.pk),
        (9, second.pk, None),
    ]
    # The phone did not hear the answer and says it all again: nothing changes.
    assert make.send_chunk(client, visit, 0, data=b"late").status_code == 200
    assert make.send_finish(client, visit).status_code == 200
    assert visit.marks.count() == 2


def test_finish_saves_the_versions_on_screen(client, alice, visit):
    """docs/spec/display.md: the last one of each photo, and every change as a mark."""
    client.force_login(alice)
    first, second = (row.photo for row in visit.photos.all())
    face = first.faces.get()
    make.send_chunk(client, visit, 0)
    make.send_chunk(client, visit, 1, take=1)
    response = make.send_finish(
        client,
        visit,
        marks=[
            {"at": 1, "photo": first.pk, "face": None, "version": "original"},
            {"at": 3, "photo": first.pk, "face": face.pk, "version": None},
            {"at": 5, "photo": first.pk, "face": None, "version": None},
            {"at": 7, "photo": first.pk, "face": None, "version": "sepia"},
        ],
        versions={str(first.pk): "original", str(second.pk): ["color"]},
    )
    assert response.status_code == 200
    assert list(visit.marks.values_list("kind", "shown_kind")) == [
        ("version", "original"),
        ("face", ""),
        ("moment", ""),
        ("moment", ""),
    ]
    assert [row.shown_kind for row in visit.photos.all()] == ["original", ""]


def test_two_phones_are_never_mixed(client, alice, visit):
    client.force_login(alice)
    make.send_chunk(client, visit, 0)
    response = make.send_chunk(client, visit, 1, session="session-0002")
    assert response.status_code == 423 and "otro móvil" in response.json()["error"]
    assert list(visit_storage.chunks(visit)) == [0]


@pytest.mark.parametrize(
    "extra",
    [{"kind": "text/plain"}, {"data": b""}, {"session": "../x"}, {"take": "x"}],
)
def test_strange_chunks_are_refused(client, alice, visit, extra):
    client.force_login(alice)
    assert make.send_chunk(client, visit, 0, **extra).status_code == 400
    assert visit_storage.chunks(visit) == {}


@pytest.mark.parametrize(
    "extra",
    [
        {"chunks": 0},
        {"segments": [{"photo": 1}]},
        {"segments": [{"photo": 1, "start": "x", "end": 2}]},
        {"takes": "no"},
        {"marks": [3]},
    ],
)
def test_strange_endings_are_refused(client, alice, visit, extra):
    client.force_login(alice)
    make.send_chunk(client, visit, 0)
    make.send_chunk(client, visit, 1)
    assert make.send_finish(client, visit, **extra).status_code == 400
    visit.refresh_from_db()
    assert visit.status == "recording"


def test_a_big_chunk_is_read_with_its_own_limit(client, alice, visit, settings, monkeypatch):
    settings.DATA_UPLOAD_MAX_MEMORY_SIZE = 10
    client.force_login(alice)
    assert make.send_chunk(client, visit, 0, data=b"x" * 100).status_code == 200
    monkeypatch.setattr(visits, "MAX_CHUNK_BYTES", 50)
    assert make.send_chunk(client, visit, 1, data=b"x" * 100).status_code == 400


# --- Deleting and the list --------------------------------------------------------------


def _done(visit):
    """A finished visit with its recording, an accepted clip and another that was not."""
    key = visit_storage.new_key()
    path = visit_storage.path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"audio")
    kept, dropped = (
        PhotoStory.objects.create(
            photo=row.photo, status=status, audio_key=f"stories/{status}.m4a", duration_seconds=30
        )
        for row, status in zip(visit.photos.all(), ("ready", "draft"), strict=True)
    )
    for row, story in zip(visit.photos.all(), (kept, dropped), strict=True):
        row.story = story
        row.save()
    Visit.objects.filter(pk=visit.pk).update(status="done", audio_key=key, duration_seconds=1500)
    visit.refresh_from_db()
    return path, kept, dropped


def _clean_files():
    from scanner.services import deletion

    deletion.run_cleanups()


def test_deleting_the_recording_keeps_the_accepted_clips(alice, bob, visit):
    path, kept, dropped = _done(visit)
    with pytest.raises(PermissionDenied):
        visits.delete_recording(bob, visit)
    visits.delete_recording(alice, visit)
    _clean_files()
    assert not path.exists()
    assert PhotoStory.objects.filter(pk=kept.pk).exists()
    assert not PhotoStory.objects.filter(pk=dropped.pk).exists()
    visit.refresh_from_db()
    assert visit.audio_key == ""


def test_the_recording_is_not_deleted_before_the_review(alice, visit):
    _done(visit)
    visit.status = "review"
    visit.save()
    with pytest.raises(ValidationError):
        visits.delete_recording(alice, visit)


def test_deleting_the_visit_removes_its_files(alice, visit):
    visit_storage.save_chunk(visit, 0, 0, ".webm", b"x")
    folder = visit_storage.incoming_dir(visit)
    path, kept, dropped = _done(visit)
    visits.delete(alice, visit)
    assert FileCleanup.objects.filter(name=dropped.audio_key).exists()
    assert not FileCleanup.objects.filter(name=kept.audio_key).exists()
    _clean_files()
    assert not path.exists() and not folder.exists()
    assert not Visit.objects.exists()
    assert PhotoStory.objects.get() == kept


def test_the_list(client, alice, visit):
    _done(visit)
    make.ready(alice, None, [], status="draft")
    client.force_login(alice)
    body = client.get(reverse("visit_list")).content.decode()
    assert "Visita a José García" in body and "25 minutos" in body and "Terminada" in body
    assert "Seguir preparando" in body


def test_day_label():
    today = datetime.date(2026, 12, 24)
    assert visits.day_label(datetime.date(2026, 12, 23), today) == "23 de diciembre"
    assert "2025" in visits.day_label(datetime.date(2025, 12, 23), today)
    assert visits.day_label(timezone.now())


def test_an_admin_retries_from_where_it_stopped(alice, admin_user, visit):
    Visit.objects.filter(pk=visit.pk).update(status="failed", audio_key="visits/x.m4a")
    visit.refresh_from_db()
    with pytest.raises(PermissionDenied):
        visits.retry(alice, visit)
    visits.retry(admin_user, visit)
    visit.refresh_from_db()
    assert visit.status == "processing"


def test_a_person_merged_takes_their_visits(admin_user, visit, papa):
    from catalog.services import persons

    target = make.person("José García Pérez")
    persons.merge_persons(admin_user, papa, target)
    visit.refresh_from_db()
    assert visit.interviewee == target


def test_every_string_of_the_phone_is_filled(client, alice, visit):
    client.force_login(alice)
    texts = client.get(reverse("visit_detail", args=[visit.pk])).context["data"]["texts"]
    script = open("static/js/visit.js").read()
    used = set(re.findall(r"texts\.(\w+)", script))
    assert used and used <= set(texts)
