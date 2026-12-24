"""The new Inicio (docs/spec/home.md)."""

import datetime

import numpy as np
import pytest
from django.urls import reverse
from django.utils import timezone

from catalog.models import (
    Face,
    HomeMemory,
    Person,
    Photo,
    Proposal,
    Question,
    Scan,
    UnnamedFaceGroup,
)
from catalog.services import home, life_dates, questions, vetoes
from scanner.services.embeddings import to_bytes
from tests.conftest import make_user

pytestmark = pytest.mark.django_db

TODAY = datetime.date(2026, 12, 7)


@pytest.fixture
def album(db):
    """Six catalogued photos with a known face each: two on 7 December (1979, 1990), one
    in December 1985, three in other months; and one pending photo."""
    scan = Scan.objects.create(reviewed=True, sha256="h" * 64, file_name="h.jpg")
    people = [Person.objects.create(display_name=n) for n in ("Sonia", "Carmen", "Pedro")]
    dates = [
        datetime.date(1979, 12, 7),
        datetime.date(1990, 12, 7),
        datetime.date(1985, 12, 20),
        datetime.date(1970, 3, 1),
        datetime.date(1975, 6, 1),
        datetime.date(1999, 9, 9),
    ]
    photos = []
    for index, day in enumerate(dates):
        photo = Photo.objects.create(
            scan=scan,
            file_name=f"h{index}.jpg",
            index=index,
            width=800,
            height=600,
            status=Photo.Status.CATALOGED,
            date_value=day,
            date_precision=Photo.DatePrecision.EXACT,
        )
        Face.objects.create(photo=photo, x=10, y=10, w=50, h=50, person=people[index % 3])
        photos.append(photo)
    pending = Photo.objects.create(scan=scan, file_name="hp.jpg", index=9, width=800, height=600)
    return people, photos, pending


# ---------------------------------------------------------------------------
# Recuerdo del día
# ---------------------------------------------------------------------------


def test_the_same_day_and_month_first_and_stable_for_the_day(album, alice):
    people, photos, pending = album
    memory = home.memory_for(alice, TODAY)
    assert memory["photo"] in photos[:2]
    assert memory["when"].startswith("Hace ")
    assert home.memory_for(alice, TODAY)["photo"] == memory["photo"]  # reloading
    assert HomeMemory.objects.filter(user=alice).count() == 1


def test_then_the_same_month_then_any(album, alice):
    people, photos, pending = album
    for days, photo in enumerate(photos[:2], start=3):
        HomeMemory.objects.create(
            user=alice, photo=photo, shown_on=TODAY - datetime.timedelta(days=days)
        )
    assert home.memory_for(alice, TODAY)["photo"] == photos[2]  # December 1985
    HomeMemory.objects.filter(user=alice, shown_on=TODAY).delete()
    HomeMemory.objects.create(
        user=alice, photo=photos[2], shown_on=TODAY - datetime.timedelta(days=2)
    )
    assert home.memory_for(alice, TODAY)["photo"] in photos[3:]


def test_never_repeated_in_60_days_nor_uncatalogued_nor_vetoed(album, alice):
    people, photos, pending = album
    vetoes.veto(alice, people[1])  # Carmen: photos 1 and 4
    alice.refresh_from_db()
    seen = set()
    for offset in range(5):
        day = TODAY + datetime.timedelta(days=offset)
        memory = home.memory_for(alice, day)
        if memory and not memory["first"]:
            seen.add(memory["photo"].pk)
    assert pending.pk not in seen
    assert not seen & {photos[1].pk, photos[4].pk}
    assert len(seen) == 4  # never the same one twice


def test_new_installation_messages(alice, photo):
    assert home.memory_for(alice, TODAY) is None  # nothing catalogued: welcome
    Photo.objects.filter(pk=photo.pk).update(status=Photo.Status.CATALOGED)
    memory = home.memory_for(alice, TODAY)
    assert memory["first"] and memory["photo"] == photo


# ---------------------------------------------------------------------------
# Tu siguiente paso
# ---------------------------------------------------------------------------


def test_questions_first_then_repeated_faces_then_pending_photos(album, alice, bob, client):
    people, photos, pending = album
    unnamed = Face.objects.create(photo=pending, x=100, y=100, w=60, h=60)
    UnnamedFaceGroup.objects.create(face=unnamed, photo_count=14)
    question = questions.ask(
        bob, photos[0], Question.Topic.GENERAL, "¿Quién es?", recipients=[alice]
    )
    step = home.next_step(alice)
    assert step["kind"] == "question" and step["question"] == question
    step = home.next_step(alice, {f"q{question.pk}"})
    assert step["kind"] == "face" and step["count"] == 14
    step = home.next_step(alice, {f"q{question.pk}", f"f{unnamed.pk}"})
    assert step["kind"] == "photo" and step["photo"] == pending
    assert "Le falta" in step["missing"]
    Photo.objects.filter(pk=pending.pk).update(status=Photo.Status.CATALOGED)
    assert home.next_step(alice, {f"q{question.pk}", f"f{unnamed.pk}"})["kind"] == "game"


def test_another_one_skips_it_for_the_day(album, alice, client):
    people, photos, pending = album
    other = Photo.objects.create(scan=pending.scan, file_name="ho.jpg", index=10, width=8, height=6)
    client.force_login(alice)
    html = client.get(reverse("home")).content.decode()
    assert f'name="skip" value="p{pending.pk}"' in html
    html = client.post(reverse("home_next_step"), {"skip": f"p{pending.pk}"}).content.decode()
    assert f'value="p{other.pk}"' in html and f"p{pending.pk}" not in html
    assert f'value="p{other.pk}"' in client.get(reverse("home")).content.decode()


def test_a_face_with_an_open_proposal_is_not_offered(album, alice, bob):
    people, photos, pending = album
    unnamed = Face.objects.create(photo=pending, x=100, y=100, w=60, h=60)
    UnnamedFaceGroup.objects.create(face=unnamed, photo_count=3)
    Proposal.objects.create(
        photo=pending, face=unnamed, kind=Proposal.Kind.FACE_IDENTITY, person=people[0], author=bob
    )
    assert home.next_step(alice)["kind"] == "photo"


def test_the_worker_ranks_the_faces_without_a_name(album):
    people, photos, pending = album
    rng = np.random.default_rng(0)
    base = rng.normal(size=128).astype(np.float32)
    scan = pending.scan
    faces = []
    for index in range(4):  # the same face in 4 photos
        photo = Photo.objects.create(
            scan=scan, file_name=f"u{index}.jpg", index=20 + index, width=8, height=6
        )
        vector = base + rng.normal(scale=0.05, size=128).astype(np.float32)
        faces.append(
            Face.objects.create(photo=photo, x=1, y=1, w=5, h=5, embedding=to_bytes(vector))
        )
    loner = Face.objects.create(
        photo=pending,
        x=1,
        y=1,
        w=5,
        h=5,
        embedding=to_bytes(rng.normal(size=128).astype(np.float32)),
    )
    assert home.refresh_unnamed_groups() == 4
    counts = dict(UnnamedFaceGroup.objects.values_list("face_id", "photo_count"))
    assert set(counts) == {f.pk for f in faces} and set(counts.values()) == {3}
    assert loner.pk not in counts


def test_the_votes_line_only_when_there_are_votes(album, alice, bob, client):
    people, photos, pending = album
    client.force_login(alice)
    assert "esperan tu voto" not in client.get(reverse("home")).content.decode()
    face = Face.objects.create(photo=pending, x=100, y=100, w=60, h=60)
    Proposal.objects.create(
        photo=pending, face=face, kind=Proposal.Kind.FACE_IDENTITY, person=people[0], author=bob
    )
    assert "espera tu voto" in client.get(reverse("home")).content.decode()


# ---------------------------------------------------------------------------
# Cumpleaños, Entre todos, Jugar, décadas
# ---------------------------------------------------------------------------


def test_birthdays_only_that_day_and_before_the_memory(album, alice, client):
    people, photos, pending = album
    today = timezone.localdate()
    carmen = people[1]
    carmen.birth_date = today.replace(year=1941)
    carmen.birth_precision = "day"
    carmen.save()
    client.force_login(alice)
    html = client.get(reverse("home")).content.decode()
    assert "Hoy cumple" in html
    # On desktop the birthdays go to the side column; the CSS order puts them first on mobile.
    assert html.split('id="birthdays"', 1)[0].rsplit("home-slot", 1)[1].count('--o: 1"') == 1
    assert html.split("home-memory", 1)[0].rsplit("home-slot", 1)[1].count('--o: 2"') == 1
    assert f"{reverse('gallery')}?person={carmen.pk}" in html  # no video: «Ver sus fotos»
    carmen.birth_date = today.replace(year=1941) + datetime.timedelta(days=3)
    carmen.save()
    assert 'id="birthdays"' not in client.get(reverse("home")).content.decode()


def test_upcoming_birthdays_moved_to_persons(album, alice, client):
    people, photos, pending = album
    today = timezone.localdate()
    carmen = people[1]
    carmen.birth_date = (today + datetime.timedelta(days=3)).replace(year=1941)
    carmen.birth_precision = "day"
    carmen.save()
    client.force_login(alice)
    html = client.get(reverse("persons") + "?filter=birthdays").content.decode()
    assert "Carmen" in html and "dentro de 3 días" in html
    assert life_dates.age_on(carmen, today + datetime.timedelta(days=3)) == today.year - 1941


def test_together_and_the_level_only_for_collaborators(album, alice, superadmin, client):
    people, photos, pending = album
    client.force_login(alice)
    html = client.get(reverse("home")).content.decode()
    assert "<strong>6</strong> de 7 fotos catalogadas" in html
    assert "todavía nada" in html and 'class="together-me"' in html
    client.force_login(superadmin)
    assert 'class="together-me"' not in client.get(reverse("home")).content.decode()


def test_week_faces(album, alice, bob):
    people, photos, pending = album
    face = photos[0].faces.get()
    Proposal.objects.create(
        photo=photos[0],
        face=face,
        kind=Proposal.Kind.FACE_IDENTITY,
        person=people[0],
        author=bob,
        status=Proposal.Status.ACCEPTED,
        decided_at=timezone.now(),
    )
    assert home.together()["week_faces"] == 1


@pytest.mark.usefixtures("anecdote_game")
def test_games_hooks(album, alice, bob):
    people, photos, pending = album
    cards = {card["key"]: card for card in home.games(alice)}
    assert cards["questions"]["hook"] == "Ninguna pendiente"
    assert cards["anecdotes"]["hook"] == "Faltan 10 para empezar"
    assert "quiz" in cards and "hidden" not in cards  # not enough identified people


def test_decades(album):
    cards = home.decades(TODAY)
    assert [c["decade"] for c in cards] == [1970, 1980, 1990]
    assert [c["count"] for c in cards] == [3, 1, 2]
    assert home.decades(TODAY) == cards  # the same cover all day
    assert home.decade_label(1970) == "Años 70"


def test_empty_sections_are_hidden(alice, client):
    client.force_login(alice)
    html = client.get(reverse("home")).content.decode()
    assert "Bienvenida a PhotoTag" in html
    for section in ("Vídeos nuevos", "Historias recientes", "Explorar por décadas"):
        assert section not in html


def test_a_bounded_number_of_queries(album, alice, client, django_assert_max_num_queries):
    client.force_login(alice)
    client.get(reverse("home"))  # fills the caches and today's memory
    # Session, menu and avatars included, and the feature usage's single upsert; the faces
    # of the decade covers and of the next step's photo, for their focal points; and the
    # versions of the two large photos, for their switch (docs/spec/display.md).
    with django_assert_max_num_queries(25):
        client.get(reverse("home"))


def test_reproducible_for_everyone_else(album, alice, bob):
    """Each user gets their own memory, with their own seed."""
    assert home.memory_for(alice, TODAY) and home.memory_for(bob, TODAY)
    assert HomeMemory.objects.count() == 2
    assert make_user("carol9") is not None


# ---------------------------------------------------------------------------
# The memory frames the faces (docs/spec/home.md)
# ---------------------------------------------------------------------------


def test_the_memory_is_framed_on_the_faces(album, alice, client):
    client.force_login(alice)
    memory = home.memory_for(alice)
    photo = memory["photo"]
    assert memory["focal"] == "5% 5%"  # the face at the top left (clamped)
    html = client.get(reverse("home")).content.decode()
    assert f"object-position: {memory['focal']}" in html
    assert "memory-backdrop" not in html  # a landscape photo: no blurred background
    Photo.objects.filter(pk=photo.pk).update(width=600, height=800)
    HomeMemory.objects.filter(user=alice).update(photo=photo)
    from django.core.cache import cache

    cache.clear()
    html = client.get(reverse("home")).content.decode()
    assert 'class="memory-card portrait"' in html
    assert 'class="memory-backdrop"' in html


def test_a_new_image_version_recomputes_the_focal_point(album, alice):
    memory = home.memory_for(alice, TODAY)
    photo = memory["photo"]
    Face.objects.filter(photo=photo).update(x=700, y=500)  # a re-crop moved the face
    assert home.memory_for(alice, TODAY)["focal"] == memory["focal"]  # cached
    Photo.objects.filter(pk=photo.pk).update(image_version=photo.image_version + 1)
    assert home.memory_for(alice, TODAY)["focal"] != memory["focal"]
