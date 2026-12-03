"""Helpers shared by the tests."""


def add_event(photo, event_type, description="", persons=()):
    """An accepted event on `photo` (docs/spec/multiple-events.md), straight in the database."""
    from catalog.models import PhotoEvent
    from catalog.services import photo_events

    event = PhotoEvent.objects.create(photo=photo, event_type=event_type, description=description)
    photo_events.set_persons(event, [getattr(person, "pk", person) for person in persons])
    return event


def events(photo):
    """[(event type, description)] of a photo, in display order."""
    from catalog.services import photo_events

    return [(event.event_type, event.description) for event in photo_events.events_of(photo)]


def event(photo):
    """The only accepted event of `photo` as (type, description), or None."""
    found = events(photo)
    assert len(found) <= 1, found
    return found[0] if found else None


def protagonists(photo):
    """Person pks of the only accepted event of `photo`."""
    from catalog.services import photo_events

    found = photo_events.events_of(photo)
    return photo_events.person_ids(found[0]) if found else []


def persons(photo):
    """Protagonists (Person objects) of the only accepted event of `photo`."""
    from catalog.services import photo_events

    found = photo_events.events_of(photo)
    assert len(found) <= 1, found
    return photo_events.persons_of(found[0]) if found else []


def description(photo):
    """Description of the only accepted event of `photo` ("" without one)."""
    found = event(photo)
    return found[1] if found else ""


def event_type(photo):
    """Type of the only accepted event of `photo`, or None."""
    found = event(photo)
    return found[0] if found else None
