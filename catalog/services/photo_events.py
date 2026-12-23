"""Accepted events of a photo (docs/spec/multiple-events.md).

A photo has from 0 to PHOTO_MAX_EVENTS events (PhotoEvent), one of each type except for
types with protagonists: a photo may be «Cumpleaños de Ana» and «Cumpleaños de Luis», but
not two «Vacaciones». An event is its type plus its description (any case, no surrounding
spaces) and cannot repeat in a photo.

Event proposals add an event, replace one or remove one. This module holds the rules,
used when proposing (`plan`) and again when accepting (`conflict`), and applies an accepted
proposal (`apply`). The voting service (voting.py) calls it; batch tagging and renaming
events go through voting with administrator proposals.
"""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.translation import gettext as _

from catalog.models import Photo, PhotoEvent, PhotoEventPerson, Proposal, event_key

Action = Proposal.EventAction
key = event_key


class EventExists(ValidationError):
    """The photo already has exactly this event."""


class NoRoom(ValidationError):
    """The photo already has PHOTO_MAX_EVENTS events."""


def max_events():
    return settings.PHOTO_MAX_EVENTS


def events_of(photo):
    """The accepted events of a photo, in display order (type order, then acceptance)."""
    return list(PhotoEvent.objects.filter(photo_id=photo.pk).select_related("event_type"))


def has_room(photo, events=None):
    count = len(events) if events is not None else PhotoEvent.objects.filter(photo=photo).count()
    return count < max_events()


def person_ids(event):
    return list(event.people.order_by("position").values_list("person_id", flat=True))


def persons_of(event):
    return [row.person for row in event.people.order_by("position").select_related("person")]


def set_persons(event, ids):
    """The event's protagonists become `ids` (in order); none clears them."""
    PhotoEventPerson.objects.filter(photo_event=event).delete()
    PhotoEventPerson.objects.bulk_create(
        PhotoEventPerson(photo_event=event, person_id=pk, position=index)
        for index, pk in enumerate(ids)
    )


def label(event):
    return (
        f"{event.event_type} — {event.description}" if event.description else str(event.event_type)
    )


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------


def _same_persons(a, b):
    return sorted(a) == sorted(b)


def _check_target(photo, target):
    if target is None or target.photo_id != photo.pk:
        raise ValidationError(_("Ese evento ya no está en la foto."))


def _check_against(others, event_type, description_key, ids):
    """A new value for one event must not clash with the photo's other events."""
    for other in others:
        if other.event_type_id != event_type.pk:
            continue
        if other.description_key == description_key:
            raise EventExists(_("La foto ya tiene ese evento."))
        if not event_type.subjects:
            raise ValidationError(
                _("La foto ya tiene otro evento «%(type)s»: cambia ese en su lugar.")
                % {"type": event_type}
            )
        if ids and _same_persons(person_ids(other), ids):
            raise ValidationError(
                _("La foto ya tiene un evento «%(type)s» con esas personas.") % {"type": event_type}
            )


def plan(photo, action, event_type, description, ids, target=None, events=None):
    """Check an event proposal on `photo` and return (action, target).

    An «add» of a type without protagonists the photo already has becomes a «replace» of
    that event (spec: «Cambiará el evento…»); so does an «add» of an event the photo has
    with other protagonists (an old event that gets its persons linked).
    """
    events = events_of(photo) if events is None else events
    ids = list(ids or [])
    description_key = key(description)
    if action == Action.REMOVE:
        _check_target(photo, target)
        return Action.REMOVE, target
    if action == Action.REPLACE:
        _check_target(photo, target)
        if (
            target.event_type_id == event_type.pk
            and target.description_key == description_key
            and person_ids(target) == ids
        ):
            raise EventExists(_("El evento ya es ese."))
        _check_against([e for e in events if e.pk != target.pk], event_type, description_key, ids)
        return Action.REPLACE, target

    same = next(
        (
            e
            for e in events
            if e.event_type_id == event_type.pk and e.description_key == description_key
        ),
        None,
    )
    if same is not None:
        if ids and ids != person_ids(same):
            return Action.REPLACE, same
        persons = persons_of(same)
        if persons:
            # Who is already linked, so the user knows why (docs/spec/events.md).
            names = " y ".join(person.shown_name for person in persons)
            raise EventExists(
                _("La foto ya tiene «%(event)s», con %(names)s.")
                % {"event": same.description or same.event_type, "names": names}
            )
        raise EventExists(_("Ese evento ya está aceptado."))
    if not event_type.subjects:
        same_type = next((e for e in events if e.event_type_id == event_type.pk), None)
        if same_type is not None:
            return Action.REPLACE, same_type
    else:
        _check_against(events, event_type, description_key, ids)
    if len(events) >= max_events():
        raise NoRoom(
            _("La foto ya tiene %(count)s eventos: cambia o quita uno para añadir otro.")
            % {"count": max_events()}
        )
    return Action.ADD, None


def conflict(photo, proposal):
    """True when an open proposal can no longer be applied as it is (checked again when
    it is accepted, with the photo locked): its event is gone, another proposal filled the
    last free place or added that type."""
    action = proposal.event_action
    target = proposal.target_event
    if proposal.event_type is None:
        return True
    try:
        planned, _target = plan(
            photo,
            action,
            proposal.event_type,
            (proposal.value or {}).get("description", ""),
            (proposal.value or {}).get("persons") or [],
            target,
        )
    except ValidationError:
        return True
    return planned != action


def is_specific(event_type, description):
    """A specific event: neither of a catch-all type («Misceláneo») nor without a
    description (photo-suggestions.md, «Mismo momento»)."""
    return not event_type.is_catch_all and bool((description or "").strip())


def year_span(dates):
    """(first, last) year of `dates`, pairs (precision, date value) of an event's photos.
    Decades only count when no photo has a year; None without dated photos."""
    years, decades = [], []
    for precision, value in dates:
        if not value:
            continue
        if precision == Photo.DatePrecision.DECADE:
            decades.append(value.year // 10 * 10)
        else:
            years.append(value.year)
    if years:
        return min(years), max(years)
    if decades:
        return min(decades), max(decades) + 9
    return None


def catch_all_to_replace(photo, proposal):
    """The photo's only event, when accepting `proposal` (an «add» of a specific event)
    should replace it instead of adding a second one: that event is not specific and is of
    the same type or a catch-all one. None otherwise."""
    if proposal.event_action != Action.ADD or proposal.event_type is None:
        return None
    description = ((proposal.value or {}).get("description") or "").strip()
    if not description:
        return None
    events = events_of(photo)
    if len(events) != 1:
        return None
    only = events[0]
    if is_specific(only.event_type, only.description):
        return None
    same_type = only.event_type_id == proposal.event_type_id
    if proposal.event_type.is_catch_all and not (same_type and not only.description.strip()):
        return None  # «Misceláneo · algo» never replaces another catch-all event
    if same_type or only.event_type.is_catch_all:
        return only
    return None


def competitors(proposal):
    """Open proposals that lose when `proposal` is accepted."""
    others = Proposal.objects.filter(
        photo_id=proposal.photo_id, kind=Proposal.Kind.EVENT, status=Proposal.Status.OPEN
    ).exclude(pk=proposal.pk)
    if proposal.event_action in (Action.REPLACE, Action.REMOVE):
        return others.filter(
            event_action__in=[Action.REPLACE, Action.REMOVE],
            target_event_id=proposal.target_event_id,
        )
    if proposal.event_type is not None and not proposal.event_type.subjects:
        return others.filter(event_action=Action.ADD, event_type_id=proposal.event_type_id)
    return others.none()


def apply(proposal):
    """Make an accepted event proposal true. Returns the proposal that had created the
    event it replaced or removed (None for an «add» or an event without one)."""
    value = proposal.value or {}
    ids = value.get("persons") or []
    if proposal.event_action == Action.ADD:
        event = PhotoEvent.objects.create(
            photo_id=proposal.photo_id,
            event_type=proposal.event_type,
            description=value.get("description", ""),
            proposal=proposal,
        )
        set_persons(event, ids)
        return None
    target = proposal.target_event
    previous = target.proposal
    if proposal.event_action == Action.REMOVE:
        target.delete()
        proposal.target_event = None  # gone (SET_NULL); the value keeps what it was
        return previous
    target.event_type = proposal.event_type
    target.description = value.get("description", "")
    target.proposal = proposal
    target.accepted_at = timezone.now()
    target.save()
    set_persons(target, ids)
    return previous
