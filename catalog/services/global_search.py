"""The desktop top bar's search (docs/spec/desktop-layout.md, 1.2): people (by name,
honorific or nickname, with their face), events (type and description, with how many
photos) and places, at most 5 of each, accents and case ignored. Persons the user vetoed
are left out, as everywhere."""

from dataclasses import dataclass, field
from urllib.parse import urlencode

from django.urls import reverse

from catalog.models import Location, Person
from catalog.services import events as events_service
from catalog.services import person_details, vetoes
from catalog.services.names import matches, name_key

LIMIT = 5
MIN_LETTERS = 2


@dataclass
class Hit:
    label: str
    url: str
    hint: str = ""
    face_id: int | None = None
    icon: str = ""


@dataclass
class Section:
    key: str
    hits: list = field(default_factory=list)
    gallery_url: str = ""  # «Ver todo en la galería»: the gallery with the first hit's filter


def _gallery(**params):
    return f"{reverse('gallery')}?{urlencode(params)}"


def _people(user, query):
    from catalog.services.avatars import avatar_faces

    accepted = vetoes.hide(Person.objects.active(), user).filter(is_provisional=False)
    found = person_details.search_persons(accepted.order_by("display_name", "pk"), query)
    found = found[:LIMIT]
    faces = avatar_faces([person.pk for person, _nickname in found])
    hits = [
        Hit(
            person.shown_name,
            reverse("person_detail", args=[person.pk]),
            hint=nickname or "",
            face_id=faces.get(person.pk),
            icon="pets" if person.is_pet else "person",
        )
        for person, nickname in found
    ]
    gallery = _gallery(person=found[0][0].pk) if found else ""
    return Section("people", hits, gallery)


def _events(query):
    from django.utils.translation import ngettext

    rows, _types = events_service.screen(query)
    rows = rows[:LIMIT]
    hits = []
    for row in rows:
        url = reverse("event_detail", args=[row.event_type.pk])
        count = ngettext("%(count)s foto", "%(count)s fotos", row.photo_count) % {
            "count": row.photo_count
        }
        hits.append(
            Hit(
                row.description,
                f"{url}?{urlencode({'d': row.description})}",
                hint=f"{row.event_type} · {count}",
                icon="event",
            )
        )
    gallery = _gallery(event=rows[0].event_type.pk, d=rows[0].description) if rows else ""
    return Section("events", hits, gallery)


def _places(query):
    places = [
        place
        for place in Location.objects.filter(
            merged_into__isnull=True, is_provisional=False, active=True
        ).order_by("name")
        if matches(query, place.name, place.locality)
    ][:LIMIT]
    hits = [
        Hit(place.name, _gallery(location=place.pk), hint=place.locality, icon="location_on")
        for place in places
    ]
    gallery = _gallery(location=places[0].pk) if places else ""
    return Section("places", hits, gallery)


def search(user, query):
    """[Section] with hits for `query` (people, events, places), or [] for fewer than 2
    letters."""
    query = (query or "").strip()
    if len(name_key(query).replace(" ", "")) < MIN_LETTERS:
        return []
    sections = [_people(user, query), _events(query), _places(query)]
    return [section for section in sections if section.hits]
