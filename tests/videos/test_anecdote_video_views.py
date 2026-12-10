"""Narrated anecdotes on screen (docs/spec/anecdote-videos.md, 1.1, 3.6, 4.3 and 5): the
three-step sheet, Galería → Anécdotas, the player, the «solution reached» beacon, the
video form with its confirmation and the video as a prize in the quiz."""

import random

import pytest
from django.urls import reverse
from django.utils import translation

from accounts.models import Role
from catalog.models import Anecdote, AnecdoteNarrationUpload, AnecdoteSeen, Person
from catalog.services import anecdote_people, narration, story_storage, vetoes
from gamification.models import QuizAttempt
from gamification.services import quiz
from tests.conftest import make_user
from tests.videos.conftest import make_photo
from videos.models import VideoJob

# The game as it was: with ANECDOTE_GAME on (story mode: test_anecdote_story_mode.py).
pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("anecdote_game")]
State = Anecdote.QuestionStatus
TEXT = "Aly se comió la empanada entera. Luego Aly dijo que había sido el perro del vecino."


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture
def aly():
    return Person.objects.create(display_name="Aly Gómez")


def narrated(author, protagonists, **extra):
    values = {
        "author": author,
        "text": TEXT,
        "narration_key": "stories/voice.m4a",
        "narration_seconds": 6.0,
        "narration_status": Anecdote.NarrationStatus.READY,
        "narration_words": [{"w": "aly", "s": 0.3, "e": 0.6}],
        "question": "¿Quién se comió la empanada entera?",
        "question_status": State.READY,
    } | extra
    anecdote = Anecdote.objects.create(**values)
    anecdote.protagonists.set(protagonists)
    return anecdote


def with_video(anecdote, **options):
    job = VideoJob.objects.create(
        source_type=VideoJob.SourceType.ANECDOTE,
        style=VideoJob.Style.ANECDOTE,
        anecdote=anecdote,
        title=anecdote.question,
        status=VideoJob.Status.DONE,
        video_key=f"videos/a{anecdote.pk}.mp4",
        thumbnail_key=f"videos/a{anecdote.pk}.jpg",
        options={"reveal_at": 21.5} | options,
    )
    Anecdote.objects.filter(pk=anecdote.pk).update(video=job)
    anecdote.refresh_from_db()
    return job


# ---------------------------------------------------------------------------
# Galería → Anécdotas (5)
# ---------------------------------------------------------------------------


def test_three_tabs_new_anecdote_button_and_no_menu_entry(client, aly):
    user = make_user("bruno")
    client.force_login(user)
    page = client.get(reverse("anecdote_list")).content.decode()
    assert 'aria-label="Fotos, eventos o anécdotas"' in page
    assert f'href="{reverse("anecdote_list")}" aria-current="page"' in page
    assert 'class="fab"' in page and "Nueva anécdota" in page
    assert 'class="menu-item" href="/anecdotes/"' not in page
    gallery = client.get(reverse("gallery")).content.decode()
    assert "Subir" in gallery and "Nueva anécdota" not in gallery


def test_empty_says_tell_the_first(client):
    client.force_login(make_user("bruno"))
    page = client.get(reverse("anecdote_list")).content.decode()
    assert "Aún no hay anécdotas en vídeo. ¡Cuenta la primera!" in page


def test_only_anecdotes_with_a_video_newest_first_and_the_filters(client, aly):
    author, viewer = make_user("autora"), make_user("bruno")
    old = narrated(author, [aly], question="¿Quién fue al mercado?")
    new = narrated(viewer, [aly], question="¿Quién rompió el jarrón?")
    without = narrated(author, [aly], question="¿Quién cantó?")
    old_job, new_job = with_video(old), with_video(new)
    VideoJob.objects.filter(pk=old_job.pk).update(finished_at="2026-01-01T10:00Z")
    VideoJob.objects.filter(pk=new_job.pk).update(finished_at="2026-02-01T10:00Z")
    client.force_login(viewer)
    page = client.get(reverse("anecdote_list")).content.decode()
    assert page.index("¿Quién rompió el jarrón?") < page.index("¿Quién fue al mercado?")
    assert "¿Quién cantó?" not in page  # no video (and not the viewer's)
    assert page.count('class="anecdote-new-dot"') == 1  # their own one is complete
    unseen = client.get(reverse("anecdote_list") + "?filter=unseen").content.decode()
    assert "¿Quién fue al mercado?" in unseen and "¿Quién rompió el jarrón?" not in unseen
    mine = client.get(reverse("anecdote_list") + "?filter=mine").content.decode()
    assert "¿Quién rompió el jarrón?" in mine and "¿Quién fue al mercado?" not in mine
    assert without.pk  # in preparation for its author only


def test_preparing_only_for_the_author_and_administrators(client, aly):
    author = make_user("autora")
    narrated(author, [aly], question="¿Quién cantó?")
    Anecdote.objects.create(
        author=author, text=TEXT, question="¿Quién bailó?", question_status=State.READY
    )
    client.force_login(make_user("bruno"))
    assert "En preparación" not in client.get(reverse("anecdote_list")).content.decode()
    client.force_login(author)
    page = client.get(reverse("anecdote_list")).content.decode()
    assert "En preparación" in page
    assert "Sin narrar" in page and "Narrarla" in page
    assert "Falta una foto" in page  # narrated, but no photo with Aly
    admin = make_user("admin", role=Role.ADMIN)
    client.force_login(admin)
    assert "¿Quién bailó?" in client.get(reverse("anecdote_list")).content.decode()


def test_a_ready_one_says_tonight_and_can_be_made_now(client, aly):
    author = make_user("autora")
    make_photo(year=1990, faces=[(10, 10, 50, 50, aly)])
    anecdote = narrated(author, [aly])
    client.force_login(author)
    page = client.get(reverse("anecdote_list")).content.decode()
    assert "Vídeo esta noche" in page
    assert reverse("anecdote_video_form", args=[anecdote.pk]) in page


def test_vetoed_protagonists_never_show(client, aly):
    anecdote = narrated(make_user("autora"), [aly])
    job = with_video(anecdote)
    viewer = make_user("bruno")
    vetoes.veto(viewer, aly)
    client.force_login(viewer)
    assert anecdote.question not in client.get(reverse("anecdote_list")).content.decode()
    player = reverse("anecdote_video_player", args=[anecdote.pk])
    assert client.get(player).status_code == 404
    assert client.get(reverse("video_thumbnail", args=[job.pk])).status_code == 404


# ---------------------------------------------------------------------------
# The player and the solution (3.6)
# ---------------------------------------------------------------------------


def test_protagonists_only_once_complete(client, aly):
    author = make_user("autora")
    anecdote = narrated(author, [aly])
    with_video(anecdote)
    viewer = make_user("bruno")
    client.force_login(viewer)
    url = reverse("anecdote_video_player", args=[anecdote.pk])
    page = client.get(url).content.decode()
    assert 'data-reveal-at="21.5"' in page
    assert "Aly Gómez" not in page and "anecdote-player-after" not in page
    seen = client.post(reverse("anecdote_video_seen", args=[anecdote.pk]))
    assert seen.status_code == 204
    assert AnecdoteSeen.objects.get(user=viewer, anecdote=anecdote).source == "video"
    after = client.get(url + "?part=after").content.decode()
    assert "Aly Gómez" in after
    # The card loses its «Nuevo» dot.
    assert 'class="anecdote-new-dot"' not in client.get(reverse("anecdote_list")).content.decode()


def test_the_narration_audio_only_complete_and_with_a_session(client, aly, data_dirs):
    author = make_user("autora")
    anecdote = narrated(author, [aly])
    path = story_storage.path(anecdote.narration_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\0" * 64)
    url = reverse("anecdote_narration_audio", args=[anecdote.pk])
    assert client.get(url).status_code == 302  # to the login
    client.force_login(make_user("bruno"))
    assert client.get(url).status_code == 404
    client.force_login(author)
    assert client.get(url).status_code == 200


# ---------------------------------------------------------------------------
# «Nueva anécdota» in three steps (1.1)
# ---------------------------------------------------------------------------


def test_the_new_sheet_has_three_steps_and_no_dictation(client, aly):
    client.force_login(make_user("autora"))
    page = client.get(reverse("anecdote_form") + f"?person={aly.pk}").content.decode()
    assert 'data-tell-step="1"' in page and 'data-tell-step="2"' in page
    assert 'data-tell-step="3"' in page and "data-dictate" not in page
    assert "¿Quién la cuenta?" in page and 'data-max-seconds="240"' in page
    assert f'name="persons" value="{aly.pk}"' in page


def test_no_publishing_without_a_narration(client, aly):
    author = make_user("autora")
    client.force_login(author)
    data = {"persons": [aly.pk], "text": TEXT, "teller": "me", "confirm": "1"}
    page = client.post(reverse("anecdote_save"), data).content.decode()
    assert "Cuéntala en voz alta antes de publicarla." in page
    assert 'data-step="1"' in page and not Anecdote.objects.exists()
    # Another user's upload does not count either.
    other = AnecdoteNarrationUpload.objects.create(user=make_user("x"), incoming_name="o.m4a")
    client.post(reverse("anecdote_save"), data | {"narration_upload": other.pk})
    assert not Anecdote.objects.exists()


def test_no_publishing_without_protagonists_comes_back_to_step_two(client):
    author = make_user("autora")
    upload = AnecdoteNarrationUpload.objects.create(user=author, incoming_name="n.m4a")
    client.force_login(author)
    data = {"text": TEXT, "teller": "me", "narration_upload": upload.pk}
    page = client.post(reverse("anecdote_save"), data).content.decode()
    assert "Elige al menos un protagonista." in page and 'data-step="2"' in page


def fake_receive(monkeypatch, text):
    def receive(user, uploaded):
        return AnecdoteNarrationUpload.objects.create(
            user=user, incoming_name="n.m4a", seconds=42, text=text, words=[]
        )

    monkeypatch.setattr(narration, "receive", receive)


def test_the_narration_gives_the_text_and_the_people(client, aly, monkeypatch):
    monkeypatch.setattr(anecdote_people, "classify", lambda text, detected: None)  # no AI
    fake_receive(monkeypatch, "Volvíamos de fiesta Aly y Toñito y había una empanada.")
    client.force_login(make_user("autora"))
    response = client.post(reverse("anecdote_narration"), {"audio": b"x"})
    answer = response.json()
    assert answer["stt"] and answer["text"].startswith("Volvíamos")
    assert answer["upload"] == AnecdoteNarrationUpload.objects.get().pk
    people = answer["people"]["protagonists"]
    assert people == [{"id": aly.pk, "name": "Aly Gómez", "avatar": None, "how": "dijiste «Aly»"}]
    assert {"said": "Toñito"} in answer["people"]["unknown"]
    assert f'name="persons" value="{aly.pk}"' in answer["html"]
    assert "«Toñito» no está en el catálogo" in answer["html"]


def test_without_stt_steps_two_and_three_are_by_hand(client, monkeypatch):
    fake_receive(monkeypatch, "")
    client.force_login(make_user("autora"))
    answer = client.post(reverse("anecdote_narration"), {"audio": b"x"}).json()
    assert not answer["stt"] and answer["text"] == ""
    assert "No se ha podido pasar a texto: elige tú a los protagonistas." in answer["html"]


def test_a_too_short_recording_says_why(client, monkeypatch):
    from django.core.exceptions import ValidationError

    def short(user, uploaded):
        raise ValidationError("La grabación es muy corta: cuéntala en al menos 10 segundos.")

    monkeypatch.setattr(narration, "receive", short)
    client.force_login(make_user("autora"))
    response = client.post(reverse("anecdote_narration"), {"audio": b"x"})
    assert response.status_code == 400 and "muy corta" in response.json()["error"]


def test_renarrating_keeps_the_text_unless_asked(client, aly):
    author = make_user("autora")
    anecdote = narrated(author, [aly])
    upload = AnecdoteNarrationUpload.objects.create(
        user=author, incoming_name="n2.m4a", text="Aly se comió la empanada gigante. " * 3
    )
    client.force_login(author)
    url = reverse("anecdote_narrate", args=[anecdote.pk])
    client.post(url, {"narration_upload": upload.pk})
    anecdote.refresh_from_db()
    assert anecdote.text == TEXT and anecdote.narration_incoming == "n2.m4a"
    upload = AnecdoteNarrationUpload.objects.create(
        user=author, incoming_name="n3.m4a", text="Aly se comió la empanada gigante. " * 3
    )
    client.post(url, {"narration_upload": upload.pk, "replace_text": "1"})
    anecdote.refresh_from_db()
    assert anecdote.text.startswith("Aly se comió la empanada gigante.")
    client.force_login(make_user("bruno"))
    other = AnecdoteNarrationUpload.objects.create(user=make_user("y"), incoming_name="z.m4a")
    assert client.get(reverse("anecdote_narrate_form", args=[anecdote.pk])).status_code == 403
    client.post(url, {"narration_upload": other.pk})
    anecdote.refresh_from_db()
    assert anecdote.narration_incoming == "n3.m4a"


# ---------------------------------------------------------------------------
# Creating and replacing the video (4.3)
# ---------------------------------------------------------------------------


def test_replacing_needs_replace_or_answers_409(client, aly):
    author = make_user("autora")
    make_photo(year=1990, faces=[(10, 10, 50, 50, aly)])
    anecdote = narrated(author, [aly])
    url = reverse("anecdote_video_form", args=[anecdote.pk])
    client.force_login(make_user("bruno"))
    assert client.get(url).status_code == 403
    client.force_login(author)
    assert client.get(url).status_code == 200
    response = client.post(url, {"format": "vertical", "pause": "8", "music": "none"})
    assert response.status_code == 302
    job = VideoJob.objects.get(anecdote=anecdote)
    assert job.options["format"] == "vertical" and job.options["pause"] == 8
    VideoJob.objects.filter(pk=job.pk).update(status=VideoJob.Status.DONE, video_key="v.mp4")
    Anecdote.objects.filter(pk=anecdote.pk).update(video=job)
    page = client.get(url).content.decode()
    assert "Ya hay un vídeo de esta anécdota. El nuevo lo sustituirá" in page  # data-confirm
    response = client.post(url, {"music": "none"})
    assert response.status_code == 409
    assert 'name="replace" value="1"' in response.content.decode()
    assert VideoJob.objects.filter(anecdote=anecdote).count() == 1
    response = client.post(url, {"music": "none", "replace": "1"})
    assert response.status_code == 302
    assert VideoJob.objects.filter(anecdote=anecdote).count() == 2


def test_the_page_says_why_there_is_no_video_and_when_it_is_outdated(client, aly):
    author = make_user("autora")
    anecdote = narrated(author, [aly])
    client.force_login(author)
    page = client.get(reverse("anecdote_detail", args=[anecdote.pk])).content.decode()
    assert "Para el vídeo hace falta al menos una foto" in page
    make_photo(year=1990, faces=[(10, 10, 50, 50, aly)])
    with_video(anecdote)
    page = client.get(reverse("anecdote_detail", args=[anecdote.pk])).content.decode()
    assert "Hay cambios desde que se hizo el vídeo." in page  # the fingerprint differs
    assert "Rehacer el vídeo" in page
    client.force_login(make_user("bruno"))
    page = client.get(reverse("anecdote_detail", args=[anecdote.pk])).content.decode()
    assert "Rehacer el vídeo" not in page and "Hay cambios" not in page


def test_why_a_video_has_no_music_only_for_its_author_and_administrators(client, aly):
    author = make_user("autora")
    anecdote = narrated(author, [aly])
    job = with_video(anecdote)
    notice = "No hay canciones en las playlists: el vídeo se generó sin música."
    VideoJob.objects.filter(pk=job.pk).update(notice=notice)
    detail = reverse("anecdote_detail", args=[anecdote.pk])
    client.force_login(author)
    assert notice in client.get(detail).content.decode()
    assert notice in client.get(reverse("anecdote_list")).content.decode()  # its ⋮ menu
    client.force_login(make_user("admin", role=Role.ADMIN))
    assert notice in client.get(detail).content.decode()
    client.force_login(make_user("bruno"))
    assert notice not in client.get(detail).content.decode()
    assert notice not in client.get(reverse("anecdote_list")).content.decode()


def test_the_video_form_warns_only_without_any_song(client, aly, monkeypatch):
    """Without songs in the fallback tags, «Automática» says it takes one of the general
    list (3.7); the warning is only for no songs at all."""
    from videos.services import anecdote_jobs, music

    song = music.Song(id="s1", title="T", artist="A", duration=60)
    general = music.Library(available=True, general=[song])
    monkeypatch.setattr(music, "library", lambda *a, **k: general)
    author = make_user("autora")
    anecdote = narrated(author, [aly])
    client.force_login(author)
    page = client.get(reverse("anecdote_video_form", args=[anecdote.pk])).content.decode()
    assert "Una canción de la lista general." in page
    assert "no tienen canciones" not in page
    assert "Ir a la música" not in page  # only administrators may go there
    tagged = music.Library(available=True, by_tag={music.normalize("Divertido"): [song]})
    assert anecdote_jobs.music_warning(tagged) == ""
    empty = music.Library(available=True)
    assert anecdote_jobs.music_warning(empty) == "No hay canciones: el vídeo saldrá sin música."
    assert anecdote_jobs.music_warning(music.Library(available=False)) == ""


def test_anecdote_videos_stay_out_of_the_videos_list(client, aly):
    anecdote = narrated(make_user("autora"), [aly])
    with_video(anecdote)
    client.force_login(make_user("bruno"))
    assert anecdote.question not in client.get(reverse("video_list")).content.decode()


# ---------------------------------------------------------------------------
# The quiz: the video as a prize (3.6)
# ---------------------------------------------------------------------------


def play(client, user, anecdote, scored, right):
    question = quiz._anecdote_question(anecdote, random.Random(1), quiz._AnecdoteContext())
    attempt = QuizAttempt.objects.create(
        user=user, kind=QuizAttempt.Kind.ANECDOTES, questions=[question], scored=scored
    )
    client.get(reverse("quiz_play", args=[attempt.pk]))
    answer = question["answer"]
    if not right:
        answer = next(i for i in range(len(question["options"])) if i != answer)
    response = client.post(reverse("quiz_answer", args=[attempt.pk]), {"option": answer})
    return response.content.decode()


def test_watch_the_video_only_after_a_right_answer(client, aly):
    others = [Person.objects.create(display_name=n) for n in ("Bea", "Carlos", "Dani", "Eva")]
    anecdote = narrated(make_user("autora"), [aly])
    with_video(anecdote)
    player = reverse("anecdote_video_player", args=[anecdote.pk])
    assert others
    viewer = make_user("bruno")
    client.force_login(viewer)
    assert player in play(client, viewer, anecdote, scored=True, right=True)
    assert player not in play(client, viewer, anecdote, scored=True, right=False)
    assert player not in play(client, viewer, anecdote, scored=False, right=True)  # «Adivinar»
