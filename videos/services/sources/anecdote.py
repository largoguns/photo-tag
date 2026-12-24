"""The photos of an anecdote's riddle video (docs/spec/anecdote-videos.md, 3.1 and 4).

In this order and without near duplicates: the related photo; the photos of its event
with a protagonist; the photos with a protagonist from the anecdote's era (most
protagonists together first); without an era, from any year.
"""

import hashlib
import json
import math

from django.db.models import Count, Q
from django.utils.translation import gettext as _

from catalog.models import Anecdote, Face, Photo, PhotoEvent
from videos.services import engine
from videos.services import photos as scoring

SECONDS_PER_PHOTO = 6.0
MAX_PHOTOS = 24
NARRATION_TAIL = 1.0  # the narration part lasts the voice and 1 s more (3.2)
ERA_YEARS = 2  # «year»: ± 2 years


def needed_photos(seconds):
    """ceil(duration / 6) photos, between 1 and 24 (3.1)."""
    return max(1, min(MAX_PHOTOS, math.ceil((seconds or 0) / SECONDS_PER_PHOTO)))


def _era_range(anecdote):
    if not anecdote.era_year:
        return None
    if anecdote.era_precision == Anecdote.EraPrecision.DECADE:
        start = anecdote.era_year // 10 * 10
        return start, start + 9
    return anecdote.era_year - ERA_YEARS, anecdote.era_year + ERA_YEARS


def _with_protagonists(ids):
    return (
        Photo.objects.visible()
        .filter(faces__person_id__in=ids, faces__status=Face.Status.ACTIVE)
        .annotate(
            together=Count(
                "faces__person",
                filter=Q(faces__person_id__in=ids, faces__status=Face.Status.ACTIVE),
                distinct=True,
            ),
            identified_faces=Count(
                "faces",
                filter=Q(faces__person__isnull=False, faces__status=Face.Status.ACTIVE),
                distinct=True,
            ),
        )
        .select_related("scan")
    )


def _by_together(rows):
    rows = list(rows)
    scores = scoring.score(rows)
    return sorted(rows, key=lambda p: (-p.together, -scores.get(p.pk, 0), p.pk)), scores


def candidate_photos(anecdote):
    """Every usable photo, in the video's order, without duplicates."""
    ids = list(anecdote.protagonists.values_list("pk", flat=True))
    ordered, scores = [], {}
    related = None
    if anecdote.photo_id:
        related = Photo.objects.visible().filter(pk=anecdote.photo_id).first()
    if related is not None:
        ordered.append(related)
        events = PhotoEvent.objects.filter(photo=related).values_list(
            "event_type_id", "description_key"
        )
        same_event = Q(pk__in=[])
        for event_type_id, key in events:
            same_event |= Q(
                pk__in=PhotoEvent.objects.filter(
                    event_type_id=event_type_id, description_key=key
                ).values("photo_id")
            )
        rows = _with_protagonists(ids).filter(same_event).exclude(pk=related.pk)
        rows, found = _by_together(rows)
        ordered += rows
        scores |= found
    if ids:
        rows = _with_protagonists(ids).exclude(pk__in=[p.pk for p in ordered])
        era = _era_range(anecdote)
        if era is not None:
            rows = rows.filter(date_value__year__gte=era[0], date_value__year__lte=era[1])
        rows, found = _by_together(rows)
        ordered += rows
        scores |= found
    kept, _dropped = scoring.without_duplicates(ordered, scores)
    return kept


def selection(anecdote, seconds=None):
    """The photo items of the narration: the first ones of the list, as many as the voice
    needs (fewer stay longer, 3.1)."""
    seconds = seconds if seconds is not None else (anecdote.narration_seconds or 0)
    chosen = candidate_photos(anecdote)[: needed_photos(seconds + NARRATION_TAIL)]
    return [scoring.photo_item(photo) for photo in chosen]


def fingerprint(anecdote, items=None, style="riddle", versions=True):
    """What the video was made from (4.2): narration and text, question (title in a
    story), protagonists, related photo and era, the photos with the version they show, the
    tone and the style. A riddle's
    has no style or title: the videos made before the styles stay up to date."""
    items = selection(anecdote) if items is None else items
    data = {
        "narration": anecdote.narration_key,
        "text": anecdote.text,
        "question": anecdote.question,
        "protagonists": sorted(anecdote.protagonists.values_list("pk", flat=True)),
        "photo": anecdote.photo_id,
        "era": [anecdote.era_year, anecdote.era_precision],
        "photos": [item.pk for item in items],
    }
    shown = {
        photo.pk: stamp
        for photo in Photo.objects.filter(pk__in=data["photos"])
        if (stamp := engine.stamp_of(photo, versions))
    }
    if shown:
        data["stamps"] = sorted(shown.items())
    if anecdote.mood:  # only when there is one: the videos made before tones stay up to date
        data["mood"] = anecdote.mood
    if style != "riddle":
        from catalog.services import anecdote_title

        data |= {"style": style, "title": anecdote_title.shown(anecdote)}
        data.pop("question")
    raw = json.dumps(data, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def question_for(anecdote):
    """What heads the video. In story mode, its title (the beginning of the text while
    there is none: it never waits). In game mode, the question (2): the anecdote's, or the
    game's instruction when there is none; None while the AI is still proposing it (the
    video waits)."""
    from catalog.services import anecdote_title, anecdotes

    if not anecdotes.game_enabled():
        return anecdote_title.shown(anecdote)
    State = Anecdote.QuestionStatus
    if anecdote.question_status == State.PENDING:
        return None
    if anecdote.question and anecdote.question_status == State.READY:
        return anecdote.question
    if anecdote.protagonists.count() > 1:
        return _("¿Quiénes son?")
    return _("¿De quién es esta anécdota?")


# Why an anecdote cannot have its video yet (the chip of «En preparación», 5).
NOT_NARRATED, NO_WORDS, NO_QUESTION, NO_PHOTO = "narrate", "words", "question", "photo"


def missing(anecdote):
    """The first thing missing for its video, or "" when it can be made."""
    Status = Anecdote.NarrationStatus
    if not anecdote.narration_key:
        return NOT_NARRATED
    if anecdote.narration_status != Status.READY or anecdote.narration_words is None:
        return NO_WORDS
    if question_for(anecdote) is None:
        return NO_QUESTION
    if not candidate_photos(anecdote):
        return NO_PHOTO
    return ""


def missing_message(code):
    return {
        NOT_NARRATED: _("Sin narrar: hace falta contarla en voz alta."),
        NO_WORDS: _("La narración todavía se está preparando."),
        NO_QUESTION: _("Falta la pregunta: la IA la está proponiendo."),
        NO_PHOTO: _(
            "Para el vídeo hace falta al menos una foto con algún protagonista o una foto "
            "relacionada."
        ),
    }.get(code, "")


def items_json(items):
    return engine.items_to_json(items)
