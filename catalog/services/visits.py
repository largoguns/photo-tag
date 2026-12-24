"""«Visitas»: guided interviews with the phone (docs/spec/visits.md).

Here: who can do what, choosing the photos and their questions, and receiving the recording.
What the worker does with it is in visit_processing.py and visit_extraction.py; the review,
in visit_review.py. Nothing here asks an AI: the questions are templates, one per thing the
photo lacks.
"""

import logging
import math
from datetime import datetime, timedelta

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, F, Q
from django.utils import formats, timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext

from accounts.services import audit
from catalog.models import (
    Face,
    FileCleanup,
    Person,
    Photo,
    PhotoStory,
    Proposal,
    Relationship,
    Visit,
    VisitMark,
    VisitPhoto,
)
from catalog.services import display, kinship, life_dates, vetoes, visit_storage

logger = logging.getLogger("catalog")

Status = Visit.Status

# «Priorizar»: the chips, in order.
FACES, DATE, YOUNG, STORIES = "faces", "date", "young", "stories"
PRIORITIES = {
    FACES: gettext_lazy("Caras sin nombre"),
    DATE: gettext_lazy("Sin fecha"),
    YOUNG: gettext_lazy("De joven"),
    STORIES: gettext_lazy("Sin anécdotas"),
}
DEFAULT_PRIORITIES = [FACES, DATE]
YOUNG_UNTIL = 30

MAX_PHOTOS = 40
MAX_QUESTIONS = 6
QUESTION_MAX = 200
MAX_CHUNK_BYTES = 8 * 1024 * 1024
MAX_MARKS = 2000

# What waits for the phone, what waits for the worker, and what is over.
OPEN = (Status.READY, Status.RECORDING)
RECORDED = (
    Status.UPLOADED,
    Status.PROCESSING,
    Status.REVIEW,
    Status.DONE,
    Status.FAILED,
)


# ---------------------------------------------------------------------------
# Who can do what
# ---------------------------------------------------------------------------


def can_manage(user, visit):
    """Its creator and the administrators prepare it, review it, send it and delete it."""
    return bool(user and user.is_authenticated) and (
        user.is_catalog_admin or visit.created_by_id == user.pk
    )


def visible_for(user):
    """Visits `user` can open: not those to a person they vetoed, nor other people's drafts."""
    visits = vetoes.hide(Visit.objects.all(), user, "interviewee")
    return visits.exclude(Q(status=Status.DRAFT) & ~Q(created_by=user))


def check_manage(user, visit):
    if not can_manage(user, visit):
        raise PermissionDenied


def rows_for(user, visit):
    """The visit's photos `user` can see, in order: never one with a person they vetoed."""
    rows = visit.photos.select_related("photo", "story").prefetch_related(
        "photo__faces__person", "photo__variants"
    )
    hidden = vetoes.vetoed_ids(user)
    if hidden:
        rows = rows.exclude(photo__faces__in=faces_of(hidden))
    return list(rows.filter(photo__in=Photo.objects.visible()))


def faces_of(person_ids):
    return Face.objects.filter(person_id__in=person_ids, status=Face.Status.ACTIVE)


# ---------------------------------------------------------------------------
# Labels
# ---------------------------------------------------------------------------


def day_label(when, today=None):
    """«23 de diciembre», with its year if it is not this one."""
    day = timezone.localtime(when).date() if isinstance(when, datetime) else when
    today = today or timezone.localdate()
    return formats.date_format(day, "MONTH_DAY_FORMAT" if day.year == today.year else "DATE_FORMAT")


def name_of(visit):
    return visit.interviewee.shown_name if visit.interviewee else _("Alguien")


def minutes_label(seconds):
    minutes = max(1, round((seconds or 0) / 60))
    return ngettext("%(count)d minuto", "%(count)d minutos", minutes) % {"count": minutes}


def estimate_label(count):
    """«8 fotos · unos 24 minutos»."""
    photos = ngettext("%(count)d foto", "%(count)d fotos", count) % {"count": count}
    minutes = count * settings.VISIT_MINUTES_PER_PHOTO
    return f"{photos} · " + ngettext("un minuto", "unos %(count)d minutos", minutes) % {
        "count": minutes
    }


# ---------------------------------------------------------------------------
# Who to visit
# ---------------------------------------------------------------------------


def people(user):
    """Living people with a place in the tree, the most visited first and then the eldest."""
    pairs = Relationship.objects.values_list("person_from_id", "person_to_id")
    ids = {pk for pair in pairs for pk in pair}
    persons = (
        vetoes.hide(Person.objects.active(), user)
        .filter(pk__in=ids, is_pet=False, is_provisional=False, death_date__isnull=True)
        .annotate(visit_count=Count("visits", filter=~Q(visits__status=Status.DRAFT)))
        .order_by("-visit_count", F("birth_date").asc(nulls_last=True), "display_name", "pk")
    )
    return list(persons)


def is_eligible(user, person):
    return any(person.pk == other.pk for other in people(user))


# ---------------------------------------------------------------------------
# What a photo lacks
# ---------------------------------------------------------------------------


def visible_faces(photo):
    """The photo's faces from left to right (uses the prefetch when there is one)."""
    faces = [f for f in photo.faces.all() if f.status == Face.Status.ACTIVE and not f.ignored]
    return sorted(faces, key=lambda f: (f.x + f.w / 2, f.pk))


def gaps_of(photo):
    """{gap: detail} of what nobody has said about `photo` yet: "faces" (how many without
    a name), "date", "event" ("" or the catch-all type it has), "place" and "stories"."""
    gaps = {}
    unknown = sum(1 for face in visible_faces(photo) if face.person_id is None)
    if unknown:
        gaps["faces"] = unknown
    if photo.date_value is None:
        gaps["date"] = True
    events = list(photo.events.all())
    if not events:
        gaps["event"] = ""
    elif all(event.event_type.is_catch_all for event in events):
        gaps["event"] = events[0].event_type.localized_name
    if photo.location_id is None:
        gaps["place"] = True
    told = any(story.status == PhotoStory.Status.READY for story in photo.stories.all())
    if not told and not photo.anecdotes.all():
        gaps["stories"] = True
    return gaps


def gap_labels(gaps):
    """The amber chips of a photo."""
    labels = []
    if gaps.get("faces"):
        labels.append(
            ngettext("%(count)d cara sin nombre", "%(count)d caras sin nombre", gaps["faces"])
            % {"count": gaps["faces"]}
        )
    if "date" in gaps:
        labels.append(_("Sin fecha"))
    if "place" in gaps:
        labels.append(_("Sin lugar"))
    if "event" in gaps:
        labels.append(
            _("Evento «%(name)s»") % {"name": gaps["event"]} if gaps["event"] else _("Sin evento")
        )
    if "stories" in gaps:
        labels.append(_("Sin anécdotas"))
    return labels


# ---------------------------------------------------------------------------
# Suggesting photos
# ---------------------------------------------------------------------------


def _with_everything(photos):
    return photos.select_related("location").prefetch_related(
        "faces__person", "faces__apparent_age", "events__event_type", "stories", "anecdotes"
    )


def _close_family(person):
    graph = kinship.Graph.load()
    return (
        set(graph.parents[person.pk])
        | set(graph.siblings_of(person.pk))
        | set(graph.partners[person.pk])
    )


def _alive(person, photo):
    """Whether `person` can remember the photo: they were born (unknown dates count)."""
    when = life_dates.photo_period(photo)
    birth = life_dates.birth_period(person)
    return not (when and birth and when[1] < birth[0])


def _was_young(person, photo):
    ages = life_dates.age_range(person, life_dates.photo_period(photo))
    return ages is not None and sum(ages) / 2 < YOUNG_UNTIL


def _already_asked(person):
    """{photo pk: gaps it had} of the photos they really talked about in earlier visits."""
    rows = VisitPhoto.objects.filter(
        visit__interviewee=person, visit__status__in=RECORDED
    ).order_by("visit__created_at")
    return {row.photo_id: row.gaps or {} for row in rows if row.segments}


def score(gaps, priorities, appears, young):
    """How much is won by asking about a photo: what it lacks (what was asked for, more)
    and how much the person can answer."""
    points = len(gaps)
    points += 3 * sum(1 for name in (FACES, DATE, STORIES) if name in priorities and name in gaps)
    if young:
        points += 3 if YOUNG in priorities else 1
    if appears:
        points += 2
    return points


def suggest_photos(person, priorities=(), n=None, user=None, exclude=()):
    """The `n` photos of which `person` can tell the most: those where they appear, and
    those of their parents, siblings and partner if they were already born. Not the ones
    they were already asked about, unless they still lack the same. Never one with a person
    `user` vetoed."""
    n = settings.VISIT_DEFAULT_PHOTOS if n is None else n
    family = _close_family(person)
    faces = Face.objects.filter(
        status=Face.Status.ACTIVE, person_id__in={person.pk} | family
    ).values_list("photo_id", "person_id")
    appears, candidates = set(), set()
    for photo_id, person_id in faces:
        candidates.add(photo_id)
        if person_id == person.pk:
            appears.add(photo_id)
    photos = Photo.objects.visible().filter(pk__in=candidates, duplicate_of__isnull=True)
    hidden = vetoes.vetoed_ids(user)
    if hidden:
        photos = photos.exclude(faces__in=faces_of(hidden))
    asked = _already_asked(person)
    ranked = []
    for photo in _with_everything(photos.exclude(pk__in=set(exclude))):
        mine = photo.pk in appears
        if not mine and not _alive(person, photo):
            continue
        gaps = gaps_of(photo)
        if photo.pk in asked and (not gaps or set(gaps) != set(asked[photo.pk])):
            continue
        photo.visit_gaps = gaps
        points = score(gaps, priorities, mine, _was_young(person, photo))
        ranked.append((-points, photo.pk in asked, photo.pk, photo))
    ranked.sort(key=lambda row: row[:3])
    return [row[3] for row in ranked[:n]]


# ---------------------------------------------------------------------------
# Questions
# ---------------------------------------------------------------------------

CHILD_UNTIL = 13


def zone(face, photo):
    """«left», «center» or «right»: where the middle of the face is."""
    middle = (face.x + face.w / 2) / max(1, photo.width)
    return "left" if middle < 0.4 else "right" if middle > 0.6 else "center"


def _who(face):
    """«la mujer», «el niño»…: from the sex of whom somebody proposed for the face and its
    apparent age. Nothing known: «la persona»."""
    age = getattr(face, "apparent_age", None)
    child = age is not None and (age.low + age.high) / 2 < CHILD_UNTIL
    proposal = (
        Proposal.objects.filter(
            face=face, kind=Proposal.Kind.FACE_IDENTITY, status=Proposal.Status.OPEN
        )
        .select_related("person")
        .first()
    )
    sex = proposal.person.known_sex if proposal and proposal.person else ""
    if sex == "female":
        return _("la niña") if child else _("la mujer")
    if sex == "male":
        return _("el niño") if child else _("el hombre")
    return _("la persona")


def _face_question(face, photo, faces):
    who = _who(face)
    if len(faces) == 1:
        return _("¿Quién es %(who)s de la foto?") % {"who": who}
    place = zone(face, photo)
    if place == "left":
        return _("¿Quién es %(who)s de la izquierda?") % {"who": who}
    if place == "right":
        return _("¿Quién es %(who)s de la derecha?") % {"who": who}
    return _("¿Quién es %(who)s del centro?") % {"who": who}


def _dressed_up(person):
    if person.known_sex == "female":
        return _("¿Por qué ibas tan arreglada?")
    if person.known_sex == "male":
        return _("¿Por qué ibas tan arreglado?")
    return _("¿Por qué ibais tan bien vestidos?")


def questions_for(photo, person, gaps=None):
    """2 or 3 questions for `person` about what `photo` lacks: templates, not AI."""
    gaps = gaps_of(photo) if gaps is None else gaps
    faces = visible_faces(photo)
    there = person is not None and any(face.person_id == person.pk for face in faces)
    found = []
    for face in faces:
        if face.person_id is None:
            question = _face_question(face, photo, faces)
            if question not in found:
                found.append(question)
    found = found[: 2 if len(gaps) < 3 else 1]
    if "date" in gaps:
        found.append(
            _("¿Cuántos años tenías aquí?") if there else _("¿Cuántos años tenías tú entonces?")
        )
    if "place" in gaps:
        found.append(_("¿Dónde estabais?") if there else _("¿Dónde estaban?"))
    if "event" in gaps:
        found.append(_("¿Qué celebrabais?") if there else _("¿Qué celebraban?"))
    elif there and any(event.event_type.subjects for event in photo.events.all()):
        found.append(_dressed_up(person))
    memory = _("¿Qué recuerdas de ese día?")
    if len(found) >= 3 and "stories" in gaps:
        found = found[:2]
    return [*found[:3], memory][:3] if len(found) < 3 else found[:3]


# ---------------------------------------------------------------------------
# Preparing
# ---------------------------------------------------------------------------


def clean_priorities(values):
    return [name for name in PRIORITIES if name in values]


def draft_of(user):
    return Visit.objects.filter(created_by=user, status=Status.DRAFT).first()


def _add_row(visit, photo, order):
    gaps = getattr(photo, "visit_gaps", None)
    gaps = gaps_of(photo) if gaps is None else gaps
    return VisitPhoto.objects.create(
        visit=visit,
        photo=photo,
        order=order,
        gaps=gaps,
        questions=questions_for(photo, visit.interviewee, gaps),
    )


@transaction.atomic
def prepare(user, person, priorities=None):
    """The draft of a visit to `person`, with its photos proposed. One per user: starting
    another one replaces the last that was never taken to the phone."""
    if person is None or not is_eligible(user, person):
        raise ValidationError(_("Elige a quién vas a visitar."))
    priorities = DEFAULT_PRIORITIES if priorities is None else clean_priorities(priorities)
    Visit.objects.filter(created_by=user, status=Status.DRAFT).delete()
    visit = Visit.objects.create(interviewee=person, created_by=user, priorities=priorities)
    for order, photo in enumerate(suggest_photos(person, priorities, user=user)):
        _add_row(visit, photo, order)
    return visit


def _check_editable(user, visit):
    check_manage(user, visit)
    if visit.status not in (Status.DRAFT, Status.READY):
        raise ValidationError(_("Esta visita ya se ha grabado."))


@transaction.atomic
def add_photo(user, visit, photo):
    _check_editable(user, visit)
    if vetoes.vetoed_ids(user) & {f.person_id for f in visible_faces(photo)}:
        raise ValidationError(_("Esa foto no se puede añadir."))
    if visit.photos.filter(photo=photo).exists():
        raise ValidationError(_("Esa foto ya está en la visita."))
    count = visit.photos.count()
    if count >= MAX_PHOTOS:
        raise ValidationError(_("Son muchas fotos para una visita."))
    last = visit.photos.order_by("-order").values_list("order", flat=True).first()
    return _add_row(visit, photo, 0 if last is None else last + 1)


def remove_photo(user, visit, row):
    _check_editable(user, visit)
    row.delete()


@transaction.atomic
def move_photo(user, visit, row, step):
    """One place earlier (-1) or later (+1)."""
    _check_editable(user, visit)
    rows = list(visit.photos.all())
    index = next(i for i, other in enumerate(rows) if other.pk == row.pk)
    other = max(0, min(len(rows) - 1, index + step))
    rows.insert(other, rows.pop(index))
    for order, item in enumerate(rows):
        if item.order != order:
            VisitPhoto.objects.filter(pk=item.pk).update(order=order)


def set_questions(user, visit, row, text):
    """«Editar preguntas»: one per line. Empty: the proposed ones again."""
    _check_editable(user, visit)
    lines = [" ".join(line.split())[:QUESTION_MAX] for line in str(text or "").splitlines()]
    row.questions = [line for line in lines if line][:MAX_QUESTIONS] or questions_for(
        row.photo, visit.interviewee
    )
    row.save(update_fields=["questions"])


def make_ready(user, visit):
    """«Llevar al móvil»."""
    _check_editable(user, visit)
    if not visit.photos.exists():
        raise ValidationError(_("Añade al menos una foto."))
    if visit.status == Status.DRAFT:
        visit.status = Status.READY
        visit.save(update_fields=["status"])
        audit.log(user, "visit.create", visit, person_id=visit.interviewee_id)
    return visit


# ---------------------------------------------------------------------------
# Receiving the recording
# ---------------------------------------------------------------------------


class MissingChunks(ValidationError):
    """«finish» before every piece arrived: `indexes` are the ones to send again."""

    def __init__(self, indexes):
        self.indexes = indexes
        super().__init__(
            ngettext(
                "Falta %(count)d trozo de la grabación.",
                "Faltan %(count)d trozos de la grabación.",
                len(indexes),
            )
            % {"count": len(indexes)}
        )


class OtherPhone(ValidationError):
    """Somebody else is recording the same visit: their pieces are never mixed."""


def _own_session(visit, session):
    """Whether `session` (one recording of one phone) is the one this visit belongs to."""
    return (visit.upload_info or {}).get("session") in (None, "", session)


@transaction.atomic
def _claim(visit, session):
    visit = Visit.objects.select_for_update().get(pk=visit.pk)
    if visit.status == Status.DRAFT:
        raise ValidationError(_("Esta visita todavía no está preparada."))
    if not _own_session(visit, session):
        raise OtherPhone(_("Esta visita ya se ha grabado en otro móvil."))
    if visit.status == Status.READY or not (visit.upload_info or {}).get("session"):
        visit.upload_info = {**(visit.upload_info or {}), "session": session}
        if visit.status == Status.READY:
            visit.status = Status.RECORDING
        visit.save(update_fields=["status", "upload_info"])
    return visit


def clean_session(value):
    value = str(value or "")
    if not (8 <= len(value) <= 64 and value.replace("-", "").isalnum()):
        raise ValidationError(_("Los datos de la grabación no son válidos."))
    return value


def receive_chunk(visit, index, take, session, content_type, data):
    """A piece of the recording. The same one twice is the same one: the phone sends again
    whatever it is not sure of."""
    if visit.status in RECORDED and _own_session(visit, session):
        return  # it is all here already
    suffix = visit_storage.suffix_for(content_type)
    if suffix is None or not data or len(data) > MAX_CHUNK_BYTES:
        raise ValidationError(_("Eso no parece una grabación."))
    if not (0 <= index < visit_storage.MAX_CHUNKS and 0 <= take < visit_storage.MAX_CHUNKS):
        raise ValidationError(_("Los datos de la grabación no son válidos."))
    visit = _claim(visit, session)
    visit_storage.save_chunk(visit, index, take, suffix, data)


def _number(value):
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError("not a number")
    return max(0.0, float(value))


def _moment(value):
    """An ISO moment of the phone's clock, or None; never in the future."""
    try:
        when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if timezone.is_naive(when):
        return None
    now = timezone.now()
    return when if now - timedelta(days=3650) < when <= now + timedelta(days=1) else None


def _version(value):
    """A version of a photo (docs/spec/display.md) as the phone says it, or ""."""
    return value if isinstance(value, str) and value in display.KINDS else ""


def _clean_finish(visit, data):
    """What the phone says of its recording, checked."""
    rows = {row.photo_id: row for row in visit.photos.all()}
    faces = dict(Face.objects.filter(photo_id__in=rows).values_list("pk", "photo_id"))
    try:
        count = int(data["chunks"])
        takes = [
            {
                "index": int(take["index"]),
                "start": _number(take["start"]),
                "end": _number(take["end"]),
            }
            for take in data.get("takes") or []
        ]
        segments = {pk: [] for pk in rows}
        for item in data.get("segments") or []:
            start, end = _number(item["start"]), _number(item["end"])
            if int(item["photo"]) in rows and end > start:
                segments[int(item["photo"])].append([round(start, 2), round(end, 2)])
        marks = []
        for item in (data.get("marks") or [])[:MAX_MARKS]:
            photo = int(item["photo"]) if item.get("photo") else None
            face = int(item["face"]) if item.get("face") else None
            photo = photo if photo in rows else None
            face = face if faces.get(face) == photo else None
            mark = VisitMark(at_seconds=_number(item["at"]), photo_id=photo, face_id=face)
            mark.shown_kind = _version(item.get("version"))
            if mark.shown_kind:
                mark.kind = VisitMark.Kind.VERSION
            elif face:
                mark.kind = VisitMark.Kind.FACE
            marks.append(mark)
        shown = data.get("versions") or {}
        shown = {pk: _version(shown.get(str(pk))) for pk in rows}
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ValidationError(_("Los datos de la grabación no son válidos.")) from None
    if not 0 < count <= visit_storage.MAX_CHUNKS:
        raise ValidationError(_("La grabación está vacía."))
    return count, sorted(takes, key=lambda take: take["index"]), segments, marks, shown


def finish(visit, session, data):
    """Every piece is here: the worker may join them. Refused, saying which, if one is
    missing. Repeating it once accepted changes nothing (the phone may not have heard)."""
    if visit.status in RECORDED and _own_session(visit, session):
        return visit
    if not isinstance(data, dict):
        raise ValidationError(_("Los datos de la grabación no son válidos."))
    count, takes, segments, marks, shown = _clean_finish(visit, data)
    received = visit_storage.chunks(visit)
    missing = [index for index in range(count) if index not in received]
    if missing:
        raise MissingChunks(missing)
    visit = _claim(visit, session)
    with transaction.atomic():
        visit = Visit.objects.select_for_update().get(pk=visit.pk)
        if visit.status != Status.RECORDING:
            return visit
        for row in visit.photos.all():
            row.segments = segments[row.photo_id]
            row.shown_kind = shown[row.photo_id]
            row.save(update_fields=["segments", "shown_kind"])
        visit.marks.all().delete()
        for mark in marks:
            mark.visit = visit
        VisitMark.objects.bulk_create(marks)
        visit.upload_info = {"session": session, "chunks": count, "takes": takes}
        visit.started_at = _moment(data.get("started_at")) or timezone.now()
        visit.ended_at = _moment(data.get("ended_at")) or timezone.now()
        visit.status = Status.UPLOADED
        visit.error, visit.retry_at, visit.attempts = "", None, 0
        visit.save()
    logger.info("event=visit_uploaded visit=%s chunks=%s", visit.pk, count)
    return visit


# ---------------------------------------------------------------------------
# Deleting and retrying
# ---------------------------------------------------------------------------


def _forget_audio(visit):
    if visit.audio_key:
        FileCleanup.objects.create(kind=FileCleanup.Kind.VISIT, name=visit.audio_key)


def _delete_drafts(visit):
    """The clips nobody accepted, with their files."""
    for story in PhotoStory.objects.filter(
        visit_photos__visit=visit, status=PhotoStory.Status.DRAFT
    ):
        if story.audio_key:
            FileCleanup.objects.create(kind=FileCleanup.Kind.STORY, name=story.audio_key)
        story.delete()


@transaction.atomic
def delete_recording(user, visit):
    """«Borrar la grabación completa», once reviewed: only the accepted clips stay."""
    check_manage(user, visit)
    if visit.status != Status.DONE:
        raise ValidationError(_("Primero termina la revisión."))
    if not visit.audio_key:
        return
    _forget_audio(visit)
    _delete_drafts(visit)
    visit.audio_key = ""
    visit.save(update_fields=["audio_key"])
    audit.log(user, "visit.delete_recording", visit)


def delete(user, visit):
    """The whole visit: recording, clips not accepted and suggestions. What was accepted is
    already part of the album (stories and proposals) and stays."""
    check_manage(user, visit)
    folder_owner = Visit(pk=visit.pk)
    with transaction.atomic():
        audit.log(user, "visit.delete", visit, person_id=visit.interviewee_id)
        _forget_audio(visit)
        _delete_drafts(visit)
        visit.delete()
    visit_storage.clear_incoming(folder_owner)


def retry(user, visit):
    """An administrator tries a failed visit again: from where it stopped."""
    if not (user and user.is_authenticated and user.is_catalog_admin):
        raise PermissionDenied
    Visit.objects.filter(pk=visit.pk, status=Status.FAILED).update(
        status=Status.PROCESSING if visit.audio_key else Status.UPLOADED,
        error="",
        retry_at=None,
        attempts=0,
    )
