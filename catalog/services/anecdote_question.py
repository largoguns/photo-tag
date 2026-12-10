"""The game question of an anecdote (docs/spec/anecdote-voice-and-question.md, part B).

A short headline that gives nobody away («¿Quiénes se comieron una empanada entera?"),
proposed by the text engine (catalog/services/text_ai.py: OmniRoute's free models or
Gemini) or written by the author. Publishing never waits for it: the anecdote is left
`pending` and the worker asks for it with everyone's names hidden. An author's question is
never touched by the AI.
"""

import hashlib
import logging
import re

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _

from catalog.models import Anecdote, Person
from catalog.services import anecdotes

logger = logging.getLogger("catalog")

QUESTION_PROMPT_VERSION = 2
OPERATION = "anecdote_question"
QUESTION_MIN, QUESTION_MAX = 3, 90
MAX_WORDS = 14
DAILY_MAX = 5  # requests to the AI a day for one anecdote, «Proponer otra» included
PER_TICK = 10
POLL_SECONDS = 5
POLL_TIMES = 24  # 2 minutes of refreshing the preview
Source = Anecdote.QuestionSource
State = Anecdote.QuestionStatus

# Version 2: the rules in the system message, the anecdote in the user one. The family's
# real anecdote (the pie) is never an example: a model could copy it.
SYSTEM = """Escribes las preguntas de un juego familiar de anécdotas. Los jugadores leen la \
anécdota con los nombres tapados y tienen que adivinar quiénes son los protagonistas.

Escribe UNA pregunta corta (máximo 10 palabras), en español de España, que empiece por \
«¿Quién» o «¿Quiénes» y pregunte por LO QUE HICIERON los protagonistas: la acción más \
llamativa o graciosa de la historia, dicha de forma directa y con chispa.

Reglas:
- La pregunta cuenta lo que pasó; lo único que no dice es QUIÉN.
- Ningún nombre propio, apodo ni palabra que identifique a alguien (ni «yo», ni «mamá», ni \
«la abuela», ni «los primos»).
- «¿Quiénes» si hay varios protagonistas; «¿Quién» si hay uno. El verbo concuerda: \
«¿Quiénes se comieron…», «¿Quién se comió…».
- Nombra la cosa o la situación; no uses pronombres sin referente («¿Quiénes se la \
comieron?» no vale).
- Responde solo con la pregunta, entre «¿» y «?», sin comillas ni nada más.

Ejemplos:
- Anécdota: de pequeña se escondió en el armario durante una mudanza y la buscaron toda la \
tarde (1 protagonista) → ¿Quién se pasó la mudanza escondida en un armario?
- Anécdota: dos hermanos pintaron el coche del vecino con témperas para «arreglarlo» \
(2 protagonistas) → ¿Quiénes le pintaron el coche al vecino con témperas?"""

CORRECTION = "La pregunta anterior no cumplía: {reason}. Vuelve a escribirla cumpliendo las reglas."

# Why a question is not valid: the Spanish sent in the correction, and the text shown to
# the author (translated).
REASONS = {
    "marks": "debe empezar por «¿» y acabar en «?»",
    "length": f"debe tener entre {QUESTION_MIN} y {QUESTION_MAX} caracteres",
    "lines": "debe ser una sola línea",
    "protagonist": "nombra a un protagonista",
    "person": "contiene el nombre de una persona",
    "start": "debe empezar por «¿Quién» o «¿Quiénes»",
    "number": (
        "usa «quiénes» si hay varios protagonistas y «quién» si hay uno, con el verbo en el "
        "mismo número"
    ),
    "words": "es demasiado larga",
}
# «¿Quién…», «¿Quiénes…», «¿A quién…», «¿De quiénes…»…
START = re.compile(r"^¿(?:(?:a|de|con|para|por)\s+)?(quién(?:es)?)\b", re.IGNORECASE)


def user_message(count, masked_text):
    """The user message of version 2: how many protagonists and the hidden text."""
    return f"Protagonistas: {count}.\n\n{masked_text}"


def _shown_reason(code):
    return {
        "marks": _("La pregunta debe empezar por «¿» y acabar en «?»."),
        "length": _("La pregunta debe tener entre %(min)d y %(max)d caracteres.")
        % {"min": QUESTION_MIN, "max": QUESTION_MAX},
        "lines": _("La pregunta debe ser una sola línea."),
        "protagonist": _("La pregunta no puede nombrar a los protagonistas."),
        "person": _("La pregunta no puede llevar el nombre de nadie."),
        "start": _("La pregunta debe empezar por «¿Quién» o «¿Quiénes»."),
        "number": _("Usa «quiénes» si hay varios protagonistas y «quién» si hay uno."),
        "words": _("La pregunta es demasiado larga."),
    }[code]


def text_hash(text):
    return hashlib.sha256(text.encode()).hexdigest()


# ---------------------------------------------------------------------------
# Checking a question (the AI's and the author's)
# ---------------------------------------------------------------------------


def _catalog_names():
    return set(
        Person.objects.active()
        .filter(merged_into__isnull=True, is_provisional=False)
        .values_list("display_name", flat=True)
    )


def problem(question, protagonists, author=False):
    """Why `question` cannot be the game question (a REASONS code), or "" if it can. The
    author's own may be written as they like (only the form and the names are checked)."""
    if "\n" in question or "\r" in question:
        return "lines"
    if not QUESTION_MIN <= len(question) <= QUESTION_MAX:
        return "length"
    if not (question.startswith("¿") and question.endswith("?")):
        return "marks"
    if anecdotes.MASK in question or anecdotes.mask(question, protagonists) != question:
        return "protagonist"
    names = {name.strip() for name in _catalog_names() if name and name.strip()}
    # Anyone's name, written as a name (with its capital): «la luz» is not Luz.
    if any(question[start].isupper() for start, _end in anecdotes.spans(question, names)):
        return "person"
    if author:
        return ""
    match = START.match(question)
    if match is None:
        return "start"
    plural = match.group(1).lower().endswith("es")
    if plural != (len(protagonists) > 1):
        return "number"
    if len(question.split()) > MAX_WORDS:
        return "words"
    return ""


def clean_author_question(question, protagonists):
    """The author's question, checked; raises ValidationError({"question": …})."""
    question = str(question or "").strip()
    if "\n" not in question:
        question = " ".join(question.split())
    code = problem(question, protagonists, author=True)
    if code:
        raise ValidationError({"question": _shown_reason(code)})
    return question


# ---------------------------------------------------------------------------
# Changes from the interface
# ---------------------------------------------------------------------------


def engine_available(now=None):
    """The text engine can propose questions now (the worker said so and it is not paused)."""
    from catalog.services import text_ai

    return text_ai.available(now)


def queue(anecdote, save=True):
    """Ask the AI for a question (on publishing or changing the text). Never the author's."""
    if anecdote.question_source == Source.AUTHOR:
        return False
    # An AI question of an older text is stale: none until the new one comes.
    anecdote.question_status, anecdote.question = State.PENDING, ""
    if save:
        Anecdote.objects.filter(pk=anecdote.pk).update(question_status=State.PENDING, question="")
    return True


def text_changed(anecdote):
    """After an edit: a new text means a new AI question (the author's stays)."""
    if anecdote.question_source == Source.AUTHOR:
        return False
    if anecdote.question_status != State.NONE and anecdote.question_text_hash == text_hash(
        anecdote.text
    ):
        return False
    return queue(anecdote)


def apply_posted(user, anecdote, posted, protagonists, before=""):
    """The question field of the form, if it changed from what the form showed (`before`):
    the author's own question, or removing it (an empty field where there was one).
    Returns True if it changed."""
    if posted is None:
        return False
    posted = posted.strip()
    if posted == (before or "").strip():
        return False
    if not anecdotes.can_change(user, anecdote):
        raise PermissionDenied
    if posted:
        anecdote.question = clean_author_question(posted, protagonists)
        anecdote.question_status = State.READY
    else:
        anecdote.question = ""
        anecdote.question_status = State.NONE
    anecdote.question_source = Source.AUTHOR
    anecdote.question_text_hash = text_hash(anecdote.text)
    Anecdote.objects.filter(pk=anecdote.pk).update(
        question=anecdote.question,
        question_status=anecdote.question_status,
        question_source=anecdote.question_source,
        question_text_hash=anecdote.question_text_hash,
    )
    return True


def attempts_today(anecdote, today=None):
    today = today or timezone.localdate()
    return anecdote.question_attempts if anecdote.question_attempts_on == today else 0


def propose_again(user, anecdote):
    """«Proponer otra»: back to the AI (it counts for the daily maximum)."""
    if not anecdotes.can_change(user, anecdote):
        raise PermissionDenied
    if attempts_today(anecdote) >= DAILY_MAX:
        raise ValidationError(
            _("Ya se han pedido %(max)d preguntas hoy para esta anécdota. Prueba mañana.")
            % {"max": DAILY_MAX}
        )
    anecdote.question_source = Source.AI
    queue(anecdote)
    Anecdote.objects.filter(pk=anecdote.pk).update(question_source=Source.AI)
    return anecdote


def view_state(anecdote=None, now=None):
    """What the author sees of the question: «pending», «ready», «failed» (or no engine,
    which looks the same: write one) and «author» (their own)."""
    if anecdote is None:
        return "pending" if engine_available(now) else "failed"
    if anecdote.question and anecdote.question_status == State.READY:
        return "ready"
    if anecdote.question_source == Source.AUTHOR:
        return "failed"
    if anecdote.question_status == State.PENDING and engine_available(now):
        return "pending"
    return "failed"


# ---------------------------------------------------------------------------
# The worker
# ---------------------------------------------------------------------------


def prompt_for(anecdote, protagonists=None):
    """The user message: how many protagonists and the text with EVERYONE hidden (not only
    the protagonists: with free providers, as little as possible leaves home)."""
    protagonists = list(anecdote.protagonists.all()) if protagonists is None else protagonists
    return user_message(len(protagonists), anecdotes.mask_everyone(anecdote.text, protagonists))


def due(now=None):
    """Anecdotes waiting for their question, without today's maximum spent."""
    today = timezone.localdate(now)
    spent = Q(question_attempts_on=today, question_attempts__gte=DAILY_MAX)
    return (
        Anecdote.objects.filter(question_status=State.PENDING)
        .exclude(question_source=Source.AUTHOR)
        .exclude(spent)
        .order_by("updated_at", "pk")
    )


def _count_attempt(anecdote, today):
    if anecdote.question_attempts_on != today:
        anecdote.question_attempts, anecdote.question_attempts_on = 0, today
    anecdote.question_attempts += 1
    Anecdote.objects.filter(pk=anecdote.pk).update(
        question_attempts=anecdote.question_attempts,
        question_attempts_on=anecdote.question_attempts_on,
    )


def generate(anecdote, engine, row=None, now=None):
    """Ask for the question of one anecdote: one try and, if it breaks a rule, one more with
    the correction. → "ready", "failed", or why nothing was done ("budget", "limit",
    "paused", "transient", "daily")."""
    from catalog.services import text_ai

    protagonists = list(anecdote.protagonists.all())
    message = prompt_for(anecdote, protagonists)
    today = timezone.localdate(now)
    for attempt in range(2):
        if attempts_today(anecdote, today) >= DAILY_MAX:
            if attempt:
                break
            return "daily"
        try:
            answer = text_ai.ask(engine, SYSTEM, message, OPERATION, now, row)
        except text_ai.Stop as stop:
            if stop.reason == "refused":
                _count_attempt(anecdote, today)
                break
            return stop.reason
        _count_attempt(anecdote, today)
        text = answer.text.strip().strip("\"'«»").strip()
        logger.info(
            "event=anecdote_question anecdote=%s engine=%s provider=%s model=%s seconds=%.1f "
            "tokens_in=%s tokens_out=%s",
            anecdote.pk,
            engine.name,
            answer.info.get("x-omniroute-provider", ""),
            answer.info.get("x-omniroute-model") or answer.info.get("model") or engine.model,
            answer.seconds,
            answer.tokens_in,
            answer.tokens_out,
        )
        code = problem(text, protagonists)
        if not code:
            Anecdote.objects.filter(pk=anecdote.pk, question_status=State.PENDING).exclude(
                question_source=Source.AUTHOR
            ).update(
                question=text,
                question_status=State.READY,
                question_source=Source.AI,
                question_text_hash=text_hash(anecdote.text),
                question_engine=answer.engine,
                question_prompt_version=QUESTION_PROMPT_VERSION,
                question_generated_at=timezone.now(),
            )
            return "ready"
        logger.info("event=anecdote_question_invalid anecdote=%s reason=%s", anecdote.pk, code)
        message = (
            f"{prompt_for(anecdote, protagonists)}\n\nPregunta anterior: {text}\n"
            + CORRECTION.format(reason=REASONS[code])
        )
    Anecdote.objects.filter(pk=anecdote.pk, question_status=State.PENDING).update(
        question_status=State.FAILED, question_text_hash=text_hash(anecdote.text)
    )
    return "failed"


def run_pending(now=None, limit=PER_TICK):
    """Worker job: the status of the text engine, «Probar», and the pending questions, a
    few at a time, while the engine, its daily maximum or the budget allow."""
    from catalog.services import text_ai as text_service
    from scanner.services import text_ai

    row = text_service.refresh_status(now)
    text_service.run_test_if_asked(now)
    engine = text_ai.get_engine()
    if engine is None:
        return 0
    from catalog.services import anecdote_mood

    if not anecdotes.game_enabled():
        # Story mode: titles instead of game questions (those stay pending, unused).
        from catalog.services import anecdote_title

        done = anecdote_title.run_pending(engine, row, now, limit)
    else:
        done = 0
        for anecdote in due(now)[:limit]:
            result = generate(anecdote, engine, row, now)
            if result in ("budget", "limit", "paused", "transient"):
                break  # the next turn tries again
            done += result in ("ready", "failed")
    # The tones, in both modes (they pick the videos' music).
    return done + anecdote_mood.run_pending(engine, row, now, limit)


def missing():
    """Anecdotes without a question the AI could propose (for anecdote_questions)."""
    return Anecdote.objects.exclude(question_source=Source.AUTHOR).filter(
        question_status__in=(State.NONE, State.FAILED)
    )


def estimated_cost(rows):
    """USD of asking for the question of each of `rows` once: 0 with the free engine; with
    Gemini, its prices (without a key)."""
    if (settings.TEXT_AI_ENGINE or "").strip().lower() != "gemini":
        return 0.0
    from scanner.services.ai_edit.gemini import TEXT_MAX_TOKENS, Gemini

    provider = Gemini(api_key="")
    model = settings.GEMINI_TEXT_MODEL
    return round(
        sum(
            provider.text_cost(model, (len(SYSTEM) + len(prompt_for(a))) // 3, TEXT_MAX_TOKENS)
            for a in rows
        ),
        6,
    )


def queue_missing(limit=None, rows=None):
    """anecdote_questions: the anecdotes without a question (or `rows`) go to `pending`
    (the worker asks for them). Returns how many."""
    ids = (rows if rows is not None else missing()).order_by("pk").values_list("pk", flat=True)
    ids = list(ids[:limit] if limit else ids)
    return Anecdote.objects.filter(pk__in=ids).update(question_status=State.PENDING, question="")


def outdated():
    """AI questions made with older instructions (anecdote_questions --redo-ai). Never the
    author's."""
    return Anecdote.objects.filter(question_source=Source.AI, question_status=State.READY).filter(
        Q(question_prompt_version__isnull=True)
        | Q(question_prompt_version__lt=QUESTION_PROMPT_VERSION)
    )
