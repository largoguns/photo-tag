"""Story mode (docs/spec/anecdotes.md): with ANECDOTE_GAME off (the default) the anecdotes
are stories to watch, whole, headed by a short title; the game stays behind the switch."""

import pytest
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from django.utils import translation

from catalog.models import Anecdote, Person, PersonNickname
from catalog.services import anecdote_question, anecdote_title, anecdotes, home, text_ai, vetoes
from catalog.services.names import name_key
from gamification.models import QuizAttempt
from gamification.services import quiz
from scanner.services import text_ai as engines
from tests.catalog.test_anecdote_question import TextFake
from tests.conftest import make_user

pytestmark = pytest.mark.django_db

STORY = (
    "Volvían de fiesta Josefa y Luis y al entrar en la cocina vieron una empanada de carne "
    "del tamaño de la bandeja del horno. La empanada no llegó viva al día siguiente."
)
State = Anecdote.QuestionStatus
Source = Anecdote.QuestionSource


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture
def engine(settings):
    settings.GEMINI_MONTHLY_BUDGET_USD = 5
    provider = TextFake()
    engines.use_engine(provider)
    text_ai.refresh_status()
    yield provider
    engines.use_engine(None)


@pytest.fixture
def no_engine(settings):
    settings.GEMINI_MONTHLY_BUDGET_USD = 0
    settings.TEXT_AI_URL = ""
    engines.use_engine(None)
    text_ai.refresh_status()


@pytest.fixture
def family(db):
    pepa = Person.objects.create(display_name="Josefa García", honorific="Tita")
    PersonNickname.objects.create(person=pepa, text="Pepa", text_key=name_key("Pepa"))
    luis = Person.objects.create(display_name="Luis Pérez")
    other = Person.objects.create(display_name="Ramón Ortega")
    return pepa, luis, other


@pytest.fixture
def author(db):
    return make_user("alicia")


def write(user, protagonists, text=STORY):
    values = anecdotes.clean([p.pk for p in protagonists], text)
    return anecdotes.create(user, **values)


def client_for(user):
    client = Client()
    client.force_login(user)
    return client


# ---------------------------------------------------------------------------
# The switch
# ---------------------------------------------------------------------------


def test_the_game_is_off_by_default(settings):
    assert settings.ANECDOTE_GAME is False
    assert anecdotes.game_enabled() is False


def test_the_quiz_offers_no_anecdotes(family, author):
    assert QuizAttempt.Kind.ANECDOTES not in quiz.offered_kinds()
    assert not quiz._anecdotes_pool(make_user("bea")).exists()


def test_the_quiz_offers_them_with_the_game(family, author, anecdote_game):
    assert QuizAttempt.Kind.ANECDOTES in quiz.offered_kinds()


def test_home_does_not_announce_them(family, author, settings):
    from django.core.cache import cache

    bea = make_user("bea")
    assert "anecdotes" not in [card["key"] for card in home.games(bea)]
    settings.ANECDOTE_GAME = True
    cache.clear()  # the cards are cached per user
    assert "anecdotes" in [card["key"] for card in home.games(bea)]


@pytest.mark.parametrize("name", ["anecdote_guess", "anecdote_reveal", "anecdote_hide"])
def test_the_game_routes_answer_404(family, author, name):
    anecdote = write(author, family[:2])
    response = client_for(make_user("bea")).post(reverse(name, args=[anecdote.pk]))
    assert response.status_code == 404


def test_nothing_is_masked(family, author):
    anecdote = write(author, family[:2])
    response = client_for(make_user("bea")).get(reverse("anecdote_detail", args=[anecdote.pk]))
    body = response.content.decode()
    assert "Josefa y Luis" in body and "███" not in body
    assert "Adivinar" not in body and "Ver sin jugar" not in body
    assert "No quiero que esté en el juego" not in body


def test_the_worker_asks_titles_not_questions(engine, family, author):
    anecdote = write(author, family[:2])
    assert anecdote.question_status == State.PENDING  # kept for the game, never asked
    engine.answers = ["La empanada que no llegó al día siguiente"]
    assert anecdote_question.run_pending() == 1
    anecdote.refresh_from_db()
    assert engine.systems == [anecdote_title.SYSTEM]
    assert anecdote.title == "La empanada que no llegó al día siguiente"
    assert anecdote.title_status == State.READY and anecdote.title_source == Source.AI
    assert anecdote.question_status == State.PENDING and anecdote.question == ""


# ---------------------------------------------------------------------------
# The title
# ---------------------------------------------------------------------------


def test_what_is_sent_has_no_names(engine, family, author):
    write(author, family[:2], text=STORY + " Ramón Ortega no se enteró hasta el lunes.")
    engine.answers = ["La empanada que no llegó al día siguiente"]
    anecdote_title.run_pending(engine)
    for name in ("Josefa", "Luis", "Ramón", "Ortega"):
        assert name not in engine.prompts[0]
    assert "███" in engine.prompts[0]


def test_quotes_and_a_final_period_go(engine, family, author):
    anecdote = write(author, family[:2])
    engine.answers = ["«La empanada fugitiva.»"]
    anecdote_title.run_pending(engine)
    anecdote.refresh_from_db()
    assert anecdote.title == "La empanada fugitiva"


@pytest.mark.parametrize(
    "bad",
    [
        "¿Quién se comió la empanada?",
        "La empanada de Pepa",
        "La empanada de Ramón Ortega",
        "Una empanada enorme que nadie supo nunca quién se comió aquella noche de fiesta",
    ],
)
def test_a_bad_title_gets_one_retry_and_then_failed(engine, family, author, bad):
    anecdote = write(author, family[:2])
    engine.answers = [bad, bad]
    anecdote_title.run_pending(engine)
    anecdote.refresh_from_db()
    assert anecdote.title_status == State.FAILED and anecdote.title == ""
    assert len(engine.prompts) == 2
    assert "El título anterior no cumplía:" in engine.prompts[1]
    # What is shown meanwhile: the beginning of the text, never saved.
    assert anecdote_title.shown(anecdote) == anecdote_title.fallback(STORY)


def test_the_fallback_cuts_at_a_whole_word():
    shown = anecdote_title.fallback(STORY)
    assert shown.endswith("…") and len(shown) <= anecdote_title.FALLBACK_CHARS + 1
    assert STORY.startswith(shown[:-1])
    assert anecdote_title.fallback("Corta.") == "Corta."


def test_without_engine_the_fallback_is_shown_and_not_saved(no_engine, family, author):
    anecdote = write(author, family[:2])
    assert anecdote_question.run_pending() == 0
    anecdote.refresh_from_db()
    assert anecdote.title == ""
    assert anecdote_title.shown(anecdote) == anecdote_title.fallback(STORY)


def test_a_new_text_sends_the_ai_title_back_to_pending(engine, family, author):
    anecdote = write(author, family[:2])
    engine.answers = ["La empanada fugitiva"]
    anecdote_title.run_pending(engine)
    anecdote.refresh_from_db()
    values = anecdotes.clean([p.pk for p in family[:2]], STORY + " Fue en 1995.")
    anecdotes.edit(author, anecdote, **values)
    anecdote.refresh_from_db()
    assert anecdote.title_status == State.PENDING


def test_the_authors_title_is_never_overwritten(engine, family, author):
    anecdote = write(author, family[:2])
    anecdote_title.apply_posted(author, anecdote, "La noche de la empanada de Pepa")
    anecdote.refresh_from_db()
    assert anecdote.title_source == Source.AUTHOR and anecdote.title_status == State.READY
    values = anecdotes.clean([p.pk for p in family[:2]], STORY + " Fue en 1995.")
    anecdotes.edit(author, anecdote, **values)
    engine.answers = ["Otra cosa"]
    anecdote_title.run_pending(engine)
    anecdote.refresh_from_db()
    assert anecdote.title == "La noche de la empanada de Pepa"
    assert engine.prompts == []


def test_titles_command_queues_the_ones_without(family, author):
    anecdote = write(author, family[:2])
    Anecdote.objects.filter(pk=anecdote.pk).update(title_status=State.NONE)
    call_command("anecdote_questions", "--titles", "--dry-run")
    anecdote.refresh_from_db()
    assert anecdote.title_status == State.NONE
    call_command("anecdote_questions", "--titles")
    anecdote.refresh_from_db()
    assert anecdote.title_status == State.PENDING


# ---------------------------------------------------------------------------
# Writing: the title block, the preview and saving
# ---------------------------------------------------------------------------


def _posted(family, **extra):
    return {
        "pk": extra.pop("pk", ""),
        "persons": [p.pk for p in family[:2]],
        "text": STORY,
        "teller": "me",
        **extra,
    }


def test_the_preview_shows_the_whole_text_with_title_and_protagonists(engine, family, author):
    anecdote = write(author, family[:2])
    response = client_for(author).post(
        reverse("anecdote_save"), _posted(family, pk=anecdote.pk, title="")
    )
    body = response.content.decode()
    assert "Josefa y Luis" in body and "███" not in body
    assert "La IA lo propondrá en un momento." in body
    assert "Luis Pérez" in body  # the protagonists' chips
    assert "Pregunta del juego" not in body


def test_without_engine_the_preview_shows_the_beginning_of_the_text(no_engine, family, author):
    anecdote = write(author, family[:2])
    response = client_for(author).post(
        reverse("anecdote_save"), _posted(family, pk=anecdote.pk, title="")
    )
    assert anecdote_title.fallback(STORY) in response.content.decode()


def test_the_edit_form_has_the_title_block(family, author):
    anecdote = write(author, family[:2])
    response = client_for(author).get(reverse("anecdote_form") + f"?pk={anecdote.pk}&focus=title")
    body = response.content.decode()
    assert 'name="title"' in body and "autofocus" in body
    assert 'name="question"' not in body


def test_saving_an_authors_title(family, author):
    anecdote = write(author, family[:2])
    response = client_for(author).post(
        reverse("anecdote_save"),
        _posted(family, pk=anecdote.pk, title="«La noche de la empanada»", confirm="1"),
    )
    assert response.status_code == 204
    anecdote.refresh_from_db()
    assert anecdote.title == "La noche de la empanada"
    assert anecdote.title_source == Source.AUTHOR


def test_a_bad_authors_title_comes_back_with_its_error(family, author):
    anecdote = write(author, family[:2])
    response = client_for(author).post(
        reverse("anecdote_save"), _posted(family, pk=anecdote.pk, title="Ya", confirm="1")
    )
    assert response.status_code == 200
    assert "El título debe tener entre 3 y 90 caracteres." in response.content.decode()
    anecdote.refresh_from_db()
    assert anecdote.title_source == Source.AI


# ---------------------------------------------------------------------------
# Galería → Anécdotas
# ---------------------------------------------------------------------------


def _with_video(anecdote, key="videos/a.mp4"):
    from videos.models import VideoJob

    job = VideoJob.objects.create(
        source_type=VideoJob.SourceType.ANECDOTE,
        style=VideoJob.Style.ANECDOTE,
        anecdote=anecdote,
        title="x",
        status=VideoJob.Status.DONE,
        video_key=key,
        thumbnail_key=key + ".jpg",
        options={"style": "story"},
    )
    Anecdote.objects.filter(pk=anecdote.pk).update(video=job)
    return job


def test_the_cards_show_the_title_and_the_protagonists(family, author):
    anecdote = write(author, family[:2])
    anecdote_title.apply_posted(author, anecdote, "La empanada fugitiva")
    _with_video(anecdote)
    response = client_for(make_user("bea")).get(reverse("anecdote_list"))
    body = response.content.decode()
    assert "La empanada fugitiva" in body
    assert "Josefa García" in body or "Tita Josefa" in body
    assert "Luis Pérez" in body
    assert "Sin ver" not in body and "Adivinar" not in body
    assert "De…" in body


def test_more_than_three_protagonists_show_plus_n(family, author):
    extra = [Person.objects.create(display_name=f"Primo {n}") for n in range(3)]
    anecdote = write(author, [*family, *extra])
    _with_video(anecdote)
    response = client_for(author).get(reverse("anecdote_list"))
    assert "+3" in response.content.decode()


def test_the_person_filter(family, author):
    pepa, luis, other = family
    one = write(author, [pepa])
    two = write(author, [luis], text=STORY.replace("Josefa", "Luis"))
    _with_video(one, "videos/1.mp4")
    _with_video(two, "videos/2.mp4")
    response = client_for(author).get(reverse("anecdote_list") + f"?person={luis.pk}")
    videos = list(response.context["videos"])
    assert [a.pk for a in videos] == [two.pk]
    assert response.context["chosen_person"] == luis


def test_vetoes_are_kept(family, author):
    pepa, luis, _other = family
    anecdote = write(author, [pepa])
    _with_video(anecdote)
    bea = make_user("bea")
    vetoes.veto(bea, pepa)
    response = client_for(bea).get(reverse("anecdote_list"))
    assert list(response.context["videos"]) == []
    response = client_for(bea).get(reverse("anecdote_list") + f"?person={pepa.pk}")
    assert response.context["chosen_person"] is None


def test_the_menu_has_change_title_for_the_author(family, author):
    anecdote = write(author, family[:2])
    _with_video(anecdote)
    body = client_for(author).get(reverse("anecdote_list")).content.decode()
    assert "Cambiar título" in body


def test_the_video_form_has_no_pause(family, author):
    anecdote = write(author, family[:2])
    response = client_for(author).get(reverse("anecdote_video_form", args=[anecdote.pk]))
    assert "Pausa para pensar" not in response.content.decode()
