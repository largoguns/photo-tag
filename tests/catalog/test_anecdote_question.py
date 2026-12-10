"""The game question of the anecdotes (docs/spec/anecdote-voice-and-question.md, part B):
proposed by the text engine in the worker (inside the budget with Gemini, a daily maximum
with OmniRoute) with everyone's names hidden; checked; editable by the author; shown in the
preview, the page and the quiz."""

import datetime
import json

import pytest
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone, translation

from accounts.models import Role
from catalog.models import AiProviderStatus, AiUsage, Anecdote, Person, PersonNickname
from catalog.services import anecdote_question, anecdotes, text_ai
from catalog.services.names import name_key
from scanner.services import text_ai as engines
from scanner.services.ai_edit import base
from tests.conftest import make_user

# The game as it was: with ANECDOTE_GAME on (story mode: test_anecdote_story_mode.py).
pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("anecdote_game")]

STORY = (
    "Volvían de fiesta Josefa y Luis y al entrar en la cocina vieron una empanada de carne "
    "del tamaño de la bandeja del horno. La empanada no llegó viva al día siguiente."
)
State = Anecdote.QuestionStatus
Source = Anecdote.QuestionSource


class TextFake:
    """A text engine that answers the queued texts (or raises the queued errors) and keeps
    what it was sent. Paid (Gemini-like) by default; `paid=False` is the free one."""

    def __init__(self, answers=(), name="gemini", paid=True, model="fake-text", info=None):
        self.answers = list(answers)
        self.name, self.paid, self.model = name, paid, model
        self.info = info or {}
        self.systems = []
        self.prompts = []

    def text(self, system, user):
        self.systems.append(system)
        self.prompts.append(user)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer, 300, 12, dict(self.info)

    def cost(self, input_tokens, output_tokens):
        if not self.paid:
            return 0.0
        return round((input_tokens * 0.25 + output_tokens * 1.5) / 1_000_000, 6)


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
def free(settings):
    """The free engine (OmniRoute), with its headers."""
    settings.TEXT_AI_DAILY_MAX = 200
    provider = TextFake(
        name="openai",
        paid=False,
        model="phototag",
        info={"x-omniroute-provider": "groq", "x-omniroute-model": "openai/gpt-oss-120b"},
    )
    engines.use_engine(provider)
    text_ai.refresh_status()
    yield provider
    engines.use_engine(None)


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


# ---------------------------------------------------------------------------
# Publishing and editing
# ---------------------------------------------------------------------------


def test_publishing_leaves_it_pending_without_calling_the_ai(engine, family, author):
    anecdote = write(author, family[:2])
    assert anecdote.question_status == State.PENDING
    assert engine.prompts == []


def test_the_worker_reserves_charges_and_saves(engine, family, author):
    anecdote = write(author, family[:2])
    engine.answers = ["¿Quiénes se comieron una empanada entera?"]
    assert anecdote_question.run_pending() == 1
    anecdote.refresh_from_db()
    assert anecdote.question == "¿Quiénes se comieron una empanada entera?"
    assert anecdote.question_status == State.READY
    assert anecdote.question_source == Source.AI
    assert anecdote.question_attempts == 1
    usage = AiUsage.objects.get(operation="anecdote_question")
    assert usage.status == AiUsage.Status.CHARGED
    assert usage.real == pytest.approx((300 * 0.25 + 12 * 1.5) / 1_000_000)


def test_what_is_sent_has_everyone_hidden(engine, family, author):
    text = STORY + " Ramón Ortega no se enteró hasta el lunes."
    write(author, family[:2], text=text)
    engine.answers = ["¿Quiénes se comieron una empanada entera?"]
    anecdote_question.run_pending()
    prompt = engine.prompts[0]
    for name in ("Josefa", "Luis", "Ramón", "Ortega"):
        assert name not in prompt
    assert "███" in prompt
    assert prompt.startswith("Protagonistas: 2.\n\n")
    assert engine.systems[0] == anecdote_question.SYSTEM
    assert engine.systems[0].startswith("Escribes las preguntas de un juego familiar")
    assert "empanada" not in anecdote_question.SYSTEM  # the family's anecdote is no example


def test_without_budget_it_stays_pending_and_nothing_is_sent(engine, family, author, settings):
    settings.GEMINI_MONTHLY_BUDGET_USD = 0
    anecdote = write(author, family[:2])
    engine.answers = ["¿Quiénes se comieron una empanada entera?"]
    assert anecdote_question.run_pending() == 0
    anecdote.refresh_from_db()
    assert anecdote.question_status == State.PENDING
    assert engine.prompts == []
    assert not AiUsage.objects.exists()


def test_while_paused_nothing_is_sent(engine, family, author):
    anecdote = write(author, family[:2])
    text_ai.pause(text_ai.status_row(), base.QuotaExceeded("quota"))
    anecdote_question.run_pending()
    anecdote.refresh_from_db()
    assert anecdote.question_status == State.PENDING
    assert engine.prompts == []


def test_an_error_releases_the_reservation_and_a_pause_error_pauses(engine, family, author):
    anecdote = write(author, family[:2])
    engine.answers = [base.NoCredit("no credit")]
    anecdote_question.run_pending()
    anecdote.refresh_from_db()
    assert anecdote.question_status == State.PENDING
    assert AiUsage.objects.get().status == AiUsage.Status.RELEASED
    assert text_ai.paused()[0]
    # Only the text engine: the image one goes on.
    assert not AiProviderStatus.objects.exclude(provider="text").exclude(paused_reason="").exists()


@pytest.mark.parametrize(
    "bad",
    [
        "¿Quién se comió la empanada de Pepa?",  # a protagonist's nickname
        "¿Qué hizo Luis Pérez aquella noche?",  # a protagonist's name
        "¿Quién invitó a Ramón Ortega a la empanada?",  # anyone of the catalogue
    ],
)
def test_a_name_gets_one_retry_and_then_failed(engine, family, author, bad):
    anecdote = write(author, family[:2])
    engine.answers = [bad, bad]
    anecdote_question.run_pending()
    anecdote.refresh_from_db()
    assert anecdote.question_status == State.FAILED
    assert anecdote.question == ""
    assert len(engine.prompts) == 2
    assert "La pregunta anterior no cumplía:" in engine.prompts[1]
    assert "Vuelve a escribirla cumpliendo las reglas." in engine.prompts[1]


def test_the_retry_can_fix_it(engine, family, author):
    anecdote = write(author, family[:2])
    engine.answers = ["Quiénes se comieron una empanada", "¿Quiénes se comieron una empanada?"]
    anecdote_question.run_pending()
    anecdote.refresh_from_db()
    assert anecdote.question == "¿Quiénes se comieron una empanada?"
    assert "debe empezar por «¿» y acabar en «?»" in engine.prompts[1]


@pytest.mark.parametrize(
    ("question", "code"),
    [
        ("Quién se comió la empanada", "marks"),
        ("¿" + "a" * 95 + "?", "length"),
        ("¿Quién?\n¿Y cuándo?", "lines"),
        ("¿Quiénes se comieron ███?", "protagonist"),
        ("¿Quiénes apagaron la luz?", ""),  # a common word, not a name
        ("¿Quiénes se comieron una empanada entera?", ""),
        ("¿De quiénes era la empanada entera?", ""),
        ("¿Qué pasó con la empanada?", "start"),
        ("¿Quién se comió una empanada entera?", "number"),
        ("¿Quiénes " + "muy " * 13 + "hambrientos?", "words"),
    ],
)
def test_checking_a_question(family, question, code):
    Person.objects.create(display_name="Luz")
    assert anecdote_question.problem(question, list(family[:2])) == code


def test_one_protagonist_is_singular(family):
    assert anecdote_question.problem("¿Quién se comió la empanada?", [family[0]]) == ""
    assert anecdote_question.problem("¿Quiénes se comieron la empanada?", [family[0]]) == ("number")


def test_the_author_is_not_held_to_the_ai_rules(family):
    for question in ("¿Qué pasó con la empanada?", "¿Quién se comió " + "muy " * 14 + "todo?"):
        assert anecdote_question.problem(question, list(family[:2]), author=True) == ""
        assert anecdote_question.clean_author_question(question, list(family[:2])) == question


def test_editing_the_text_asks_again_only_for_an_ai_question(engine, family, author):
    anecdote = write(author, family[:2])
    engine.answers = ["¿Quiénes se comieron una empanada entera?"]
    anecdote_question.run_pending()
    anecdote.refresh_from_db()
    values = anecdotes.clean([p.pk for p in family[:2]], STORY + " Fue en Navidad.")
    anecdotes.edit(author, anecdote, **values)
    anecdote.refresh_from_db()
    assert anecdote.question_status == State.PENDING
    assert anecdote.question == ""

    anecdote_question.apply_posted(
        author, anecdote, "¿Quién vació la nevera?", family[:2], before=""
    )
    anecdote.refresh_from_db()
    assert anecdote.question_source == Source.AUTHOR
    values = anecdotes.clean([p.pk for p in family[:2]], STORY + " Fue en Reyes.")
    anecdotes.edit(author, anecdote, **values)
    anecdote.refresh_from_db()
    assert anecdote.question == "¿Quién vació la nevera?"
    assert anecdote.question_status == State.READY
    assert anecdote_question.due().count() == 0


def test_an_author_question_is_checked(family, author):
    anecdote = write(author, family[:2])
    with pytest.raises(ValidationError):
        anecdote_question.apply_posted(author, anecdote, "¿Qué hizo Pepa?", family[:2])
    with pytest.raises(ValidationError):
        anecdote_question.apply_posted(author, anecdote, "una pregunta", family[:2])


def test_five_requests_a_day_at_most(engine, family, author):
    anecdote = write(author, family[:2])
    today = timezone.localdate()
    Anecdote.objects.filter(pk=anecdote.pk).update(
        question_attempts=anecdote_question.DAILY_MAX, question_attempts_on=today
    )
    anecdote.refresh_from_db()
    assert anecdote_question.run_pending() == 0
    assert engine.prompts == []
    with pytest.raises(ValidationError):
        anecdote_question.propose_again(author, anecdote)
    # Tomorrow it can again.
    Anecdote.objects.filter(pk=anecdote.pk).update(
        question_attempts_on=today - datetime.timedelta(days=1)
    )
    engine.answers = ["¿Quiénes se comieron una empanada entera?"]
    assert anecdote_question.run_pending() == 1


def test_propose_again_goes_back_to_the_ai(engine, family, author):
    anecdote = write(author, family[:2])
    anecdote_question.apply_posted(author, anecdote, "¿Quién vació la nevera?", family[:2])
    anecdote.refresh_from_db()
    anecdote_question.propose_again(author, anecdote)
    anecdote.refresh_from_db()
    assert anecdote.question_source == Source.AI
    assert anecdote.question_status == State.PENDING


# ---------------------------------------------------------------------------
# The sheet: preview, editing, refreshing
# ---------------------------------------------------------------------------


def form_data(protagonists, user=None, **extra):
    data = {"persons": [p.pk for p in protagonists], "text": STORY, "teller": "me"}
    if user is not None:  # a new anecdote is told out loud first (anecdote-videos.md)
        from catalog.models import AnecdoteNarrationUpload

        upload = AnecdoteNarrationUpload.objects.create(user=user, incoming_name="n.m4a")
        data["narration_upload"] = upload.pk
    data.update(extra)
    return data


def test_the_preview_says_the_ai_will_propose_it(client, engine, family, author):
    client.force_login(author)
    response = client.post(reverse("anecdote_save"), form_data(family[:2], author))
    page = response.content.decode()
    assert "Pregunta del juego" in page
    assert "La pregunta la propondrá la IA en un momento." in page


def test_without_the_engine_the_preview_offers_to_write_it(client, family, author):
    client.force_login(author)
    page = client.post(reverse("anecdote_save"), form_data(family[:2], author)).content.decode()
    assert "No hay pregunta todavía." in page
    assert 'name="question"' in page


def test_publishing_with_an_own_question(client, family, author):
    client.force_login(author)
    data = form_data(family[:2], author, question="¿Quién vació la nevera?", confirm="1")
    assert client.post(reverse("anecdote_save"), data).status_code == 204
    anecdote = Anecdote.objects.get()
    assert anecdote.question == "¿Quién vació la nevera?"
    assert anecdote.question_source == Source.AUTHOR
    assert anecdote.question_status == State.READY


def test_a_wrong_own_question_comes_back_with_its_error(client, family, author):
    client.force_login(author)
    data = form_data(family[:2], author, question="¿Qué hizo Pepa?", confirm="1")
    page = client.post(reverse("anecdote_save"), data).content.decode()
    assert "La pregunta no puede nombrar a los protagonistas." in page
    assert not Anecdote.objects.exists()


def test_saving_an_edit_keeps_the_ai_question(client, engine, family, author):
    anecdote = write(author, family[:2])
    engine.answers = ["¿Quiénes se comieron una empanada entera?"]
    anecdote_question.run_pending()
    client.force_login(author)
    data = form_data(
        family[:2],
        pk=anecdote.pk,
        question="¿Quiénes se comieron una empanada entera?",
        confirm="1",
    )
    client.post(reverse("anecdote_save"), data)
    anecdote.refresh_from_db()
    assert anecdote.question_source == Source.AI
    assert anecdote.question_status == State.READY


def test_an_administrator_can_remove_the_question(client, engine, family, author):
    anecdote = write(author, family[:2])
    engine.answers = ["¿Quiénes se comieron una empanada entera?"]
    anecdote_question.run_pending()
    admin = make_user("admin", Role.ADMIN)
    client.force_login(admin)
    client.post(
        reverse("anecdote_save"), form_data(family[:2], pk=anecdote.pk, question="", confirm="1")
    )
    anecdote.refresh_from_db()
    assert anecdote.question == ""
    assert anecdote.question_source == Source.AUTHOR
    anecdote_question.run_pending()
    assert len(engine.prompts) == 1  # never asked again


def test_the_block_refreshes_while_pending_and_stops(client, engine, family, author):
    anecdote = write(author, family[:2])
    client.force_login(author)
    url = reverse("anecdote_question", args=[anecdote.pk])
    page = client.get(url).content.decode()
    assert 'hx-trigger="every 5s' in page
    page = client.get(url + f"?poll={anecdote_question.POLL_TIMES}").content.decode()
    assert "every 5s" not in page
    engine.answers = ["¿Quiénes se comieron una empanada entera?"]
    anecdote_question.run_pending()
    page = client.get(url).content.decode()
    assert "¿Quiénes se comieron una empanada entera?" in page
    assert "every 5s" not in page
    assert "Cambiar" in page and "Proponer otra" in page


def test_others_cannot_see_or_change_the_block(client, engine, family, author):
    anecdote = write(author, family[:2])
    client.force_login(make_user("bruno"))
    assert client.get(reverse("anecdote_question", args=[anecdote.pk])).status_code == 403
    response = client.post(reverse("anecdote_question_again", args=[anecdote.pk]))
    assert response.status_code == 403


def test_propose_another_from_the_sheet(client, engine, family, author):
    anecdote = write(author, family[:2])
    engine.answers = ["¿Quiénes se comieron una empanada entera?"]
    anecdote_question.run_pending()
    client.force_login(author)
    page = client.post(reverse("anecdote_question_again", args=[anecdote.pk])).content.decode()
    assert "La pregunta la propondrá la IA en un momento." in page
    anecdote.refresh_from_db()
    assert anecdote.question_status == State.PENDING


# ---------------------------------------------------------------------------
# The page and the game
# ---------------------------------------------------------------------------


def test_the_page_shows_the_question_as_title_even_when_masked(client, engine, family, author):
    anecdote = write(author, family[:2])
    engine.answers = ["¿Quiénes se comieron una empanada entera?"]
    anecdote_question.run_pending()
    client.force_login(make_user("bruno"))
    page = client.get(reverse("anecdote_detail", args=[anecdote.pk])).content.decode()
    assert 'class="anecdote-headline">¿Quiénes se comieron una empanada entera?' in page
    assert "Josefa" not in page.split('class="anecdote-headline"')[1].split("</article>")[0]


def test_the_quiz_card_has_the_headline_only_with_a_question(engine, family, author):
    from gamification.services import quiz

    anecdote = write(author, family[:2])
    question = quiz._anecdote_question(
        anecdote, __import__("random").Random(1), quiz._AnecdoteContext()
    )
    assert question["headline"] == ""
    engine.answers = ["¿Quiénes se comieron una empanada entera?"]
    anecdote_question.run_pending()
    anecdote.refresh_from_db()
    question = quiz._anecdote_question(
        anecdote, __import__("random").Random(1), quiz._AnecdoteContext()
    )
    assert question["headline"] == "¿Quiénes se comieron una empanada entera?"
    assert question["text"] == "¿Quiénes son? Elige 2"


def test_the_quiz_page_shows_the_headline(client, engine, family, author):
    from django.template.loader import render_to_string

    html = render_to_string(
        "gamification/_quiz_anecdote.html",
        {"question": {"headline": "¿Quién vació la nevera?", "story": "███ abrió la nevera"}},
    )
    assert '<p class="quiz-anecdote-headline">¿Quién vació la nevera?</p>' in html
    html = render_to_string("gamification/_quiz_anecdote.html", {"question": {"story": "x"}})
    assert "quiz-anecdote-headline" not in html


# ---------------------------------------------------------------------------
# anecdote_questions
# ---------------------------------------------------------------------------


def test_the_command_dry_run_spends_nothing(engine, family, author, capsys):
    anecdote = write(author, family[:2])
    Anecdote.objects.filter(pk=anecdote.pk).update(question_status=State.NONE)
    call_command("anecdote_questions", "--dry-run")
    assert "1 anecdotes without a question" in capsys.readouterr().out
    anecdote.refresh_from_db()
    assert anecdote.question_status == State.NONE
    assert engine.prompts == [] and not AiUsage.objects.exists()


def test_the_command_queues_them(engine, family, author):
    first, second = write(author, family[:2]), write(author, family[:1])
    Anecdote.objects.update(question_status=State.NONE)
    call_command("anecdote_questions", "--limit", "1")
    assert list(Anecdote.objects.filter(question_status=State.PENDING)) == [first]
    call_command("anecdote_questions")
    second.refresh_from_db()
    assert second.question_status == State.PENDING


def test_the_admin_panel_names_the_operation(client, engine, family, author):
    write(author, family[:2])
    engine.answers = ["¿Quiénes se comieron una empanada entera?"]
    anecdote_question.run_pending()
    client.force_login(make_user("admin", Role.ADMIN))
    page = client.get(reverse("admin_ai")).content.decode()
    assert "Preguntas de anécdotas" in page


def test_gemini_prices_the_text_model():
    from scanner.services.ai_edit.gemini import Gemini

    provider = Gemini(api_key="")
    assert provider.text_cost("gemini-3.1-flash-lite", 1_000_000, 0) == 0.25
    assert provider.text_cost("gemini-3.1-flash-lite", 0, 1_000_000) == 1.5
    assert json.dumps(provider.text_cost("gemini-3.1-flash-lite", 800, 20))
