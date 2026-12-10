"""The text AI engine (docs/spec/anecdote-voice-and-question.md, «Motor de texto»): the
OpenAI-compatible provider for OmniRoute against a local HTTP server, the choice of engine,
the daily maximum, its own pause, the admin card with «Probar» and anecdote_questions
--redo-ai."""

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone, translation

from accounts.models import Role
from catalog.models import AiProviderStatus, AiUsage, Anecdote, Person
from catalog.services import ai_budget, anecdote_question, anecdotes, text_ai
from scanner.services import text_ai as engines
from scanner.services.ai_edit import base
from scanner.services.text_ai import openai_compatible
from scanner.services.text_ai.openai_compatible import ConfigError, OpenAICompatible
from tests.catalog.test_anecdote_question import STORY, TextFake, write
from tests.conftest import make_user

pytestmark = pytest.mark.django_db

KEY = "sk-very-secret-key"
QUESTION = "¿Quiénes se comieron una empanada entera?"
State = Anecdote.QuestionStatus
Source = Anecdote.QuestionSource


# ---------------------------------------------------------------------------
# A fake OmniRoute
# ---------------------------------------------------------------------------


class FakeServer:
    """Answers each POST with the next queued (status, body, headers); keeps the requests."""

    def __init__(self):
        self.replies = []
        self.requests = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                server.requests.append(
                    {
                        "path": self.path,
                        "headers": dict(self.headers.items()),
                        "body": json.loads(self.rfile.read(length) or b"{}"),
                    }
                )
                status, body, headers = server.replies.pop(0)
                raw = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def answer(self, content=QUESTION, headers=None, status=200):
        body = {
            "model": "openai/gpt-oss-120b",
            "choices": [{"message": {"role": "assistant", "content": content}}],
            "usage": {"prompt_tokens": 410, "completion_tokens": 37},
        }
        self.replies.append((status, body, headers or {}))

    def error(self, status, message):
        self.replies.append((status, {"error": {"message": message}}, {}))

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server():
    openai_compatible._no_reasoning.clear()
    fake = FakeServer()
    yield fake
    fake.close()
    openai_compatible._no_reasoning.clear()


def provider(server, **kwargs):
    values = {"base_url": server.url, "api_key": KEY, "model": "phototag", "effort": "low"}
    values["timeout"] = 5
    values.update(kwargs)
    return OpenAICompatible(**values)


def test_the_request_omniroute_needs(server):
    server.answer(
        headers={
            "x-omniroute-provider": "groq",
            "x-omniroute-model": "openai/gpt-oss-120b",
            "x-omniroute-response-cost": "0",
        }
    )
    answer, tokens_in, tokens_out, info = provider(server).text("Reglas", "Protagonistas: 2.")
    assert (answer, tokens_in, tokens_out) == (QUESTION, 410, 37)
    assert info == {
        "x-omniroute-provider": "groq",
        "x-omniroute-model": "openai/gpt-oss-120b",
        "x-omniroute-response-cost": "0",
        "model": "openai/gpt-oss-120b",
    }
    sent = server.requests[0]
    assert sent["path"] == "/v1/chat/completions"
    assert sent["headers"]["User-Agent"].startswith("PhotoTag/")
    assert sent["headers"]["Authorization"] == f"Bearer {KEY}"
    assert sent["body"] == {
        "model": "phototag",
        "messages": [
            {"role": "system", "content": "Reglas"},
            {"role": "user", "content": "Protagonistas: 2."},
        ],
        "temperature": 0.7,
        "max_tokens": 600,
        "reasoning_effort": "low",
    }


def test_without_reasoning_effort_once_and_remembered(server):
    server.error(400, "Unrecognized request argument supplied: reasoning_effort")
    server.answer()
    server.answer()
    engine = provider(server)
    assert engine.text("s", "u")[0] == QUESTION
    assert engine.text("s", "u")[0] == QUESTION
    efforts = ["reasoning_effort" in r["body"] for r in server.requests]
    assert efforts == [True, False, False]


@pytest.mark.parametrize(
    ("status", "message", "error"),
    [
        (401, "invalid key", base.AuthError),
        (403, "forbidden", base.AuthError),
        (429, "rate limited", base.Transient),
        (500, "upstream down", base.Transient),
        (503, "busy", base.Transient),
        (400, "model 'phototag' does not exist", ConfigError),
        (404, "The model phototag is not available", ConfigError),
        (400, "content policy", base.Refused),
    ],
)
def test_errors_are_typed_and_never_carry_the_key(server, caplog, status, message, error):
    server.error(status, f"{message} ({KEY})")
    with caplog.at_level(logging.WARNING), pytest.raises(error) as raised:
        provider(server).text("s", "u")
    assert KEY not in str(raised.value)
    assert KEY not in caplog.text
    if status == 403:
        assert str(raised.value) == (
            "OmniRoute ha rechazado la clave (HTTP 403). Revisa TEXT_AI_API_KEY y los permisos "
            "de la clave."
        )
        assert raised.value.pause
    if error is base.Transient:
        assert not raised.value.pause


def test_an_empty_answer_is_refused(server):
    server.answer(content="")
    with pytest.raises(base.Refused):
        provider(server).text("s", "u")


def test_a_timeout_or_no_server_is_transient(server):
    closed = provider(server, base_url="http://127.0.0.1:9/v1", timeout=1)
    with pytest.raises(base.Transient):
        closed.text("s", "u")


# ---------------------------------------------------------------------------
# Which engine
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("values", "expected", "problem"),
    [
        ({"TEXT_AI_ENGINE": "off"}, None, ""),
        ({"TEXT_AI_ENGINE": "openai"}, None, "TEXT_AI_BASE_URL"),
        (
            {
                "TEXT_AI_ENGINE": "openai",
                "TEXT_AI_BASE_URL": "http://omniroute:20128/v1",
                "TEXT_AI_API_KEY": KEY,
                "TEXT_AI_MODEL": "phototag",
            },
            "openai",
            "",
        ),
        ({"TEXT_AI_ENGINE": "gemini", "GEMINI_API_KEY": ""}, None, "GEMINI_API_KEY"),
        ({"TEXT_AI_ENGINE": "gemini", "GEMINI_API_KEY": "g-key"}, "gemini", ""),
        ({"TEXT_AI_ENGINE": "claude"}, None, "TEXT_AI_ENGINE"),
    ],
)
def test_the_configured_engine(settings, values, expected, problem):
    settings.TEXT_AI_BASE_URL = settings.TEXT_AI_API_KEY = settings.TEXT_AI_MODEL = ""
    for name, value in values.items():
        setattr(settings, name, value)
    engine = engines.get_engine()
    assert getattr(engine, "name", None) == expected
    assert problem in engines.config_problem()
    if expected == "openai":
        assert engine.paid is False and engine.model == "phototag"


# ---------------------------------------------------------------------------
# The service: accounting, pause, what is saved
# ---------------------------------------------------------------------------


@pytest.fixture
def family(db):
    pepa = Person.objects.create(display_name="Josefa García")
    luis = Person.objects.create(display_name="Luis Pérez")
    return pepa, luis


@pytest.fixture
def free(settings, db):
    settings.TEXT_AI_ENGINE = "openai"
    settings.TEXT_AI_BASE_URL = "http://192.168.18.250:20128/v1"
    settings.TEXT_AI_DAILY_MAX = 200
    settings.GEMINI_MONTHLY_BUDGET_USD = 5
    fake = TextFake(
        name="openai",
        paid=False,
        model="phototag",
        info={"x-omniroute-provider": "groq", "x-omniroute-model": "openai/gpt-oss-120b"},
    )
    engines.use_engine(fake)
    text_ai.refresh_status()
    yield fake
    engines.use_engine(None)


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.mark.usefixtures("anecdote_game")
def test_the_free_engine_saves_who_answered_and_spends_no_budget(free, family, caplog):
    anecdote = write(make_user("alicia"), family)
    free.answers = [QUESTION]
    with caplog.at_level(logging.INFO, logger="catalog"):
        assert anecdote_question.run_pending() == 1
    anecdote.refresh_from_db()
    assert anecdote.question == QUESTION
    assert anecdote.question_engine == "openai:groq/openai/gpt-oss-120b"
    assert anecdote.question_prompt_version == anecdote_question.QUESTION_PROMPT_VERSION
    assert anecdote.question_generated_at is not None
    usage = AiUsage.objects.get()
    assert (usage.provider, usage.estimated) == ("text", 0)
    assert ai_budget.spent() == (0, 0)
    line = next(r.getMessage() for r in caplog.records if "event=anecdote_question " in r.message)
    assert f"anecdote={anecdote.pk} engine=openai provider=groq" in line
    assert "model=openai/gpt-oss-120b" in line and "tokens_in=300 tokens_out=12" in line
    assert "empanada" not in line  # never what is sent nor what comes back


@pytest.mark.usefixtures("anecdote_game")
def test_the_daily_maximum_of_the_free_engine(free, family, settings):
    settings.TEXT_AI_DAILY_MAX = 1
    author = make_user("alicia")
    first, second = write(author, family), write(author, family[:1])
    free.answers = [QUESTION, "¿Quién se comió la empanada?"]
    assert anecdote_question.run_pending() == 1
    first.refresh_from_db(), second.refresh_from_db()
    assert first.question_status == State.READY
    assert second.question_status == State.PENDING
    assert len(free.prompts) == 1
    assert text_ai.panel()["today"] == 1


@pytest.mark.usefixtures("anecdote_game")
def test_a_403_pauses_only_the_text_engine_until_resumed(free, family):
    anecdote = write(make_user("alicia"), family)
    free.answers = [base.AuthError("OmniRoute ha rechazado la clave (HTTP 403).")]
    anecdote_question.run_pending()
    anecdote.refresh_from_db()
    assert anecdote.question_status == State.PENDING
    assert text_ai.panel()["state"] == "paused"
    assert "HTTP 403" in text_ai.panel()["paused_message"]
    assert not anecdote_question.engine_available()
    assert not AiProviderStatus.objects.exclude(provider="text").exclude(paused_reason="").exists()
    # A transient error does not pause.
    text_ai.resume(make_user("admin", Role.ADMIN))
    free.answers = [base.Transient("HTTP 503"), QUESTION]
    anecdote_question.run_pending()
    assert text_ai.panel()["state"] == "ready"
    anecdote_question.run_pending()
    anecdote.refresh_from_db()
    assert anecdote.question == QUESTION


def test_a_new_configuration_lifts_the_pause(free, family, settings):
    text_ai.pause(text_ai.status_row(), base.AuthError("bad key"))
    text_ai.refresh_status()
    assert text_ai.paused()[0]
    settings.TEXT_AI_API_KEY = "another-key"
    text_ai.refresh_status()
    assert not text_ai.paused()[0]


def test_the_status_row_never_keeps_the_url_or_the_key(free, settings):
    settings.TEXT_AI_API_KEY = KEY
    row = text_ai.refresh_status()
    stored = json.dumps(row.models_info)
    assert KEY not in stored and "20128" not in stored
    assert row.models_info["host"] == "192.168.18.250"


def test_mask_everyone_hides_people_who_are_not_protagonists(family):
    Person.objects.create(display_name="Ramón Ortega")
    text = "Josefa y Luis invitaron a Ramón; Ortega trajo la luz."
    masked = anecdotes.mask_everyone(text, list(family))
    assert "Josefa" not in masked and "Luis" not in masked
    assert "Ramón" not in masked and "Ortega" not in masked
    assert "la luz" in masked


# ---------------------------------------------------------------------------
# Administración → IA
# ---------------------------------------------------------------------------


def test_the_admin_card_and_probar(client, free, family):
    admin = make_user("admin", Role.ADMIN)
    client.force_login(admin)
    page = client.get(reverse("admin_ai")).content.decode()
    assert "IA de texto (preguntas de anécdotas)" in page
    assert "Disponible" in page and "phototag" in page
    assert "20128" not in page  # neither the whole URL…
    assert "0 / 200" in page

    response = client.post(reverse("admin_text_ai_test"))
    assert response.status_code == 302
    assert text_ai.panel()["test_pending"]
    free.answers = [QUESTION]
    anecdote_question.run_pending()  # the worker's turn
    assert free.prompts[0].startswith("Protagonistas: 3.\n\n")
    assert not Anecdote.objects.exists()  # it touches no anecdote
    page = client.get(reverse("admin_ai")).content.decode()
    assert QUESTION in page
    assert "openai:groq/openai/gpt-oss-120b" in page
    assert "1 / 200" in page


def test_a_failed_test_says_why(client, free):
    client.force_login(make_user("admin", Role.ADMIN))
    client.post(reverse("admin_text_ai_test"))
    free.answers = [base.AuthError("OmniRoute ha rechazado la clave (HTTP 403).")]
    anecdote_question.run_pending()
    page = client.get(reverse("admin_ai")).content.decode()
    assert "HTTP 403" in page
    assert "Reanudar" in page
    client.post(reverse("admin_text_ai_resume"))
    assert text_ai.panel()["state"] == "ready"


def test_the_card_when_off(client, settings, db):
    settings.TEXT_AI_ENGINE = "off"
    text_ai.refresh_status()
    client.force_login(make_user("admin", Role.ADMIN))
    page = client.get(reverse("admin_ai")).content.decode()
    assert "Desactivada" in page


def test_only_administrators(client, free):
    client.force_login(make_user("bruno"))
    assert client.post(reverse("admin_text_ai_test")).status_code == 403
    assert client.post(reverse("admin_text_ai_resume")).status_code == 403
    client.logout()
    assert client.post(reverse("admin_text_ai_test")).status_code == 302  # to the login


@pytest.mark.usefixtures("anecdote_game")
def test_the_paid_requests_list_leaves_out_the_free_engine(client, free, family):
    write(make_user("alicia"), family)
    free.answers = [QUESTION]
    anecdote_question.run_pending()
    from catalog.services import ai_edit_jobs

    assert all(u.provider != "text" for u in ai_edit_jobs.summary()["usage"])


# ---------------------------------------------------------------------------
# anecdote_questions --redo-ai
# ---------------------------------------------------------------------------


def test_redo_ai_only_old_ai_questions(free, family, capsys):
    author = make_user("alicia")
    old, own, new = write(author, family), write(author, family), write(author, family)
    Anecdote.objects.filter(pk=old.pk).update(
        question="¿Quiénes vaciaron la nevera?",
        question_status=State.READY,
        question_source=Source.AI,
        question_prompt_version=None,
    )
    anecdote_question.apply_posted(author, own, "¿Quién vació la nevera?", list(family))
    Anecdote.objects.filter(pk=new.pk).update(
        question=QUESTION,
        question_status=State.READY,
        question_source=Source.AI,
        question_prompt_version=anecdote_question.QUESTION_PROMPT_VERSION,
    )
    call_command("anecdote_questions", "--redo-ai", "--dry-run")
    assert "1" in capsys.readouterr().out
    old.refresh_from_db()
    assert old.question_status == State.READY
    call_command("anecdote_questions", "--redo-ai")
    old.refresh_from_db(), own.refresh_from_db(), new.refresh_from_db()
    assert old.question_status == State.PENDING and old.question == ""
    assert own.question == "¿Quién vació la nevera?" and own.question_status == State.READY
    assert new.question == QUESTION
    assert STORY in old.text


def test_the_card_refreshes_itself_while_the_test_waits(client, free):
    import datetime

    client.force_login(make_user("admin", Role.ADMIN))
    client.post(reverse("admin_text_ai_test"))
    card = client.get(reverse("admin_text_ai_card")).content.decode()
    assert 'hx-trigger="every 3s"' in card
    # A worker that does not answer in 3 minutes is said, and the polling stops.
    AiProviderStatus.objects.filter(provider="text").update(
        check_requested_at=timezone.now() - datetime.timedelta(minutes=4)
    )
    card = client.get(reverse("admin_text_ai_card")).content.decode()
    assert "every 3s" not in card
    assert "El worker no ha hecho la prueba en 3 minutos" in card
    free.answers = [QUESTION]
    anecdote_question.run_pending()
    card = client.get(reverse("admin_text_ai_card")).content.decode()
    assert QUESTION in card and "every 3s" not in card
