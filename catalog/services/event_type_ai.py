"""Suggestions of the text AI for an event type (docs/spec/events.md, «Sugerencias de la
IA»): from its name, the English name, the music tags (only among those that exist) and
the protagonists.

`web` leaves a TextAiRequest and the worker, which holds the key, answers it with the same
engine as the anecdotes (counted in TEXT_AI_DAILY_MAX, paused with it). Only the type's
name (with anyone's name hidden) and the tags' names are sent. Nothing is saved from here
but the English name of a new type left without one.
"""

import json
import logging
import re
from datetime import timedelta

from django.core.exceptions import PermissionDenied
from django.utils import timezone

from accounts.services import audit
from catalog.models import EventType, PhotoEvent, TextAiRequest
from catalog.services import anecdotes, text_ai
from catalog.services.names import name_key

logger = logging.getLogger("catalog")

OPERATION = "event_type_suggest"
Kind = TextAiRequest.Kind
Status = TextAiRequest.Status

PER_HOUR = 10  # requests of «Sugerir con IA» per user and hour
PER_TICK = 5  # requests the worker answers per round
WAIT = timedelta(seconds=60)  # the form stops waiting after this
KEEP = timedelta(hours=24)  # requests are deleted after a day
MAX_TAGS = 3

# Why a request failed, as the form says it.
UNAVAILABLE, LIMIT, FAILED = "unavailable", "limit", "failed"

SYSTEM = """Ayudas a configurar los tipos de evento de un álbum de fotos familiar en España. \
Te doy el nombre de un tipo de evento en español y la lista de etiquetas de música \
disponibles. Responde SOLO con un JSON:
{"name_en": "…", "music_tags": ["…"], "subjects": 0|1|2}

- name_en: el nombre en inglés, natural y breve, con mayúscula inicial solo en la primera \
palabra salvo nombres propios («Boda» → «Wedding», «Aniversario de boda» → «Wedding \
anniversary», «Primera comunión» → «First Communion», «Feria» → «Fair»).
- music_tags: de 1 a 3 etiquetas de la lista, copiadas tal cual, de la que mejor encaja a \
la que menos. Solo de la lista.
- subjects: cuántas personas son el centro del evento. 1 si es de una persona \
(cumpleaños, bautizo, comunión, graduación, jubilación, despedida de soltero o soltera); \
2 si es de una pareja (boda, aniversario de boda, pedida de mano, viaje de novios, luna de \
miel); 0 si es de un grupo o de nadie en concreto (Navidad, vacaciones, feria, excursión, \
comida familiar)."""

CORRECTION = "Responde solo con el JSON, con el formato indicado."

SPANISH_LETTERS = set("ñáéíóúüÑÁÉÍÓÚÜ")
QUOTES = "\"'«»“”‘’`"


class Invalid(ValueError):
    """The answer cannot be used (not JSON, or a wrong name_en or subjects)."""


class TooMany(Exception):
    """More than PER_HOUR requests of one user in the last hour."""


# ---------------------------------------------------------------------------
# What is sent and what comes back
# ---------------------------------------------------------------------------


def available_tags():
    """The music tags the form offers as «Disponibles», in its order."""
    from videos.models import MusicTag

    return list(MusicTag.objects.filter(active=True).values_list("name", flat=True))


def user_message(name, tags):
    masked = anecdotes.mask_everyone(" ".join(str(name).split()), [])
    return f"Tipo de evento: {masked}\nEtiquetas disponibles: {', '.join(tags)}"


def _json(text):
    text = str(text or "").strip()
    fenced = re.match(r"^```[a-zA-Z]*\s*(.*?)\s*```$", text, re.S)
    if fenced:
        text = fenced.group(1)
    try:
        data = json.loads(text)
    except ValueError:
        raise Invalid("json") from None
    if not isinstance(data, dict):
        raise Invalid("json")
    return data


def _name_en(value, name):
    if not isinstance(value, str):
        raise Invalid("name_en")
    value = value.strip()
    if not value or len(value) > 100 or "\n" in value or "\r" in value:
        raise Invalid("name_en")
    if value[0] in QUOTES or value[-1] in QUOTES:
        raise Invalid("name_en")
    same = value == " ".join(str(name).split())
    if same and SPANISH_LETTERS & set(value):
        raise Invalid("name_en")  # not translated
    return value


def _music_tags(value, tags):
    """The proposed tags with their exact names: unknown ones dropped, no repeats, ≤ 3."""
    if not isinstance(value, list):
        return []
    known = {name_key(tag): tag for tag in tags}
    chosen = []
    for item in value:
        tag = known.get(name_key(item)) if isinstance(item, str) else None
        if tag is not None and tag not in chosen:
            chosen.append(tag)
    return chosen[:MAX_TAGS]


def _subjects(value):
    if isinstance(value, bool) or not isinstance(value, int) or value not in (0, 1, 2):
        raise Invalid("subjects")
    return value


def parse(text, name, tags):
    """{"name_en", "music_tags", "subjects"} from an answer, or raises Invalid."""
    data = _json(text)
    return {
        "name_en": _name_en(data.get("name_en"), name),
        "music_tags": _music_tags(data.get("music_tags"), tags),
        "subjects": _subjects(data.get("subjects")),
    }


def suggest(engine, name, tags=None, row=None, now=None):
    """Ask for the suggestions of one name: one try and, if the answer cannot be used, one
    more with the correction. → the suggestions; raises Invalid or text_ai.Stop."""
    tags = available_tags() if tags is None else tags
    base = user_message(name, tags)
    message = base
    for attempt in range(2):
        answer = text_ai.ask(engine, SYSTEM, message, OPERATION, now, row)
        logger.info(
            "event=event_type_suggest engine=%s seconds=%.1f tokens_in=%s tokens_out=%s",
            engine.name,
            answer.seconds,
            answer.tokens_in,
            answer.tokens_out,
        )
        try:
            return parse(answer.text, name, tags)
        except Invalid as exc:
            logger.info("event=event_type_suggest_invalid field=%s attempt=%s", exc, attempt)
            if attempt:
                raise
            message = f"{base}\n\n{CORRECTION}"
    raise Invalid("json")  # not reached


# ---------------------------------------------------------------------------
# From the form
# ---------------------------------------------------------------------------


def request(user, name):
    """«Sugerir con IA»: a request for the worker. Raises PermissionDenied or TooMany."""
    if not (user and user.is_authenticated and user.is_catalog_admin):
        raise PermissionDenied
    now = timezone.now()
    recent = TextAiRequest.objects.filter(
        kind=Kind.EVENT_TYPE, requested_by=user, created_at__gte=now - timedelta(hours=1)
    )
    if recent.count() >= PER_HOUR:
        raise TooMany
    return TextAiRequest.objects.create(
        kind=Kind.EVENT_TYPE,
        payload={"name": " ".join(str(name).split())[:100], "tags": available_tags()},
        requested_by=user,
        created_at=now,
    )


def state(entry, now=None):
    """What the form shows for a request: "waiting", "done" or the failure's reason."""
    if entry.status == Status.DONE:
        return "done"
    if entry.status == Status.FAILED:
        return entry.error or FAILED
    if (now or timezone.now()) - entry.created_at > WAIT:
        return FAILED  # the time is up
    return "waiting"


def events_count(event_type):
    """How many events (type + description) the type has."""
    if event_type is None:
        return 0
    return (
        PhotoEvent.objects.filter(event_type=event_type)
        .values("description_key")
        .distinct()
        .count()
    )


def _tag_keys(text):
    return [name_key(part) for part in str(text or "").split(",") if part.strip()]


def rows(result, current, event_type=None):
    """The three rows of «Sugerencias de la IA»: the field, its label, the value shown and
    the one put in the field, what the field holds now when different (`now`), whether it
    is the same, and the events of the type when the protagonists would change.

    `current`: what the form's fields hold now, not saved: name_en, music_tags, subjects.
    """
    from django.utils.translation import gettext as _

    subjects = {str(value): str(label) for value, label in EventType.Subjects.choices}
    tags = ", ".join(result.get("music_tags") or [])
    now_tags = ", ".join(
        part.strip() for part in str(current.get("music_tags", "")).split(",") if part.strip()
    )
    now_name = str(current.get("name_en", "")).strip()
    now_subjects = str(current.get("subjects", "")).strip()
    proposed_subjects = str(result.get("subjects", ""))
    out = [
        {
            "field": "name_en",
            "label": _("Nombre en inglés"),
            "shown": result.get("name_en", ""),
            "value": result.get("name_en", ""),
            "same": result.get("name_en", "") == now_name,
            "now": now_name,
        },
        {
            "field": "music_tags",
            "label": _("Etiquetas de música"),
            "shown": tags,
            "value": tags,
            "same": _tag_keys(tags) == _tag_keys(now_tags),
            "now": now_tags,
        },
        {
            "field": "subjects",
            "label": _("Protagonistas"),
            "shown": subjects.get(proposed_subjects, ""),
            "value": proposed_subjects,
            "same": proposed_subjects == now_subjects,
            "now": subjects.get(now_subjects, ""),
        },
    ]
    for row in out:
        row["events"] = 0
        if row["same"]:
            row["now"] = ""
    if not out[2]["same"] and event_type is not None:
        out[2]["events"] = events_count(event_type)
    return out


# ---------------------------------------------------------------------------
# New types without an English name
# ---------------------------------------------------------------------------


def queue_name_en(event_type):
    """A type now definitive (accepted, or created by hand) without its English name: the
    worker fills it in the background. False if nothing is asked."""
    if event_type is None or event_type.is_provisional or (event_type.name_en or "").strip():
        return False
    pending = TextAiRequest.objects.filter(
        kind=Kind.EVENT_TYPE_NAME_EN, status=Status.PENDING, payload__event_type=event_type.pk
    )
    if pending.exists():
        return False
    TextAiRequest.objects.create(
        kind=Kind.EVENT_TYPE_NAME_EN, payload={"event_type": event_type.pk}
    )
    return True


def apply_name_en(event_type, name_en, user=None):
    """Put the English name only if it is still empty. True if put."""
    updated = EventType.objects.filter(pk=event_type.pk, name_en="").update(name_en=name_en)
    if updated:
        event_type.name_en = name_en
        audit.log(user, "event_type.name_en_ai", event_type, name=event_type.name, name_en=name_en)
    return bool(updated)


# ---------------------------------------------------------------------------
# The worker
# ---------------------------------------------------------------------------


def _finish(entry, status, now, result=None, error=""):
    entry.status, entry.finished_at = status, now
    entry.result, entry.error = result or {}, error
    entry.save(update_fields=["status", "finished_at", "result", "error"])


def _answer(entry, engine, row, now):
    """Answer one request. → None, or the Stop reason that ends the round."""
    if entry.kind == Kind.EVENT_TYPE_NAME_EN:
        event_type = EventType.objects.filter(pk=entry.payload.get("event_type")).first()
        if event_type is None or (event_type.name_en or "").strip():
            _finish(entry, Status.DONE, now)
            return None
        name, tags = event_type.name, available_tags()
    else:
        name, tags = entry.payload.get("name", ""), entry.payload.get("tags") or []
    try:
        result = suggest(engine, name, tags, row, now)
    except Invalid:
        _finish(entry, Status.FAILED, now, error=FAILED)
        return None
    except text_ai.Stop as stop:
        if entry.kind == Kind.EVENT_TYPE_NAME_EN and stop.reason in ("paused", "limit", "budget"):
            return stop.reason  # nothing spent: tried again on a later round
        reason = {"paused": UNAVAILABLE, "limit": LIMIT, "budget": LIMIT}.get(stop.reason, FAILED)
        _finish(entry, Status.FAILED, now, error=reason)
        return stop.reason if stop.reason in ("paused", "limit", "budget") else None
    if entry.kind == Kind.EVENT_TYPE_NAME_EN:
        apply_name_en(event_type, result["name_en"])
    _finish(entry, Status.DONE, now, result=result)
    return None


def run_pending(now=None, limit=PER_TICK):
    """Worker job (every TEXT_AI_POLL_SECONDS): the pending requests, a few per round, with
    a light query; nothing while the text engine is off or paused."""
    from scanner.services import text_ai as engines

    pending = TextAiRequest.objects.filter(status=Status.PENDING)
    if not pending.exists():
        return 0
    now = now or timezone.now()
    # The form no longer waits for these.
    for entry in pending.filter(kind=Kind.EVENT_TYPE, created_at__lt=now - WAIT):
        _finish(entry, Status.FAILED, now, error=FAILED)
    engine = engines.get_engine()
    row = text_ai.status_row()
    if engine is None or text_ai.paused(row, now)[0]:
        return 0
    done = 0
    for entry in list(pending.order_by("created_at", "pk")[:limit]):
        stop = _answer(entry, engine, row, now)
        if stop in ("paused", "limit", "budget"):
            break
        done += stop is None
    return done


def cleanup(now=None):
    """Nightly: requests older than a day are deleted."""
    now = now or timezone.now()
    deleted, _rows = TextAiRequest.objects.filter(created_at__lt=now - KEEP).delete()
    return deleted
