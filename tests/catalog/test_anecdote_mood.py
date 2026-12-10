"""The tone of each anecdote and «Usar lo que contaste» (docs/spec/anecdote-videos.md, 1.3,
3.5 and 3.7): the text AI guesses the tone with everyone's names hidden, or the author
chooses it; the tone picks the song of the video; the narration's transcript, with the
names spelled as in the catalogue, can become the text."""

from pathlib import Path

import pytest
from django.urls import reverse
from django.utils import timezone, translation

from accounts.models import AuditLog, Role
from catalog.models import Anecdote, Person, PersonNickname
from catalog.services import anecdote_mood, anecdote_question, anecdotes, narration
from catalog.services.names import name_key
from scanner.services import text_ai as engines
from tests.catalog.test_anecdote_question import TextFake
from tests.conftest import make_user
from videos.models import VideoJob
from videos.services import anecdote_jobs, music, runner
from videos.services.sources import anecdote as video_source

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("moods")]

STORY = (
    "Volvían de fiesta Josefa y Luis y al entrar en la cocina vieron una empanada de carne "
    "del tamaño de la bandeja del horno. La empanada no llegó viva al día siguiente."
)
TOLD = (
    "Aquel verano Mariví nos llevó al pueblo en el coche rojo y por el camino se nos "
    "pinchó una rueda delante de la casa de los Campos."
)
Source = Anecdote.QuestionSource


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture
def engine(settings):
    from catalog.services import text_ai

    settings.GEMINI_MONTHLY_BUDGET_USD = 5
    provider = TextFake()
    engines.use_engine(provider)
    text_ai.refresh_status()
    yield provider
    engines.use_engine(None)


@pytest.fixture
def family(db):
    pepa = Person.objects.create(display_name="Josefa García", honorific="Tita")
    PersonNickname.objects.create(person=pepa, text="Pepa", text_key=name_key("Pepa"))
    luis = Person.objects.create(display_name="Luis Pérez")
    return pepa, luis


@pytest.fixture
def author(db):
    return make_user("alicia")


def write(user, protagonists, text=STORY):
    return anecdotes.create(user, **anecdotes.clean([p.pk for p in protagonists], text))


def library(**tags):
    song = music.Song(id="g1", title="General", artist="A", duration=60)
    by_tag = {
        music.normalize(tag): [music.Song(id=f"t{i}", title=tag, artist="A", duration=60)]
        for i, tag in enumerate(tags.get("tags", []))
    }
    return music.Library(available=True, general=[song], by_tag=by_tag)


# ---------------------------------------------------------------------------
# Guessing the tone (worker)
# ---------------------------------------------------------------------------


def test_publishing_queues_the_tone_and_the_worker_saves_a_valid_answer(engine, family, author):
    anecdote = write(author, family)
    assert anecdote.mood_text_hash == anecdote_mood.PENDING
    engine.answers = ["  nostalgico. "]  # without capital nor accent
    assert anecdote_mood.run_pending(engine) == 1
    anecdote.refresh_from_db()
    assert anecdote.mood == "nostalgico" and anecdote.mood_source == Source.AI
    assert anecdote.mood_text_hash == anecdote_question.text_hash(anecdote.text)
    assert "Divertido, Emotivo, Nostálgico, Tierno, Aventura" in engine.systems[0]
    assert anecdote_mood.describe(anecdote) == "Tono: Nostálgico (lo eligió la IA)"


def test_what_is_sent_has_no_names_of_the_catalogue(engine, family, author):
    write(author, family)
    engine.answers = ["Divertido"]
    anecdote_mood.run_pending(engine)
    for name in ("Josefa", "Luis", "Pepa"):
        assert name not in engine.prompts[0]


def test_an_invalid_answer_is_retried_once_and_then_left_empty(engine, family, author):
    anecdote = write(author, family)
    engine.answers = ["Melancólico", "Pues yo diría que épico"]
    anecdote_mood.run_pending(engine)
    anecdote.refresh_from_db()
    assert anecdote.mood == ""
    assert anecdote.mood_text_hash == anecdote_question.text_hash(anecdote.text)  # not again
    assert anecdote_mood.CORRECTION in engine.prompts[1]
    assert anecdote_mood.run_pending(engine) == 0 and len(engine.prompts) == 2


def test_the_tone_counts_for_the_daily_maximum(engine, family, author):
    anecdote = write(author, family)
    Anecdote.objects.filter(pk=anecdote.pk).update(
        question_attempts=anecdote_question.DAILY_MAX,
        question_attempts_on=timezone.localdate(),
    )
    assert anecdote_mood.run_pending(engine) == 0
    assert engine.prompts == []
    engine.answers = ["Tierno"]
    Anecdote.objects.filter(pk=anecdote.pk).update(question_attempts=0)
    anecdote_mood.run_pending(engine)
    anecdote.refresh_from_db()
    assert anecdote.question_attempts == 1


def test_without_engine_nothing_is_asked(family, author):
    engines.use_engine(None)
    anecdote = write(author, family)
    assert anecdote_question.run_pending() == 0
    anecdote.refresh_from_db()
    assert anecdote.mood == "" and anecdote.mood_text_hash == anecdote_mood.PENDING


def test_without_tones_configured_nothing_is_queued(settings, engine, family, author):
    settings.ANECDOTE_MOODS = []
    anecdote = write(author, family)
    assert anecdote.mood_text_hash != anecdote_mood.PENDING
    assert anecdote_mood.run_pending(engine) == 0


def test_the_authors_tone_is_never_overwritten(engine, family, author):
    anecdote = write(author, family)
    assert anecdote_mood.apply_posted(author, anecdote, "tierno")
    anecdote.refresh_from_db()
    assert (anecdote.mood, anecdote.mood_source) == ("tierno", Source.AUTHOR)
    assert anecdote_mood.run_pending(engine) == 0
    anecdotes.edit(author, anecdote, **anecdotes.clean([p.pk for p in family], STORY + " Fin."))
    anecdote.refresh_from_db()
    assert anecdote.mood == "tierno" and anecdote_mood.run_pending(engine) == 0
    assert anecdote_mood.describe(anecdote) == "Tono: Tierno (elegido a mano)"


def test_no_tone_by_hand_and_back_to_the_ai(engine, family, author):
    anecdote = write(author, family)
    anecdote_mood.apply_posted(author, anecdote, anecdote_mood.NONE)
    anecdote.refresh_from_db()
    assert (anecdote.mood, anecdote.mood_source) == ("", Source.AUTHOR)
    assert anecdote_mood.form_value(anecdote) == anecdote_mood.NONE
    anecdote_mood.apply_posted(author, anecdote, "")
    anecdote.refresh_from_db()
    assert anecdote.mood_source == Source.AI
    assert anecdote.mood_text_hash == anecdote_mood.PENDING


def test_changing_the_text_guesses_an_ai_tone_again(engine, family, author):
    anecdote = write(author, family)
    engine.answers = ["Divertido"]
    anecdote_mood.run_pending(engine)
    anecdote.refresh_from_db()
    anecdotes.edit(author, anecdote, **anecdotes.clean([p.pk for p in family], STORY + " Fin."))
    anecdote.refresh_from_db()
    assert anecdote.mood_text_hash == anecdote_mood.PENDING
    engine.answers = ["Emotivo"]
    anecdote_mood.run_pending(engine)
    anecdote.refresh_from_db()
    assert anecdote.mood == "emotivo"


def test_the_command_queues_the_anecdotes_without_a_tone(settings, family, author):
    from django.core.management import call_command

    settings.ANECDOTE_MOODS = []
    anecdote = write(author, family)
    settings.ANECDOTE_MOODS = ["Divertido", "Tierno"]
    call_command("anecdote_questions", "--moods", "--dry-run")
    anecdote.refresh_from_db()
    assert anecdote.mood_text_hash != anecdote_mood.PENDING
    call_command("anecdote_questions", "--moods")
    anecdote.refresh_from_db()
    assert anecdote.mood_text_hash == anecdote_mood.PENDING


# ---------------------------------------------------------------------------
# The song (3.7)
# ---------------------------------------------------------------------------


def test_the_song_comes_from_the_tone_then_the_fallback_then_the_general_list(settings):
    settings.VIDEO_ANECDOTE_MUSIC_TAGS = ["Anécdota"]
    song, why = runner.anecdote_song(library(tags=["Divertido", "Anécdota"]), 60, mood="divertido")
    assert song.title == "Divertido" and why == {"reason": "mood", "mood": "divertido"}
    song, why = runner.anecdote_song(library(tags=["Anécdota"]), 60, mood="divertido")
    assert song.title == "Anécdota" and why == {"reason": "fallback", "tag": "Anécdota"}
    song, why = runner.anecdote_song(library(), 60, mood="divertido")
    assert song.id == "g1" and why == {"reason": "general"}


def test_the_reason_is_saved_with_the_music_credits(family, author, monkeypatch, tmp_path):
    from videos.services import encoder
    from videos.services.subsonic import Client

    anecdote = write(author, family)
    Anecdote.objects.filter(pk=anecdote.pk).update(mood="tierno")
    anecdote.refresh_from_db()
    job = VideoJob.objects.create(
        source_type=VideoJob.SourceType.ANECDOTE,
        style=VideoJob.Style.ANECDOTE,
        anecdote=anecdote,
        options={"music": "auto", "natural_seconds": 40},
    )
    monkeypatch.setattr(music, "library", lambda *a, **k: library(tags=["Tierno"]))
    monkeypatch.setattr(Client, "download", lambda self, song_id, path, limit: Path(path).touch())
    monkeypatch.setattr(encoder, "probe", lambda path: {"duration": 60, "comment": ""})
    chosen = runner._music(job, tmp_path, None, None)
    assert chosen.info["reason"] == "mood" and chosen.info["mood"] == "tierno"


def test_the_video_form_explains_the_automatic_music(client, family, author, monkeypatch):
    anecdote = write(author, family)
    Anecdote.objects.filter(pk=anecdote.pk).update(mood="divertido")
    anecdote.refresh_from_db()
    assert anecdote_jobs.music_explanation(anecdote, library(tags=["Divertido"])) == (
        "Una canción de «Divertido», el tono de la anécdota."
    )
    assert anecdote_jobs.music_explanation(anecdote, library()) == (
        "Una canción de la lista general: «Divertido» no tiene canciones."
    )
    monkeypatch.setattr(music, "library", lambda *a, **k: library())
    client.force_login(author)
    page = client.get(reverse("anecdote_video_form", args=[anecdote.pk])).content.decode()
    assert "Una canción de la lista general: «Divertido» no tiene canciones." in page


def test_the_tone_enters_the_fingerprint_only_when_there_is_one(family, author):
    anecdote = write(author, family)
    before = video_source.fingerprint(anecdote)
    Anecdote.objects.filter(pk=anecdote.pk).update(mood="aventura")
    anecdote.refresh_from_db()
    assert video_source.fingerprint(anecdote) != before


# ---------------------------------------------------------------------------
# On screen: «Tono»
# ---------------------------------------------------------------------------


def test_the_forms_have_the_tone_and_saving_it_is_the_authors(client, family, author):
    client.force_login(author)
    page = client.get(reverse("anecdote_form")).content.decode()
    assert 'name="mood"' in page and "La IA lo elegirá" in page and "Sin tono" in page
    anecdote = write(author, family)
    page = client.get(reverse("anecdote_form") + f"?pk={anecdote.pk}").content.decode()
    assert '<option value="nostalgico">Nostálgico</option>' in page
    data = {
        "pk": anecdote.pk,
        "persons": [p.pk for p in family],
        "text": STORY,
        "mood": "nostalgico",
        "confirm": "1",
    }
    assert client.post(reverse("anecdote_save"), data).status_code == 204
    anecdote.refresh_from_db()
    assert (anecdote.mood, anecdote.mood_source) == ("nostalgico", Source.AUTHOR)


def test_the_page_says_the_tone_and_when_it_has_no_songs(client, family, author, monkeypatch):
    anecdote = write(author, family)
    Anecdote.objects.filter(pk=anecdote.pk).update(mood="divertido", mood_text_hash="x")
    monkeypatch.setattr(music, "library", lambda *a, **k: library(tags=["Anécdota"]))
    detail = reverse("anecdote_detail", args=[anecdote.pk])
    client.force_login(author)
    page = client.get(detail).content.decode()
    assert "Tono: Divertido" in page and "Lo eligió la IA" in page
    assert "Sin canciones: sonará la música de respaldo" in page
    menu = client.get(reverse("anecdote_list")).content.decode()  # no video: not in a ⋮ menu
    assert "Tono: Divertido" not in menu
    assert reverse("music_admin") not in page  # only administrators go to the music
    client.force_login(make_user("admin", role=Role.ADMIN))
    assert reverse("music_admin") in client.get(detail).content.decode()
    client.force_login(make_user("bruno"))
    assert "Tono:" not in client.get(detail).content.decode()


# ---------------------------------------------------------------------------
# The transcript
# ---------------------------------------------------------------------------


def test_the_transcript_spells_the_names_as_the_catalogue(author):
    marivi = Person.objects.create(display_name="Mariví Sanz")
    Person.objects.create(display_name="Ramón Campos")
    anecdote = Anecdote.objects.create(
        author=author,
        text="x" * 50,
        narration_transcript="  aquel verano  Maribí nos llevó al pueblo y vimos una casa",
    )
    anecdote.protagonists.set([marivi])
    assert narration.transcript_as_text(anecdote) == (
        "Aquel verano Mariví nos llevó al pueblo y vimos una casa."
    )
    Person.objects.create(display_name="Rosa Casas")
    Anecdote.objects.filter(pk=anecdote.pk).update(
        narration_transcript="la casa de rosa, la de Maribí, campos y Campo."
    )
    anecdote.refresh_from_db()
    assert narration.transcript_as_text(anecdote) == (
        "La casa de rosa, la de Mariví, campos y Campos."
    )


def test_the_worker_keeps_what_stt_heard(author, monkeypatch):
    from catalog.models import AnecdoteNarrationUpload

    anecdote = Anecdote.objects.create(author=author, text="x" * 50)
    upload = AnecdoteNarrationUpload.objects.create(
        user=author, incoming_name="in.m4a", seconds=8, text="Lo que contó en la web.", words=None
    )
    narration.attach(anecdote, upload)
    anecdote.refresh_from_db()
    assert anecdote.narration_incoming_text == "Lo que contó en la web."
    words = [{"w": "Lo", "s": 0.1, "e": 0.3}, {"w": "contó.", "s": 0.3, "e": 0.6}]
    monkeypatch.setattr(narration, "_process", lambda a: ("stories/k.m4a", 5.0, words, ""))
    monkeypatch.setattr(narration.story_storage, "delete_incoming", lambda name: None)
    narration._process_one(anecdote, timezone.now())
    anecdote.refresh_from_db()
    assert anecdote.narration_transcript == "Lo contó."
    assert anecdote.narration_incoming_text == ""


# ---------------------------------------------------------------------------
# «Usar lo que contaste como texto»
# ---------------------------------------------------------------------------

TEXT = "Esto es un texto escrito a mano que no tiene nada que ver con la narración grabada."


def told(author, protagonists=()):
    words = [
        {"w": word, "s": 0.4 * i, "e": 0.4 * i + 0.3}
        for i, word in enumerate(TOLD.replace(".", "").split())
    ]
    anecdote = Anecdote.objects.create(
        author=author,
        text=TEXT,
        narration_key="stories/voice.m4a",
        narration_seconds=12.0,
        narration_status=Anecdote.NarrationStatus.READY,
        narration_words=words,
        narration_transcript=TOLD,
        narration_text_hash=narration.text_hash(TEXT),
    )
    anecdote.protagonists.set(protagonists)
    return anecdote


def test_the_button_is_for_the_author_and_administrators_with_the_warning(client, author):
    anecdote = told(author, [Person.objects.create(display_name="Mariví Sanz")])
    detail = reverse("anecdote_detail", args=[anecdote.pk])
    client.force_login(author)
    assert "Usar lo que contaste como texto" in client.get(detail).content.decode()
    page = client.get(reverse("anecdote_list")).content.decode()  # «En preparación»
    assert "Usar lo que contaste como texto" in page
    client.force_login(make_user("admin", role=Role.ADMIN))
    assert "Usar lo que contaste como texto" in client.get(detail).content.decode()
    client.force_login(make_user("bruno"))
    assert "Usar lo que contaste" not in client.get(detail).content.decode()


def test_without_the_warning_only_the_discreet_link_in_editar(client, author):
    anecdote = told(author)
    Anecdote.objects.filter(pk=anecdote.pk).update(text=TOLD)
    client.force_login(author)
    page = client.get(reverse("anecdote_detail", args=[anecdote.pk])).content.decode()
    assert "Usar lo que contaste como texto" not in page
    form = client.get(reverse("anecdote_form") + f"?pk={anecdote.pk}").content.decode()
    assert "Usar lo que contaste" in form and "from_narration=1" in form


def test_editar_comes_with_the_transcript_and_the_text_waits_for_saving(client, author):
    anecdote = told(author)
    client.force_login(author)
    url = reverse("anecdote_form") + f"?pk={anecdote.pk}&from_narration=1"
    page = client.get(url).content.decode()
    assert "Este es el texto de lo que contaste. Revísalo y guarda." in page
    assert "Ver el texto anterior" in page and TEXT in page
    assert 'name="from_narration" value="1"' in page
    assert "Aquel verano Mariví nos llevó al pueblo" in page
    anecdote.refresh_from_db()
    assert anecdote.text == TEXT
    client.force_login(make_user("bruno"))
    assert client.get(url).status_code == 403


def test_too_long_cannot_be_saved(client, author):
    marivi = Person.objects.create(display_name="Mariví Sanz")
    anecdote = told(author, [marivi])
    client.force_login(author)
    data = {
        "pk": anecdote.pk,
        "persons": [marivi.pk],
        "text": "palabra " * 200,
        "from_narration": "1",
        "confirm": "1",
    }
    page = client.post(reverse("anecdote_save"), data).content.decode()
    assert "1500" in page.split('class="field-error"')[1].split("</p>")[0]
    assert "Este es el texto de lo que contaste" in page
    anecdote.refresh_from_db()
    assert anecdote.text == TEXT


def test_saving_it_resets_the_ai_title_and_tone_and_the_warning_goes(client, author):
    marivi = Person.objects.create(display_name="Mariví Sanz")
    anecdote = told(author, [marivi])
    Anecdote.objects.filter(pk=anecdote.pk).update(
        title="Un título", title_status="ready", title_text_hash=narration.text_hash(TEXT)
    )
    anecdote.refresh_from_db()
    job = VideoJob.objects.create(
        source_type=VideoJob.SourceType.ANECDOTE,
        style=VideoJob.Style.ANECDOTE,
        anecdote=anecdote,
        status=VideoJob.Status.DONE,
        video_key="videos/a.mp4",
        options={"style": "story"},
        source_fingerprint=video_source.fingerprint(anecdote, style="story"),
    )
    Anecdote.objects.filter(pk=anecdote.pk).update(video=job)
    assert narration.far_from_told(anecdote)
    client.force_login(author)
    data = {
        "pk": anecdote.pk,
        "persons": [marivi.pk],
        "text": TOLD,
        "from_narration": "1",
        "confirm": "1",
    }
    assert client.post(reverse("anecdote_save"), data).status_code == 204
    anecdote.refresh_from_db()
    assert anecdote.text == TOLD
    assert anecdote.title_status == Anecdote.QuestionStatus.PENDING
    assert anecdote.mood_text_hash == anecdote_mood.PENDING
    assert anecdote_jobs.outdated(anecdote)
    assert not narration.far_from_told(anecdote)
    assert AuditLog.objects.filter(action="anecdote.text_from_narration").count() == 1


def test_the_video_card_shows_the_notice_and_the_tone_as_icons(client, family, author, monkeypatch):
    anecdote = write(author, family)
    job = VideoJob.objects.create(
        source_type=VideoJob.SourceType.ANECDOTE,
        style=VideoJob.Style.ANECDOTE,
        anecdote=anecdote,
        status=VideoJob.Status.DONE,
        video_key="videos/a.mp4",
        finished_at=timezone.now(),
        notice="Sin música.",
    )
    Anecdote.objects.filter(pk=anecdote.pk).update(video=job, mood="tierno", mood_text_hash="x")
    monkeypatch.setattr(music, "library", lambda *a, **k: library())
    client.force_login(author)
    page = client.get(reverse("anecdote_list")).content.decode()
    badges = page.split('class="anecdote-card-badges"')[1].split("</span>\n</span>")[0]
    assert 'title="Sin música."' in badges
    assert 'title="Tono: Tierno · Sin canciones: sonará la música de respaldo"' in badges
    menu = page.split('class="anecdote-card-menu menu-host"')[1].split("</details>")[0]
    assert "Tono" not in menu and "Sin música." not in menu  # the menu only has actions
    client.force_login(make_user("bruno"))
    assert "anecdote-card-badges" not in client.get(reverse("anecdote_list")).content.decode()
