"""The tone of an anecdote (docs/spec/anecdote-videos.md, 3.5): one of ANECDOTE_MOODS, each
one a music tag of the same name that picks the song of its video.

Guessed by the text engine from the text with everyone's names hidden (as the title and
the question, in the same worker loop and with the same daily maximum per anecdote), or
chosen by the author, whose tone the AI never touches. `mood_text_hash` says from which
text it was guessed; PENDING while it waits for the AI.
"""

import logging
import re

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _

from catalog.models import Anecdote
from catalog.services import anecdote_question, anecdotes
from catalog.services.names import name_key

logger = logging.getLogger("catalog")

OPERATION = "anecdote_mood"
PENDING = "pending"  # in mood_text_hash: waiting for the AI
PER_TICK = anecdote_question.PER_TICK
Source = Anecdote.QuestionSource

SYSTEM = (
    "Lee esta anécdota familiar y elige el tono que mejor le va para ponerle música de "
    "fondo. Responde solo con una de estas palabras, tal cual: {moods}."
)
CORRECTION = "Responde solo con una de las palabras de la lista."


def moods():
    """[(key, name)] of the tones, in the order of ANECDOTE_MOODS."""
    return [(name_key(name), name) for name in settings.ANECDOTE_MOODS]


def name_of(key):
    """The tone's name («Nostálgico») from its key («nostalgico»), or ""."""
    return dict(moods()).get(key or "", "")


def system():
    return SYSTEM.format(moods=", ".join(name for _key, name in moods()))


def parse(answer):
    """The key of the tone in `answer` (case, accents and signs aside), or ""."""
    key = name_key(re.sub(r"[^\w\s]", " ", str(answer or ""))).strip()
    known = dict(moods())
    return key if key in known else ""


# ---------------------------------------------------------------------------
# Changes from the interface
# ---------------------------------------------------------------------------


def queue(anecdote, save=True):
    """Ask the AI for the tone (on publishing or changing the text). Never the author's,
    and nothing without tones (ANECDOTE_MOODS empty)."""
    if anecdote.mood_source == Source.AUTHOR or not moods():
        return False
    anecdote.mood_text_hash = PENDING
    if save:
        Anecdote.objects.filter(pk=anecdote.pk).update(mood_text_hash=PENDING)
    return True


def text_changed(anecdote):
    """After an edit: a new text means guessing the AI's tone again (the author's stays)."""
    if anecdote.mood_source == Source.AUTHOR or anecdote.mood_text_hash == PENDING:
        return False
    if anecdote.mood_text_hash == anecdote_question.text_hash(anecdote.text):
        return False
    return queue(anecdote)


NONE = "none"  # the form's «Sin tono»: chosen by hand, no tone (the fallback music)


def form_value(anecdote):
    """What the «Tono» field shows: "" (La IA lo elegirá), a tone, or NONE."""
    if anecdote is None or anecdote.mood_source != Source.AUTHOR:
        return ""
    return anecdote.mood or NONE


def apply_posted(user, anecdote, posted):
    """The «Tono» field of the form, if it changed: a tone chosen by hand or «Sin tono»
    (author), or «La IA lo elegirá» (empty: back to the AI, which guesses it again).
    True if changed."""
    if posted is None:
        return False
    posted = posted if posted in dict(moods()) or posted == NONE else ""
    if posted == form_value(anecdote):
        return False
    if not anecdotes.can_change(user, anecdote):
        raise PermissionDenied
    if posted:
        mood = "" if posted == NONE else posted
        anecdote.mood, anecdote.mood_source = mood, Source.AUTHOR
        anecdote.mood_text_hash = anecdote_question.text_hash(anecdote.text)
        Anecdote.objects.filter(pk=anecdote.pk).update(
            mood=mood, mood_source=Source.AUTHOR, mood_text_hash=anecdote.mood_text_hash
        )
    else:
        anecdote.mood, anecdote.mood_source = "", Source.AI
        Anecdote.objects.filter(pk=anecdote.pk).update(mood="", mood_source=Source.AI)
        queue(anecdote)
    return True


def describe(anecdote):
    """«Tono: Divertido (lo eligió la IA)», «… (elegido a mano)», or "" without a tone."""
    name = name_of(anecdote.mood)
    if not name:
        return ""
    if anecdote.mood_source == Source.AUTHOR:
        return _("Tono: %(mood)s (elegido a mano)") % {"mood": name}
    return _("Tono: %(mood)s (lo eligió la IA)") % {"mood": name}


# ---------------------------------------------------------------------------
# The worker
# ---------------------------------------------------------------------------


def due(now=None):
    """Anecdotes waiting for their tone, without today's maximum spent."""
    today = timezone.localdate(now)
    spent = Q(question_attempts_on=today, question_attempts__gte=anecdote_question.DAILY_MAX)
    return (
        Anecdote.objects.filter(mood_text_hash=PENDING)
        .exclude(mood_source=Source.AUTHOR)
        .exclude(spent)
        .order_by("updated_at", "pk")
    )


def _save(anecdote, mood):
    Anecdote.objects.filter(pk=anecdote.pk, mood_text_hash=PENDING).exclude(
        mood_source=Source.AUTHOR
    ).update(mood=mood, mood_text_hash=anecdote_question.text_hash(anecdote.text))


def generate(anecdote, engine, row=None, now=None):
    """Ask for the tone of one anecdote: one try and, if the answer is not a tone, one
    more with the correction. → "ready", "failed", or why nothing was done."""
    from catalog.services import text_ai

    base = anecdotes.mask_everyone(anecdote.text, list(anecdote.protagonists.all()))
    message = base
    today = timezone.localdate(now)
    for attempt in range(2):
        if anecdote_question.attempts_today(anecdote, today) >= anecdote_question.DAILY_MAX:
            if attempt:
                break
            return "daily"
        try:
            answer = text_ai.ask(engine, system(), message, OPERATION, now, row)
        except text_ai.Stop as stop:
            if stop.reason == "refused":
                anecdote_question._count_attempt(anecdote, today)
                break
            return stop.reason
        anecdote_question._count_attempt(anecdote, today)
        logger.info(
            "event=anecdote_mood anecdote=%s engine=%s seconds=%.1f tokens_in=%s tokens_out=%s",
            anecdote.pk,
            engine.name,
            answer.seconds,
            answer.tokens_in,
            answer.tokens_out,
        )
        mood = parse(answer.text)
        if mood:
            _save(anecdote, mood)
            return "ready"
        logger.info("event=anecdote_mood_invalid anecdote=%s", anecdote.pk)
        message = f"{base}\n\n{CORRECTION}"
    _save(anecdote, "")  # no tone: the fallback music; not asked again for this text
    return "failed"


def run_pending(engine, row=None, now=None, limit=PER_TICK):
    """The pending tones, a few at a time (called from anecdote_question.run_pending)."""
    if not moods():
        return 0
    done = 0
    for anecdote in due(now)[:limit]:
        result = generate(anecdote, engine, row, now)
        if result in ("budget", "limit", "paused", "transient"):
            break  # the next turn tries again
        done += result in ("ready", "failed")
    return done


def missing():
    """Anecdotes without a tone the AI could guess (anecdote_questions --moods)."""
    return (
        Anecdote.objects.exclude(mood_source=Source.AUTHOR)
        .filter(mood="")
        .exclude(mood_text_hash=PENDING)
    )


def queue_missing(limit=None, rows=None):
    ids = (rows if rows is not None else missing()).order_by("pk").values_list("pk", flat=True)
    ids = list(ids[:limit] if limit else ids)
    return Anecdote.objects.filter(pk__in=ids).update(mood_text_hash=PENDING)
