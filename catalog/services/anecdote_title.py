"""The title of an anecdote outside the game (docs/spec/anecdotes.md, story mode).

A short headline («La empanada que no llegó al día siguiente»), proposed by the text engine
with everyone's names hidden (privacy towards the provider) or written by the author, whose
title the AI never touches. It works like the game question
(catalog/services/anecdote_question.py): `pending` on publishing or when the text changes,
asked for by the worker, with the same daily maximum per anecdote. Without a title, the
beginning of the text is shown (`shown`), never saved.
"""

import logging

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _

from catalog.models import Anecdote
from catalog.services import anecdote_question, anecdotes

logger = logging.getLogger("catalog")

TITLE_PROMPT_VERSION = 1
OPERATION = "anecdote_title"
TITLE_MIN, TITLE_MAX = 3, 90
MAX_WORDS = 12
FALLBACK_CHARS = 60
PER_TICK = anecdote_question.PER_TICK
Source = Anecdote.QuestionSource
State = Anecdote.QuestionStatus

SYSTEM = """Escribes el título de una anécdota familiar para una galería de vídeos. Escribe \
UN titular corto (máximo 9 palabras), en español de España, que resuma lo que pasó de forma \
directa y con chispa, como el título de un cuento. Sin nombres propios ni palabras que \
identifiquen a alguien («yo», «mamá», «los primos»): habla de lo que pasó. Sin comillas, sin \
signos de interrogación ni punto final. Responde solo con el título.

Ejemplos:
- de pequeña se escondió en el armario durante una mudanza y la buscaron toda la tarde → La \
mudanza del armario
- dos hermanos pintaron el coche del vecino con témperas para «arreglarlo» → El coche del \
vecino, a témpera"""

CORRECTION = "El título anterior no cumplía: {reason}. Vuelve a escribirlo cumpliendo las reglas."

REASONS = {
    "length": f"debe tener entre {TITLE_MIN} y {TITLE_MAX} caracteres",
    "lines": "debe ser una sola línea",
    "question": "no puede ser una pregunta",
    "person": "contiene el nombre de una persona",
    "words": "es demasiado largo",
}
QUOTES = "\"'«»“”‘’"


def _shown_reason(code):
    return {
        "length": _("El título debe tener entre %(min)d y %(max)d caracteres.")
        % {"min": TITLE_MIN, "max": TITLE_MAX},
        "lines": _("El título debe ser una sola línea."),
        "question": _("El título no puede ser una pregunta."),
        "person": _("El título no puede llevar el nombre de nadie."),
        "words": _("El título es demasiado largo."),
    }[code]


def tidy(title):
    """Quotes at the start or the end out, spaces normalised."""
    title = str(title or "").strip().strip(QUOTES).strip()
    return title if "\n" in title or "\r" in title else " ".join(title.split())


def problem(title, author=False, protagonists=()):
    """Why `title` cannot be the title (a REASONS code), or "" if it can. The author's
    may have names and be longer: only its form is checked. Names: anyone's of the
    catalogue and the protagonists' (with their nicknames)."""
    if "\n" in title or "\r" in title:
        return "lines"
    if not TITLE_MIN <= len(title) <= TITLE_MAX:
        return "length"
    if author:
        return ""
    if "¿" in title or "?" in title:
        return "question"
    if protagonists and anecdotes.mask(title, protagonists) != title:
        return "person"
    names = {name.strip() for name in anecdote_question._catalog_names() if name and name.strip()}
    if any(title[start].isupper() for start, _end in anecdotes.spans(title, names)):
        return "person"
    if len(title.split()) > MAX_WORDS:
        return "words"
    return ""


def clean_author_title(title):
    """The author's title, checked; raises ValidationError({"title": …})."""
    title = tidy(title)
    code = problem(title, author=True)
    if code:
        raise ValidationError({"title": _shown_reason(code)})
    return title


def fallback(text):
    """The beginning of the text, cut at the last whole word before 60 characters, with
    «…» (shown while there is no title; never saved)."""
    text = " ".join(str(text or "").split())
    if len(text) <= FALLBACK_CHARS:
        return text
    cut = text[:FALLBACK_CHARS]
    if " " in cut:
        cut = cut[: cut.rindex(" ")]
    return cut.rstrip(" ,;:.-—") + "…"


def shown(anecdote):
    """The title to show: its own when ready, else the beginning of the text."""
    if anecdote.title and anecdote.title_status == State.READY:
        return anecdote.title
    return fallback(anecdote.text)


def headline(anecdote):
    """What heads an anecdote: its title in story mode; in game mode, its question once
    ready ("" until then)."""
    if not anecdotes.game_enabled():
        return shown(anecdote)
    if anecdote.question and anecdote.question_status == State.READY:
        return anecdote.question
    return ""


# ---------------------------------------------------------------------------
# Changes from the interface
# ---------------------------------------------------------------------------


def queue(anecdote, save=True):
    """Ask the AI for a title (on publishing or changing the text). Never the author's."""
    if anecdote.title_source == Source.AUTHOR:
        return False
    anecdote.title_status, anecdote.title = State.PENDING, ""
    if save:
        Anecdote.objects.filter(pk=anecdote.pk).update(title_status=State.PENDING, title="")
    return True


def text_changed(anecdote):
    """After an edit: a new text means a new AI title (the author's stays)."""
    if anecdote.title_source == Source.AUTHOR:
        return False
    if anecdote.title_status != State.NONE and anecdote.title_text_hash == (
        anecdote_question.text_hash(anecdote.text)
    ):
        return False
    return queue(anecdote)


def apply_posted(user, anecdote, posted, before=""):
    """The title field of the form, if it changed from what the form showed (`before`):
    the author's own title, or back to the AI's (an empty field). Returns True if changed."""
    if posted is None:
        return False
    posted = tidy(posted)
    if posted == (before or "").strip():
        return False
    if not anecdotes.can_change(user, anecdote):
        raise PermissionDenied
    if posted:
        anecdote.title = clean_author_title(posted)
        anecdote.title_status = State.READY
        anecdote.title_source = Source.AUTHOR
        anecdote.title_text_hash = anecdote_question.text_hash(anecdote.text)
        Anecdote.objects.filter(pk=anecdote.pk).update(
            title=anecdote.title,
            title_status=anecdote.title_status,
            title_source=anecdote.title_source,
            title_text_hash=anecdote.title_text_hash,
        )
    else:
        anecdote.title_source = Source.AI
        Anecdote.objects.filter(pk=anecdote.pk).update(title_source=Source.AI)
        queue(anecdote)
    return True


def view_state(anecdote=None, now=None):
    """«pending», «ready», «failed» (or no engine: the beginning of the text is shown) and,
    for the author's, «ready» too."""
    if anecdote is None:
        return "pending" if anecdote_question.engine_available(now) else "failed"
    if anecdote.title and anecdote.title_status == State.READY:
        return "ready"
    if anecdote.title_status == State.PENDING and anecdote_question.engine_available(now):
        return "pending"
    return "failed"


# ---------------------------------------------------------------------------
# The worker
# ---------------------------------------------------------------------------


def prompt_for(anecdote, protagonists=None):
    """The text with EVERYONE hidden (as little as possible leaves home)."""
    protagonists = list(anecdote.protagonists.all()) if protagonists is None else protagonists
    return anecdotes.mask_everyone(anecdote.text, protagonists)


def due(now=None):
    """Anecdotes waiting for their title, without today's maximum spent."""
    today = timezone.localdate(now)
    spent = Q(question_attempts_on=today, question_attempts__gte=anecdote_question.DAILY_MAX)
    return (
        Anecdote.objects.filter(title_status=State.PENDING)
        .exclude(title_source=Source.AUTHOR)
        .exclude(spent)
        .order_by("updated_at", "pk")
    )


def generate(anecdote, engine, row=None, now=None):
    """Ask for the title of one anecdote: one try and, if it breaks a rule, one more with
    the correction. → "ready", "failed", or why nothing was done (as the question's)."""
    from catalog.services import text_ai

    message = prompt_for(anecdote)
    today = timezone.localdate(now)
    for attempt in range(2):
        if anecdote_question.attempts_today(anecdote, today) >= anecdote_question.DAILY_MAX:
            if attempt:
                break
            return "daily"
        try:
            answer = text_ai.ask(engine, SYSTEM, message, OPERATION, now, row)
        except text_ai.Stop as stop:
            if stop.reason == "refused":
                anecdote_question._count_attempt(anecdote, today)
                break
            return stop.reason
        anecdote_question._count_attempt(anecdote, today)
        text = tidy(answer.text).rstrip(".").strip()
        logger.info(
            "event=anecdote_title anecdote=%s engine=%s seconds=%.1f tokens_in=%s tokens_out=%s",
            anecdote.pk,
            engine.name,
            answer.seconds,
            answer.tokens_in,
            answer.tokens_out,
        )
        code = problem(text, protagonists=list(anecdote.protagonists.all()))
        if not code:
            Anecdote.objects.filter(pk=anecdote.pk, title_status=State.PENDING).exclude(
                title_source=Source.AUTHOR
            ).update(
                title=text,
                title_status=State.READY,
                title_source=Source.AI,
                title_text_hash=anecdote_question.text_hash(anecdote.text),
                title_prompt_version=TITLE_PROMPT_VERSION,
            )
            return "ready"
        logger.info("event=anecdote_title_invalid anecdote=%s reason=%s", anecdote.pk, code)
        message = f"{prompt_for(anecdote)}\n\nTítulo anterior: {text}\n" + CORRECTION.format(
            reason=REASONS[code]
        )
    Anecdote.objects.filter(pk=anecdote.pk, title_status=State.PENDING).update(
        title_status=State.FAILED, title_text_hash=anecdote_question.text_hash(anecdote.text)
    )
    return "failed"


def run_pending(engine, row=None, now=None, limit=PER_TICK):
    """The pending titles, a few at a time (called from anecdote_question.run_pending)."""
    done = 0
    for anecdote in due(now)[:limit]:
        result = generate(anecdote, engine, row, now)
        if result in ("budget", "limit", "paused", "transient"):
            break
        done += result in ("ready", "failed")
    return done


def missing():
    """Anecdotes without a title the AI could propose (anecdote_questions --titles)."""
    return Anecdote.objects.exclude(title_source=Source.AUTHOR).filter(
        title_status__in=(State.NONE, State.FAILED)
    )


def queue_missing(limit=None, rows=None):
    ids = (rows if rows is not None else missing()).order_by("pk").values_list("pk", flat=True)
    ids = list(ids[:limit] if limit else ids)
    return Anecdote.objects.filter(pk__in=ids).update(title_status=State.PENDING, title="")
