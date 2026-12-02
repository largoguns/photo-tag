"""Events of persons: birthdays, weddings, baptisms… (docs/spec/events.md).

An event type with protagonists (`EventType.subjects`, one or two) gets its description
from the persons chosen, never typed: «Cumpleaños de Carmen», «Boda de Luis y Ana». The
accepted event of a photo keeps who they are (`PhotoEventPerson`), so renaming or
merging a person rewrites the events they are part of.
"""

from django.core.exceptions import ValidationError
from django.db.models.functions import Trim
from django.utils import timezone
from django.utils.translation import gettext as _

from catalog.models import EventType, Person, Photo, PhotoEventPerson, Proposal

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
    description = (description or "").strip()
    if not needs_persons(event_type) or not description:
        return []
    photo = (
        Photo.objects.filter(event_type=event_type, event_people__isnull=False)
        .alias(description_key=Trim("event_description"))
        .filter(description_key__iexact=description)
        .order_by("pk")
        .first()
    )
    return persons_of(photo) if photo else []


def persons_of(photo):
    return [
        row.person for row in PhotoEventPerson.objects.filter(photo=photo).select_related("person")
    ]


def set_for_photo(photo, person_ids):
    """The photo's protagonists become `person_ids` (in order); none clears them."""
    PhotoEventPerson.objects.filter(photo=photo).delete()
    PhotoEventPerson.objects.bulk_create(
        PhotoEventPerson(photo=photo, person_id=pk, position=index)
        for index, pk in enumerate(person_ids)
    )


def events_of(person):
    """[(event_type, description)] of the events where `person` is a protagonist."""
    rows = (
        Photo.objects.visible()
        .filter(event_people__person=person)
        .select_related("event_type")
        .order_by("event_type__order", "event_description")
        .values_list("event_type", "event_description")
        .distinct()
    )
    types = EventType.objects.in_bulk({type_id for type_id, _d in rows})
    seen, events = set(), []
    for type_id, description in rows:
        key = (type_id, description.strip().casefold())
        if type_id in types and key not in seen:
            seen.add(key)
            events.append((types[type_id], description.strip()))
    return events


def refresh_for(person):
    """Rewrite the events where `person` is a protagonist (after a rename or a merge):
    photos (exported again), open proposals and the videos of each event."""
    from videos.models import VideoJob

    photo_ids = set(
        PhotoEventPerson.objects.filter(person=person).values_list("photo_id", flat=True)
    )
    moved = {}  # (type id, old description) → new description
    for photo in Photo.objects.filter(pk__in=photo_ids).select_related("event_type"):
        if photo.event_type is None:
            continue
        new = describe(photo.event_type, persons_of(photo))
        if new != photo.event_description:
            moved[(photo.event_type_id, photo.event_description.strip())] = new
            photo.event_description = new
            photo.catalog_changed_at = timezone.now()
            photo.save(update_fields=["event_description", "catalog_changed_at"])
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
