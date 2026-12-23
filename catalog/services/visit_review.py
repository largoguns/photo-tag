"""The review of a visit (docs/spec/visits.md, 7): what was said, photo by photo, before it
reaches anybody else. What is accepted goes in as the reviewer's own proposals, by the same
paths as the photo page; the rest stays here, rejected.
"""

import logging
from dataclasses import dataclass, field

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import pgettext

from accounts.services import audit
from catalog.models import (
    EventType,
    Face,
    Person,
    PersonNickname,
    PhotoEvent,
    PhotoStory,
    Proposal,
    Visit,
    VisitPhoto,
    VisitSuggestion,
    event_key,
)
from catalog.services import (
    anecdotes,
    event_people,
    kinship,
    life_dates,
    photo_events,
    relationships,
    stories,
    vetoes,
    visits,
    voting,
)
from catalog.services.names import name_key

logger = logging.getLogger("catalog")

Kind = VisitSuggestion.Kind
Status = VisitSuggestion.Status

MAX_CANDIDATES = 4


def _check(user, visit):
    visits.check_manage(user, visit)
    if visit.status != Visit.Status.REVIEW:
        raise ValidationError(_("Esta visita ya se ha revisado."))


# ---------------------------------------------------------------------------
# What is shown
# ---------------------------------------------------------------------------


@dataclass
class Block:
    """One photo of the review."""

    row: VisitPhoto
    number: int
    suggestions: list = field(default_factory=list)

    @property
    def title(self):
        event = next(iter(self.row.photo.events.all()), None)
        return event.description or event.event_type.localized_name if event else ""

    @property
    def pending(self):
        return sum(1 for s in self.suggestions if s.status == Status.PENDING)


def _newcomers(rows):
    """{(visit photo pk, token): suggestion «persona nueva»}."""
    return {
        (s.visit_photo_id, s.payload.get("token")): s
        for row in rows
        for s in row.suggestions.all()
        if s.kind == Kind.NEW_PERSON
    }


class Labels:
    """What each suggestion says, with a single query for its people."""

    def __init__(self, rows):
        self.newcomers = _newcomers(rows)
        ids = set()
        for row in rows:
            for suggestion in row.suggestions.all():
                ids |= {who.get("person") for who in _people_of(suggestion)}
                ids.add(suggestion.payload.get("person_id"))
                ids.add(suggestion.payload.get("person"))
        ids = {pk for pk in ids if isinstance(pk, int)}
        self.persons = {p.pk: p.resolved() for p in Person.objects.filter(pk__in=ids)}
        self.types = {t.pk: t for t in EventType.objects.all()}

    def name(self, suggestion, who):
        person = self.persons.get(who.get("person"))
        if person is not None:
            return person.shown_name
        newcomer = self.newcomers.get((suggestion.visit_photo_id, who.get("token")))
        if newcomer is None:
            return "?"
        chosen = self.persons.get(newcomer.payload.get("person_id"))
        return chosen.shown_name if chosen else newcomer.payload.get("name", "?")

    def text(self, s, faces):
        data = s.payload
        if s.kind == Kind.NEW_PERSON:
            return data.get("name", "")
        if s.kind == Kind.FACE_NAME:
            values = {"where": faces.get(data.get("face"), "?"), "name": self.name(s, data)}
            if self._is_new(s, data):
                return _("La cara %(where)s es %(name)s (persona nueva)") % values
            return _("La cara %(where)s es %(name)s") % values
        if s.kind == Kind.RELATIONSHIP:
            a = self.persons.get(data["a"].get("person"))
            role = str(kinship.role_label(data["role"], a.known_sex if a else "")).lower()
            return _("%(a)s es %(role)s de %(b)s") % {
                "a": self.name(s, data["a"]),
                "role": role,
                "b": self.name(s, data["b"]),
            }
        if s.kind == Kind.DATE:
            label = life_dates.value_label(data["value"])
            if data.get("age") is not None:
                return _("Hacia %(when)s (tenía %(age)s)") % {"when": label, "age": data["age"]}
            return label
        if s.kind == Kind.PLACE:
            return " · ".join(part for part in (data["name"], data.get("locality")) if part)
        event_type = self.types.get(data.get("event_type"))
        name = event_type.localized_name if event_type else "?"
        if data.get("people"):
            names = [self.name(s, who) for who in data["people"]]
            return f"{name} — {pgettext('names', ' y ').join(names)}"
        return f"{name} — {data['description']}" if data.get("description") else name

    def _is_new(self, s, who):
        if who.get("person"):
            return False
        newcomer = self.newcomers.get((s.visit_photo_id, who.get("token")))
        return newcomer is not None and not newcomer.payload.get("person_id")


def _people_of(suggestion):
    from catalog.services.visit_extraction import _people_in

    return _people_in(suggestion.kind, suggestion.payload)


def face_places(photo):
    """{face pk: «de la izquierda»…} as a sentence says it."""
    faces = visits.visible_faces(photo)
    if len(faces) == 1:
        return {faces[0].pk: _("de la foto")}
    zones = [visits.zone(face, photo) for face in faces]
    texts = {"left": _("de la izquierda"), "center": _("del centro"), "right": _("de la derecha")}
    result, seen = {}, {}
    for face, zone in zip(faces, zones, strict=True):
        seen[zone] = seen.get(zone, 0) + 1
        text = texts[zone]
        if zones.count(zone) > 1:  # counted from the left, as they are seen
            text = _("%(number)d.ª %(where)s") % {"number": seen[zone], "where": text}
        result[face.pk] = text
    return result


def candidates(name, user):
    """People of the album who could be the one with this name: its words are theirs."""
    words = {word for word in name_key(name).split() if word not in anecdotes.PARTICLES}
    if not words:
        return []
    nicknames = {}
    for pk, text in PersonNickname.objects.values_list("person_id", "text"):
        nicknames.setdefault(pk, []).append(text)
    found = []
    people = vetoes.hide(Person.objects.active().filter(is_provisional=False), user)
    for person in people.order_by("display_name"):
        own = set(name_key(" ".join([person.shown_name, *nicknames.get(person.pk, [])])).split())
        if words <= own:
            found.append(person)
    return found[:MAX_CANDIDATES]


def blocks(user, visit):
    """What the review shows, photo by photo: only those they talked about."""
    rows = [row for row in visits.rows_for(user, visit) if row.segments]
    labels = Labels(rows)
    result = []
    for number, row in enumerate(rows, start=1):
        places = face_places(row.photo)
        block = Block(row, number, list(row.suggestions.all()))
        for suggestion in block.suggestions:
            suggestion.label = labels.text(suggestion, places)
            if suggestion.kind == Kind.NEW_PERSON:
                suggestion.candidates = candidates(suggestion.payload.get("name", ""), user)
                suggestion.chosen = labels.persons.get(suggestion.payload.get("person_id"))
                suggestion.undecided = _undecided(suggestion)
        result.append(block)
    return result


def _suggestions(visit):
    return VisitSuggestion.objects.filter(visit_photo__visit=visit)


def pending_count(visit):
    return _suggestions(visit).filter(status=Status.PENDING).count()


# ---------------------------------------------------------------------------
# Deciding
# ---------------------------------------------------------------------------


def _undecided(suggestion):
    """A name somebody in the album has: whether it is them has to be said."""
    data = suggestion.payload
    return not data.get("choice") and bool(candidates(data.get("name", ""), None))


def decide(user, visit, suggestion, accept):
    """✓ or ✕; the same one twice takes it back."""
    _check(user, visit)
    if suggestion.status == Status.SENT:
        return
    wanted = Status.ACCEPTED if accept else Status.REJECTED
    suggestion.status = Status.PENDING if suggestion.status == wanted else wanted
    suggestion.error = ""
    suggestion.save(update_fields=["status", "error"])


def who_is(user, visit, suggestion, person):
    """Who a new name is: a `person` of the album, or somebody new (None)."""
    _check(user, visit)
    if suggestion.kind != Kind.NEW_PERSON or suggestion.status == Status.SENT:
        return
    if person is not None and vetoes.is_vetoed(user, person):
        raise ValidationError(_("Elige a la persona."))
    data = {**suggestion.payload, "choice": "existing" if person else "new"}
    data["person_id"] = person.resolved().pk if person else None
    suggestion.payload = data
    suggestion.status, suggestion.error = Status.ACCEPTED, ""
    suggestion.save(update_fields=["payload", "status", "error"])


def accept_all(user, visit):
    _check(user, visit)
    _suggestions(visit).filter(status=Status.PENDING).update(status=Status.ACCEPTED)


def save_story(user, visit, row, *, text=None, keep=None):
    """The text of a clip, corrected, and whether it is kept as a story."""
    _check(user, visit)
    fields = []
    if text is not None:
        row.transcript = stories._clean_text(text, True, from_visit=True)
        fields.append("transcript")
    if keep is not None:
        row.save_story = bool(keep) and row.story_id is not None
        fields.append("save_story")
    row.save(update_fields=fields)
    if text is not None and row.story_id and row.story.status == PhotoStory.Status.DRAFT:
        PhotoStory.objects.filter(pk=row.story_id).update(text=row.transcript)


# ---------------------------------------------------------------------------
# «Enviar a votación»
# ---------------------------------------------------------------------------


class Sender:
    """Sends what was accepted. Each one on its own: one that cannot be sent says why and
    stays accepted; the others go."""

    ORDER = (Kind.DATE, Kind.PLACE, Kind.FACE_NAME, Kind.EVENT, Kind.RELATIONSHIP)

    def __init__(self, user, visit):
        self.user, self.visit = user, visit
        self.rows = {row.pk: row for row in visits.rows_for(user, visit)}
        self.newcomers = _newcomers(self.rows.values())
        self.created = {}  # {name key: pk} new people of this visit: one per name
        self.used = set()  # pks of the «persona nueva» somebody was created from

    def person(self, suggestion, who):
        """The person a suggestion is about; a new one is created the first time."""
        if who.get("person"):
            person = Person.objects.filter(pk=who["person"]).first()
            if person is None:
                raise ValidationError(_("Esa persona ya no está en el álbum."))
            return person.resolved()
        newcomer = self.newcomers.get((suggestion.visit_photo_id, who.get("token")))
        if newcomer is None:
            raise ValidationError(_("No se sabe de quién se habla."))
        name = newcomer.payload.get("name", "")
        if newcomer.status == Status.REJECTED:
            raise ValidationError(_("Has descartado a «%(name)s».") % {"name": name})
        if newcomer.payload.get("person_id"):
            person = Person.objects.filter(pk=newcomer.payload["person_id"]).first()
            if person is None:
                raise ValidationError(_("Esa persona ya no está en el álbum."))
            return person.resolved()
        if _undecided(newcomer):
            raise ValidationError(_("Di quién es «%(name)s».") % {"name": name})
        self.used.add(newcomer.pk)
        key = name_key(name)
        # Read again: it may have been accepted since, or be gone with a proposal undone.
        person = Person.objects.filter(pk=self.created.get(key)).first()
        if person is None:
            person = voting.resolve_person(name, self.user, new=True)
        self.created[key] = person.pk
        return person.resolved()

    # --- By kind: each one returns its proposal, or None if there is none to link. ---

    def face_name(self, s, photo):
        face = Face.objects.filter(pk=s.payload["face"], photo=photo).first()
        if face is None:
            raise ValidationError(_("Esa cara ya no está en la foto."))
        person = self.person(s, s.payload)
        if face.person_id == person.pk:
            return None
        return voting.create_proposal(
            self.user, photo, Proposal.Kind.FACE_IDENTITY, face=face, person=person
        )

    def date(self, s, photo):
        value = s.payload["value"]
        if (
            photo.date_value == life_dates.value_date(value)
            and photo.date_precision == value["precision"]
        ):
            return None
        return voting.create_proposal(self.user, photo, Proposal.Kind.DATE, value=value)

    def place(self, s, photo):
        name = s.payload["name"]
        if photo.location_id and name_key(photo.location.name) == name_key(name):
            return None
        return voting.create_proposal(
            self.user,
            photo,
            Proposal.Kind.LOCATION,
            location_name=name,
            locality=s.payload.get("locality", ""),
        )

    def event(self, s, photo):
        event_type = EventType.objects.filter(pk=s.payload["event_type"]).first()
        if event_type is None:
            raise ValidationError(_("Ese tipo de evento ya no existe."))
        people = [self.person(s, who) for who in s.payload.get("people", [])]
        description = s.payload.get("description", "")
        if event_people.needs_persons(event_type):
            description = event_people.describe(event_type, people)
        if PhotoEvent.objects.filter(
            photo=photo, event_type=event_type, description_key=event_key(description)
        ).exists():
            return None
        try:
            return voting.create_proposal(
                self.user,
                photo,
                Proposal.Kind.EVENT,
                event_type=event_type,
                event_persons=people,
                value={"description": description},
            )
        except photo_events.EventExists:
            return None

    def relationship(self, s, _photo):
        """Relationships are not voted (docs/spec/relationships.md): it is saved."""
        a, b = self.person(s, s.payload["a"]), self.person(s, s.payload["b"])
        role = s.payload["role"]
        if a.is_provisional and b.is_provisional:
            raise ValidationError(_("Solo se puede hacer con personas ya aceptadas en el álbum."))
        if b.is_provisional:  # the subject has to be somebody of the album: say it backwards
            a, b, role = b, a, kinship.inverse_role(role)
        relationships.add(self.user, b, role, other=a)
        return None

    def send(self):
        accepted = [
            s
            for row in self.rows.values()
            for s in row.suggestions.all()
            if s.status == Status.ACCEPTED and s.kind != Kind.NEW_PERSON
        ]
        accepted.sort(key=lambda s: (self.ORDER.index(s.kind), s.pk))
        sent, failed = 0, 0
        for s in accepted:
            row = self.rows[s.visit_photo_id]
            photo = type(row.photo).objects.select_related("location").get(pk=row.photo_id)
            try:
                with transaction.atomic():
                    proposal = getattr(self, s.kind)(s, photo)
            except ValidationError as exc:
                s.error = " ".join(exc.messages)[:300]
                s.save(update_fields=["error"])
                failed += 1
                continue
            s.status, s.proposal, s.error = Status.SENT, proposal, ""
            s.save(update_fields=["status", "proposal", "error"])
            sent += 1
        return sent, failed

    def publish(self):
        """The accepted clips become voice stories of their photo."""
        count = 0
        for row in self.rows.values():
            story = row.story
            if story is None or not row.save_story or story.status != PhotoStory.Status.DRAFT:
                continue
            now = timezone.now()
            PhotoStory.objects.filter(pk=story.pk).update(
                status=PhotoStory.Status.READY,
                told_by=self.visit.interviewee,
                text=row.transcript,
                ready_at=now,
                updated_at=now,
            )
            story.refresh_from_db()
            # Who is in it now, with the names accepted a moment ago.
            story.persons.set(stories.default_persons(row.photo))
            stories._became_ready(story)
            count += 1
        return count


@dataclass
class Result:
    sent: int
    failed: int
    stories: int


def send(user, visit):
    """Everything accepted goes; nothing else does. If something could not be sent, the
    visit stays in review with the reason next to it."""
    with transaction.atomic():
        locked = Visit.objects.select_for_update().get(pk=visit.pk)
        _check(user, locked)
        sender = Sender(user, locked)
        sent, failed = sender.send()
        published = sender.publish()
        if not failed:
            _suggestions(locked).filter(kind=Kind.NEW_PERSON).filter(
                Q(status=Status.ACCEPTED) | Q(pk__in=sender.used)
            ).update(status=Status.SENT)
            _suggestions(locked).filter(status=Status.PENDING).update(status=Status.REJECTED)
            locked.status = Visit.Status.DONE
            locked.save(update_fields=["status"])
        audit.log(user, "visit.send", locked, sent=sent, failed=failed, stories=published)
    logger.info("event=visit_sent visit=%s sent=%s failed=%s", visit.pk, sent, failed)
    return Result(sent, failed, published)
