"""The game question of an anecdote (docs/spec/anecdote-voice-and-question.md, part B).

A short headline that gives nobody away («¿Quiénes se comieron una empanada entera?"),
proposed by Google's text model or written by the author. Publishing never waits for it:
the anecdote is left `pending` and the worker asks for it, inside the paid AI budget, with
the names already hidden. An author's question is never touched by the AI.
"""

import hashlib
import logging

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _

from catalog.models import Anecdote, Person
from catalog.services import ai_budget, anecdotes

logger = logging.getLogger("catalog")

QUESTION_PROMPT_VERSION = 1
OPERATION = "anecdote_question"
QUESTION_MIN, QUESTION_MAX = 3, 90
DAILY_MAX = 5  # requests to the AI a day for one anecdote, «Proponer otra» included
PER_TICK = 10
POLL_SECONDS = 5
POLL_TIMES = 24  # 2 minutes of refreshing the preview
Source = Anecdote.QuestionSource
State = Anecdote.QuestionStatus

PROMPT = """Eres quien escribe las preguntas de un juego familiar de anécdotas. Te paso una \
anécdota; los jugadores tendrán que adivinar quiénes son sus protagonistas. Escribe una sola \
pregunta corta (máximo 12 palabras), en español de España, que resuma de qué va la anécdota \
con gracia y despierte la curiosidad, como un titular.

Reglas:
- No pongas ningún nombre propio, apodo ni pronombre que identifique a nadie (ni «yo», ni \
«mamá», ni «la abuela», ni «los primos»). Usa «quién» o «quiénes».
- Usa «quiénes» si la anécdota tiene varios protagonistas (te digo cuántos).
- No reveles el desenlace si es la gracia de la historia.
- Responde solo con la pregunta, entre «¿» y «?», sin comillas ni nada más.

Ejemplo. Anécdota: «Volvían de fiesta… había una empanada de carne del tamaño de la bandeja \
del horno… la empanada no llegó viva al día siguiente…» (3 protagonistas) → ¿Quiénes se \
comieron una empanada entera?

Anécdota ({count}): «{text}»"""

CORRECTION = "La pregunta anterior no cumplía: {reason}. Vuelve a escribirla cumpliendo las reglas."

# Why a question is not valid: the Spanish sent to Google in the correction, and the text
# shown to the author (translated).
REASONS = {
    "marks": "debe empezar por «¿» y acabar en «?»",
    "length": f"debe tener entre {QUESTION_MIN} y {QUESTION_MAX} caracteres",
    "lines": "debe ser una sola línea",
    "protagonist": "nombra a un protagonista",
    "person": "contiene el nombre de una persona",
}


def _shown_reason(code):
    return {
        "marks": _("La pregunta debe empezar por «¿» y acabar en «?»."),
        "length": _("La pregunta debe tener entre %(min)d y %(max)d caracteres.")
        % {"min": QUESTION_MIN, "max": QUESTION_MAX},
        "lines": _("La pregunta debe ser una sola línea."),
        "protagonist": _("La pregunta no puede nombrar a los protagonistas."),
        "person": _("La pregunta no puede llevar el nombre de nadie."),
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


def problem(question, protagonists):
    """Why `question` cannot be the game question (a REASONS code), or "" if it can."""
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
    return ""


def clean_author_question(question, protagonists):
    """The author's question, checked; raises ValidationError({"question": …})."""
    question = str(question or "").strip()
    if "\n" not in question:
        question = " ".join(question.split())
    code = problem(question, protagonists)
    if code:
        raise ValidationError({"question": _shown_reason(code)})
    return question


# ---------------------------------------------------------------------------
# Changes from the interface
# ---------------------------------------------------------------------------


def engine_available(now=None):
    """Google's AI can propose questions now: the worker has a key and it is not paused."""
    from catalog.services import ai_edit_jobs

    return ai_edit_jobs.offered() and not ai_edit_jobs.paused(now=now)[0]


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
    protagonists = list(anecdote.protagonists.all()) if protagonists is None else protagonists
    count = len(protagonists)
    label = "1 protagonista" if count == 1 else f"{count} protagonistas"
    return PROMPT.format(count=label, text=anecdotes.mask(anecdote.text, protagonists))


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


def estimate(provider, prompt, model):
    """USD reserved for one request: about a token every 3 characters, the full output."""
    from scanner.services.ai_edit.gemini import TEXT_MAX_TOKENS

    return provider.text_cost(model, len(prompt) // 3 + 1, TEXT_MAX_TOKENS)


def _ask(provider, row, anecdote, prompt, model, now):
    """One request inside the budget → the answer, or None (nothing sent or it failed:
    `stop` says whether to stop the whole turn)."""
    from catalog.services import ai_edit_jobs
    from scanner.services.ai_edit import base

    usage = ai_budget.reserve(
        model=model,
        operation=OPERATION,
        size="",
        batched=False,
        estimate=estimate(provider, prompt, model),
        now=now,
    )
    if usage is None:
        return None, "budget"
    _count_attempt(anecdote, timezone.localdate(now))
    started = timezone.now()
    try:
        answer, tokens_in, tokens_out = provider.text(prompt, model=model)
    except base.AiEditError as exc:
        ai_budget.release(usage, str(exc))
        if exc.pause:
            ai_edit_jobs._pause(row, exc, now)
            return None, "paused"
        logger.warning(
            "event=anecdote_question_error anecdote=%s kind=%s", anecdote.pk, type(exc).__name__
        )
        return None, "refused" if isinstance(exc, base.Refused) else "transient"
    ai_budget.charge(usage, real=provider.text_cost(model, tokens_in, tokens_out))
    logger.info(
        "event=anecdote_question anecdote=%s seconds=%.1f tokens_in=%s tokens_out=%s",
        anecdote.pk,
        (timezone.now() - started).total_seconds(),
        tokens_in,
        tokens_out,
    )
    return answer.strip().strip("\"'«»").strip(), ""


def generate(anecdote, provider, row, now=None):
    """Ask for the question of one anecdote: one try and, if it breaks a rule, one more with
    the correction. → "ready", "failed", or why nothing was done ("budget", "paused",
    "transient", "limit")."""
    model = settings.GEMINI_TEXT_MODEL
    protagonists = list(anecdote.protagonists.all())
    prompt = prompt_for(anecdote, protagonists)
    today = timezone.localdate(now)
    for attempt in range(2):
        if attempts_today(anecdote, today) >= DAILY_MAX:
            if attempt:
                break
            return "limit"
        answer, stop = _ask(provider, row, anecdote, prompt, model, now)
        if stop in ("budget", "paused", "transient"):
            return stop
        if stop == "refused":
            break
        code = problem(answer, protagonists)
        if not code:
            Anecdote.objects.filter(pk=anecdote.pk, question_status=State.PENDING).exclude(
                question_source=Source.AUTHOR
            ).update(
                question=answer,
                question_status=State.READY,
                question_source=Source.AI,
                question_text_hash=text_hash(anecdote.text),
            )
            return "ready"
        logger.info("event=anecdote_question_invalid anecdote=%s reason=%s", anecdote.pk, code)
        prompt = (
            f"{prompt_for(anecdote, protagonists)}\n\nPregunta anterior: {answer}\n"
            + CORRECTION.format(reason=REASONS[code])
        )
    Anecdote.objects.filter(pk=anecdote.pk, question_status=State.PENDING).update(
        question_status=State.FAILED, question_text_hash=text_hash(anecdote.text)
    )
    return "failed"


def run_pending(now=None, limit=PER_TICK):
    """Worker job: the pending questions, a few at a time, while the budget allows."""
    from catalog.services import ai_edit_jobs
    from scanner.services import ai_edit

    provider = ai_edit.get_provider()
    if provider is None:
        return 0
    row = ai_edit_jobs.status()
    done = 0
    for anecdote in due(now)[:limit]:
        if ai_edit_jobs.paused(row, now)[0]:
            break
        result = generate(anecdote, provider, row, now)
        if result in ("budget", "paused"):
            break
        done += result in ("ready", "failed")
    return done


def missing():
    """Anecdotes without a question the AI could propose (for anecdote_questions)."""
    return Anecdote.objects.exclude(question_source=Source.AUTHOR).filter(
        question_status__in=(State.NONE, State.FAILED)
    )


def estimated_cost(rows):
    """USD of asking for the question of each of `rows` once (without a key: the prices)."""
    from scanner.services.ai_edit.gemini import Gemini

    provider = Gemini(api_key="")
    model = settings.GEMINI_TEXT_MODEL
    return round(sum(estimate(provider, prompt_for(anecdote), model) for anecdote in rows), 6)


def queue_missing(limit=None):
    """anecdote_questions: the anecdotes without a question go to `pending` (the worker
    asks for them within the budget). Returns how many."""
    ids = missing().order_by("pk").values_list("pk", flat=True)
    ids = list(ids[:limit] if limit else ids)
    return Anecdote.objects.filter(pk__in=ids).update(question_status=State.PENDING, question="")
