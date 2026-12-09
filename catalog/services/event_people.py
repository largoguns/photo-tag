"""Events of persons: birthdays, weddings, baptisms… (docs/spec/events.md).

An event type with protagonists (`EventType.subjects`, one or two) gets its description
from the persons chosen, never typed: «Cumpleaños de Carmen», «Boda de Luis y Ana». The
accepted event of a photo (`PhotoEvent`) keeps who they are (`PhotoEventPerson`), so
renaming or merging a person rewrites the events they are part of.
"""

import re
from dataclasses import dataclass
from dataclasses import field as dataclass_field

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models.functions import Trim
from django.utils import timezone
from django.utils.translation import gettext as _

from catalog.models import (
    EventType,
    Person,
    Photo,
    PhotoEvent,
    PhotoEventPerson,
    Proposal,
    event_key,
)
from catalog.services.names import name_key

FIELDS = ("subject1", "subject2")  # form fields of the protagonists, in order


def describe(event_type, persons):
    """«Boda de Luis y Ana»: the type's name (data, always in Spanish) and the names."""
    names = [person.display_name for person in persons]
    return f"{event_type.name} de {' y '.join(names)}"[:255]


def needs_persons(event_type):
    return event_type is not None and event_type.subjects > 0


def check(event_type, persons):
    """Raise ValidationError unless `persons` are the protagonists `event_type` needs."""
    wanted = event_type.subjects
    if len(persons) != wanted:
        if wanted == 1:
            raise ValidationError(_("Elige de quién es el evento."))
        raise ValidationError(_("Elige a las dos personas del evento."))
    if len({getattr(person, "pk", person) for person in persons}) != len(persons):
        raise ValidationError(_("Elige dos personas distintas."))


def from_form(data, event_type, user, prefix=""):
    """Persons chosen in a form: `<prefix>subject1_id` (picked from the list) or
    `<prefix>subject1` (a typed name, resolved like when naming a face). Empty fields are
    skipped; check() says what is missing."""
    from catalog.services import voting

    if not needs_persons(event_type):
        return []
    filled = []
    for field in FIELDS[: event_type.subjects]:
        name = f"{prefix}{field}"
        person_id = str(data.get(f"{name}_id", "")).strip()
        typed = str(data.get(name, "")).strip()
        if person_id.isdigit() or typed:
            filled.append((name, person_id, typed))
    if not filled:
        return []  # nobody chosen: a known event may bring its own (existing())
    if len(filled) != event_type.subjects:
        check(event_type, filled)  # before creating any person for a typed name
    persons = []
    for name, person_id, typed in filled:
        if person_id.isdigit():
            person = Person.objects.filter(pk=person_id).first()
            if person is None:
                raise ValidationError(_("Esa persona ya no existe."))
            persons.append(person.resolved())
        else:
            new = data.get(f"{name}_new") == "1"
            persons.append(voting.resolve_person(typed, user, new=new))
    return persons


def existing(event_type, description):
    """Protagonists of an already accepted event with this type and description, or []."""
    from catalog.services import photo_events

    if not needs_persons(event_type) or not (description or "").strip():
        return []
    event = (
        PhotoEvent.objects.filter(
            event_type=event_type,
            description_key=event_key(description),
            people__isnull=False,
        )
        .order_by("pk")
        .first()
    )
    return photo_events.persons_of(event) if event else []


def events_of(person):
    """[(event_type, description)] of the events where `person` is a protagonist."""
    rows = (
        PhotoEvent.objects.filter(
            photo__discarded=False, photo__scan__reviewed=True, people__person=person
        )
        .order_by("event_type__order", "description")
        .values_list("event_type", "description")
        .distinct()
    )
    types = EventType.objects.in_bulk({type_id for type_id, _d in rows})
    seen, events = set(), []
    for type_id, description in rows:
        key = (type_id, event_key(description))
        if type_id in types and key not in seen:
            seen.add(key)
            events.append((types[type_id], description.strip()))
    return events


def refresh_for(person):
    """Rewrite the events where `person` is a protagonist (after a rename or a merge):
    photos, open proposals and the videos of each event."""
    from catalog.services import photo_events
    from videos.models import VideoJob

    event_ids = set(
        PhotoEventPerson.objects.filter(person=person).values_list("photo_event_id", flat=True)
    )
    moved = {}  # (type id, old description) → new description
    now = timezone.now()
    for event in PhotoEvent.objects.filter(pk__in=event_ids).select_related("event_type"):
        new = describe(event.event_type, photo_events.persons_of(event))
        if new == event.description:
            continue
        moved[(event.event_type_id, event.description.strip())] = new
        twin = (
            PhotoEvent.objects.filter(
                photo_id=event.photo_id,
                event_type_id=event.event_type_id,
                description_key=event_key(new),
            )
            .exclude(pk=event.pk)
            .exists()
        )
        if twin:
            event.delete()  # the photo already had the renamed event: they become one
        else:
            event.description = new
            event.save(update_fields=["description"])
        Photo.objects.filter(pk=event.photo_id).update(catalog_changed_at=now)
    for proposal in Proposal.objects.filter(
        kind=Proposal.Kind.EVENT, status=Proposal.Status.OPEN
    ).select_related("event_type"):
        ids = (proposal.value or {}).get("persons") or []
        if person.pk in ids and proposal.event_type:
            people = Person.objects.in_bulk(ids)
            proposal.value["description"] = describe(
                proposal.event_type, [people[pk] for pk in ids if pk in people]
            )
            proposal.save(update_fields=["value"])
    for (type_id, old), new in moved.items():
        (
            VideoJob.objects.filter(source_type=VideoJob.SourceType.EVENT, event_type_id=type_id)
            .alias(description_key=Trim("event_description"))
            .filter(description_key__iexact=old)
            .update(event_description=new)
        )


def merge(source, target):
    """`source` is merged into `target`: its protagonist rows and the persons of open
    event proposals move, then the events are rewritten."""
    PhotoEventPerson.objects.filter(person=source).update(person=target)
    for proposal in Proposal.objects.filter(kind=Proposal.Kind.EVENT):
        ids = (proposal.value or {}).get("persons") or []
        if source.pk in ids:
            proposal.value["persons"] = [target.pk if pk == source.pk else pk for pk in ids]
            proposal.save(update_fields=["value"])
    refresh_for(target)


def named_in_open_event(person):
    """True when an open event proposal has `person` as a protagonist."""
    return any(
        person.pk in ((value or {}).get("persons") or [])
        for value in Proposal.objects.filter(
            kind=Proposal.Kind.EVENT, status=Proposal.Status.OPEN
        ).values_list("value", flat=True)
    )


# ---------------------------------------------------------------------------
# Events catalogued before their protagonists (docs/spec/events.md)
# ---------------------------------------------------------------------------

_CONNECTORS = ("de", "of")
_ARTICLES = {"el", "la", "los", "las", "the"}
_SEPARATORS = re.compile(r"\s+(?:y|e|&|and)\s+|\s*,\s*", re.IGNORECASE)


def _names_in(event_type, description):
    """«Cumpleaños de María» → ["María"]; «Boda de Luis y Ana» → ["Luis", "Ana"]. None
    when the description does not read as «<type> de <names>»."""
    text = " ".join((description or "").split())
    key = name_key(text)
    for type_name in filter(None, (event_type.name, event_type.name_en)):
        for connector in _CONNECTORS:
            prefix = name_key(f"{type_name} {connector} ")
            if key.startswith(prefix):
                rest = text[len(prefix) :].strip()
                names = [part.strip() for part in _SEPARATORS.split(rest) if part.strip()]
                return names or None
    return None


def _candidates(name):
    """Active people a typed name refers to: by name, by name with its honorific («Tita
    Pepa») or by nickname, ignoring accents and case; a leading article is skipped."""
    from catalog.models import PersonNickname

    words = name.split()
    if len(words) > 1 and name_key(words[0]) in _ARTICLES:
        name = " ".join(words[1:])
    key = name_key(name)
    found = {
        person.pk: person
        for person in Person.objects.active().only("pk", "display_name", "honorific")
        if key in (name_key(person.display_name), name_key(person.shown_name))
    }
    by_nickname = PersonNickname.objects.filter(
        text_key=key, person__merged_into__isnull=True
    ).select_related("person")
    for nickname in by_nickname:
        found.setdefault(nickname.person_id, nickname.person)
    return list(found.values())


def suggest(event_type, description, photos=()):
    """Who the protagonists of a free-text event may be, without assigning anything:
    one person or None per place. With several matches, the one with an accepted face in
    `photos` wins; still several (or none) leave that place empty."""
    from catalog.models import Face

    if not needs_persons(event_type):
        return []
    empty = [None] * event_type.subjects
    names = _names_in(event_type, description)
    if not names or len(names) != event_type.subjects:
        return empty
    in_photos = set(
        Face.objects.filter(
            photo__in=list(photos), status=Face.Status.ACTIVE, person__isnull=False
        ).values_list("person_id", flat=True)
    )
    result = []
    for name in names:
        found = _candidates(name)
        if len(found) > 1:
            found = [person for person in found if person.pk in in_photos]
        result.append(found[0] if len(found) == 1 else None)
    if len({p.pk for p in result if p}) != len([p for p in result if p]):
        return empty  # «Boda de Ana y Ana»: the same person twice is no suggestion
    return result


@dataclass
class UnlinkedEvent:
    """An old event («Cumpleaños de María») whose photos have no protagonists linked."""

    event_type: EventType
    key: str
    description: str
    photo_ids: list = dataclass_field(default_factory=list)
    suggestion: list = dataclass_field(default_factory=list)
    skipped: bool = False

    @property
    def photo_count(self):
        return len(self.photo_ids)

    @property
    def suggested(self):
        """Every place has a suggested person: «Enlazar todos los sugeridos» takes it."""
        return bool(self.suggestion) and all(self.suggestion)

    @property
    def url(self):
        from django.urls import reverse
        from django.utils.http import urlencode

        base = reverse("event_detail", args=[self.event_type.pk])
        return f"{base}?{urlencode({'d': self.description})}"


def _unlinked_rows():
    """PhotoEvents of visible photos, of types with protagonists and a description, that
    have no protagonists."""
    return PhotoEvent.objects.filter(
        photo__discarded=False,
        photo__scan__reviewed=True,
        event_type__subjects__gt=0,
        people__isnull=True,
    ).exclude(description_key="")


def unlinked_events(with_suggestions=True):
    """(pending, reviewed): the old events without protagonists, by number of photos."""
    from collections import Counter

    from catalog.models import EventLinkSkip

    types = EventType.objects.in_bulk()
    groups, titles = {}, {}
    rows = _unlinked_rows().values_list(
        "photo_id", "event_type_id", "description", "description_key"
    )
    for photo_id, type_id, description, key in rows:
        group = groups.setdefault((type_id, key), UnlinkedEvent(types[type_id], key, ""))
        group.photo_ids.append(photo_id)
        titles.setdefault((type_id, key), Counter())[description.strip()] += 1
    skipped = set(EventLinkSkip.objects.values_list("event_type_id", "description_key"))
    for (type_id, key), group in groups.items():
        group.description = titles[(type_id, key)].most_common(1)[0][0]
        group.skipped = (type_id, key) in skipped
        if with_suggestions and not group.skipped:
            group.suggestion = suggest(
                group.event_type, group.description, Photo.objects.filter(pk__in=group.photo_ids)
            )
    ordered = sorted(groups.values(), key=lambda g: (-g.photo_count, g.description.casefold()))
    return [g for g in ordered if not g.skipped], [g for g in ordered if g.skipped]


def unlinked_count():
    return len(unlinked_events(with_suggestions=False)[0])


def link(user, event_type, description, persons):
    """Link `persons` to every photo of the event that has none yet: an administrator's
    «replace» proposal per photo, accepted at once. If the name changes
    («Maria» → «María»), the event's videos move with it. Returns the photos linked."""
    from accounts.services import audit
    from catalog.models import EventLinkSkip
    from catalog.services import events, voting

    if not user.is_catalog_admin:
        raise PermissionDenied
    persons = [person.resolved() for person in persons]
    check(event_type, persons)
    new_description = describe(event_type, persons)
    key = event_key(description)
    targets = list(
        _unlinked_rows().filter(event_type=event_type, description_key=key).select_related("photo")
    )
    if not targets:
        raise ValidationError(_("Este evento ya no tiene fotos sin protagonistas."))
    linked = failed = 0
    for target in targets:
        try:
            voting.create_proposal(
                user,
                target.photo,
                Proposal.Kind.EVENT,
                event_type=event_type,
                event_persons=persons,
                event_action=Proposal.EventAction.REPLACE,
                target_event=target,
                value={"description": new_description},
            )
            linked += 1
        except ValidationError:
            failed += 1  # the photo already had the event with that name
    moved = 0
    if event_key(new_description) != key:
        moved = events.move_videos(event_type, description, event_type, new_description)
    EventLinkSkip.objects.filter(event_type=event_type, description_key=key).delete()
    audit.log(
        user,
        "event.link_protagonists",
        None,
        event_type=event_type.pk,
        description=description.strip(),
        new=new_description,
        persons=[person.pk for person in persons],
        photos=linked,
        failed=failed,
        videos=moved,
    )
    return linked


def link_all_suggested(user):
    """«Enlazar todos los sugeridos»: every pending event whose persons are recognised
    without ambiguity. Returns (events, photos)."""
    pending, _reviewed = unlinked_events()
    done_events = done_photos = 0
    for group in pending:
        if not group.suggested:
            continue
        try:
            done_photos += link(user, group.event_type, group.description, group.suggestion)
        except ValidationError:
            continue
        done_events += 1
    return done_events, done_photos


def skip(user, event_type, description, undo=False):
    """«Dejar así» (or undo it): the event stops counting as pending."""
    from accounts.services import audit
    from catalog.models import EventLinkSkip

    if not user.is_catalog_admin:
        raise PermissionDenied
    key = event_key(description)
    if undo:
        EventLinkSkip.objects.filter(event_type=event_type, description_key=key).delete()
    else:
        EventLinkSkip.objects.get_or_create(
            event_type=event_type, description_key=key, defaults={"created_by": user}
        )
    audit.log(
        user,
        "event.link_protagonists_skip",
        None,
        event_type=event_type.pk,
        description=description.strip(),
        undo=undo,
    )
