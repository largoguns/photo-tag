"""«Crear evento» from the gallery selection (docs/spec/event-from-selection.md).

The selected photos, plus the ones that look like the same moment as any of them
(photo_suggestions.same_moment), get one event: a new one or an existing specific one.
This module builds what the sheet shows; moments.create_for_photos saves it.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field

import numpy as np
from django.utils.translation import gettext as _

from catalog.models import Face, Location, Person, Photo, PhotoEvent, event_key
from catalog.services import events as events_service
from catalog.services import photo_events, vetoes
from catalog.services import photo_suggestions as ps

SELECTION_EVENT_SUGGESTIONS = 36
SAMPLE_SIZE = 60  # selected photos the candidates are looked for from
SUGGESTED_EVENTS = 5


@dataclass
class SheetPhoto:
    """One photo of the sheet: a selected one or a candidate."""

    photo: Photo
    checked: bool = True
    score: float = 0.0
    strong: bool = False
    reason: str = ""
    event_keys: list = field(default_factory=list)  # «type pk:key» of its specific events

    @property
    def date(self):
        return _date_of(self.photo)

    @property
    def date_value(self):
        """«decade:1980», «year:1985» or ""."""
        date = self.date
        return f"{date[0]}:{date[1]}" if date else ""

    @property
    def date_text(self):
        return date_text(self.date)

    @property
    def events_attr(self):
        return "|".join(self.event_keys)


@dataclass
class ExistingEvent:
    """A specific event the photos can be added to."""

    row: events_service.EventRow
    key: str
    date: tuple | None = None
    location: object = None

    @property
    def value(self):
        return f"{self.row.event_type.pk}:{self.row.description}"

    @property
    def years(self):
        row = self.row
        if row.year_from is None:
            return ""
        if row.year_from == row.year_to:
            return str(row.year_from)
        return f"{row.year_from}–{row.year_to}"

    @property
    def search_text(self):
        return f"{self.row.event_type} {self.row.description}"

    @property
    def date_value(self):
        return f"{self.date[0]}:{self.date[1]}" if self.date else ""

    @property
    def date_text(self):
        return date_text(self.date)


@dataclass
class Sheet:
    selected: list
    candidates: list
    sampled: bool = False
    event_type_id: int | None = None
    existing: list = field(default_factory=list)
    suggested: list = field(default_factory=list)
    date: tuple | None = None
    date_checked: bool = False
    location: object = None
    location_checked: bool = False

    @property
    def photo(self):
        """The photo candidates are compared with (the first selected one)."""
        return self.selected[0].photo

    @property
    def all_candidates_checked(self):
        return all(item.checked for item in self.candidates)

    @property
    def checked_count(self):
        return sum(1 for item in [*self.selected, *self.candidates] if item.checked)

    @property
    def date_value(self):
        return f"{self.date[0]}:{self.date[1]}" if self.date else ""

    @property
    def date_text(self):
        return date_text(self.date)

    @property
    def without_date(self):
        return sum(
            1 for i in [*self.selected, *self.candidates] if i.checked and not i.photo.date_value
        )

    @property
    def without_location(self):
        return sum(
            1 for i in [*self.selected, *self.candidates] if i.checked and not i.photo.location_id
        )


def _date_of(photo):
    """(precision, year) as the sheet proposes it: «decade» or «year»."""
    if not photo.date_value:
        return None
    year = photo.date_value.year
    if photo.date_precision == Photo.DatePrecision.DECADE:
        return (Photo.DatePrecision.DECADE, year // 10 * 10)
    return (Photo.DatePrecision.YEAR, year)


def date_text(date):
    if not date:
        return ""
    precision, year = date
    if precision == Photo.DatePrecision.DECADE:
        return _("década de %(decade)s") % {"decade": year // 10 * 10}
    return str(year)


def sample(items, size=SAMPLE_SIZE):
    """At most `size` items spread across the list (first and last included)."""
    items = list(items)
    if len(items) <= size:
        return items
    step = (len(items) - 1) / (size - 1)
    return [items[round(i * step)] for i in range(size)]


def _key(event_type_id, description):
    return f"{event_type_id}:{event_key(description)}"


def _specific_keys(photo_ids):
    """{photo pk: [«type pk:key»]} of the accepted specific events."""
    found = defaultdict(list)
    rows = PhotoEvent.objects.filter(photo_id__in=list(photo_ids)).select_related("event_type")
    for event in rows:
        if photo_events.is_specific(event.event_type, event.description):
            found[event.photo_id].append(_key(event.event_type_id, event.description))
    return found


@dataclass
class _Found:
    candidate: ps.Candidate
    score: float
    strong: bool = False
    same_scan: bool = False
    same_scene: bool = False
    seeds: set = field(default_factory=set)


def _candidates(seeds, selected_ids, selected_keys, index, user):
    """Union of same_moment of each seed, best score kept, without the selected photos and
    those with a specific event none of the selected photos has."""
    found = {}
    for seed in seeds:
        for candidate in ps.same_moment(seed, index, user):
            if candidate.photo_id in selected_ids:
                continue
            item = found.get(candidate.photo_id)
            if item is None:
                item = found[candidate.photo_id] = _Found(candidate, candidate.score)
            elif candidate.score > item.score:
                item.candidate, item.score = candidate, candidate.score
            item.strong |= candidate.strong
            item.same_scan |= candidate.same_scan
            item.same_scene |= candidate.score >= ps.VISUAL_FULL
            item.seeds.add(seed.pk)
    kept = []
    for item in found.values():
        keys = {_key(t.pk, d) for t, d in item.candidate.events if photo_events.is_specific(t, d)}
        if keys - selected_keys:
            continue
        kept.append(item)
    kept.sort(key=lambda item: (-item.score, item.candidate.photo_id))
    return kept[:SELECTION_EVENT_SUGGESTIONS]


def _people(photo_ids, user):
    """({photo pk: {person pk: [clothing vectors]}}, {person pk: name}) without vetoed ones."""
    hidden = vetoes.vetoed_ids(user)
    people = defaultdict(lambda: defaultdict(list))
    rows = Face.objects.filter(
        status=Face.Status.ACTIVE, person__isnull=False, photo_id__in=list(photo_ids)
    ).values_list("photo_id", "person_id", "clothing_embedding")
    for photo_id, person_id, blob in rows:
        if person_id in hidden:
            continue
        vectors = people[photo_id][person_id]
        if blob:
            vectors.append(np.frombuffer(bytes(blob), dtype=np.float16).astype(np.float32))
    ids = {pk for persons in people.values() for pk in persons}
    names = {person.pk: str(person) for person in Person.objects.filter(pk__in=ids)}
    return people, names


def _reason(item, people, names):
    mine = people.get(item.candidate.photo_id, {})
    shared, same_clothes = [], False
    for seed in item.seeds:
        for person, vectors in people.get(seed, {}).items():
            if person not in mine:
                continue
            if person not in shared:
                shared.append(person)
            if not same_clothes:
                same_clothes = any(
                    float(a @ b) >= ps.MOMENT_CLOTHING for a in mine[person] for b in vectors
                )
    shared.sort(key=lambda pk: names.get(pk, "").casefold())
    return ps.moment_reason(
        item.same_scan,
        item.same_scene,
        [names[pk] for pk in shared if pk in names],
        same_clothes,
    )


def _suggested_type(suggestions):
    """The type the selection's event suggestions point to (without protagonists)."""
    for suggestion in suggestions:
        event_type = suggestion.event_type
        if not event_type.subjects and not event_type.is_catch_all:
            return event_type.pk
    return None


def _most_common(values):
    counts = Counter(v for v in values if v is not None)
    return counts.most_common(1)[0][0] if counts else None


def _agreed(values):
    """The value when all the given ones are the same (None when there are none)."""
    values = {v for v in values if v is not None}
    return values.pop() if len(values) == 1 else None


def existing_events():
    """Every specific event (types without protagonists), newest first, with its date and
    place when its photos agree."""
    rows, _types = events_service.collect()
    rows = [
        row
        for row in rows
        if photo_events.is_specific(row.event_type, row.description) and not row.event_type.subjects
    ]
    dates, places = defaultdict(list), defaultdict(list)
    photos = PhotoEvent.objects.filter(
        photo__discarded=False, photo__scan__reviewed=True
    ).values_list(
        "event_type_id",
        "description_key",
        "photo__date_precision",
        "photo__date_value",
        "photo__location_id",
    )
    for type_id, key, precision, value, location_id in photos:
        if value:
            year = value.year
            dates[(type_id, key)].append(
                (Photo.DatePrecision.DECADE, year // 10 * 10)
                if precision == Photo.DatePrecision.DECADE
                else (Photo.DatePrecision.YEAR, year)
            )
        places[(type_id, key)].append(location_id)
    agreed = {k: _agreed(v) for k, v in places.items()}
    locations = Location.objects.in_bulk({pk for pk in agreed.values() if pk})
    found = []
    for row in rows:
        pair = (row.event_type.pk, event_key(row.description))
        found.append(
            ExistingEvent(
                row=row,
                key=_key(*pair),
                date=_agreed(dates.get(pair, [])),
                location=locations.get(agreed.get(pair)),
            )
        )
    return found


def build(photos, user):
    """The sheet for the selected `photos` (visible, in the selection's order)."""
    index = ps.SceneIndex()
    selected_ids = {photo.pk for photo in photos}
    seeds = sample(photos)
    keys = _specific_keys(selected_ids)
    selected_keys = {key for found in keys.values() for key in found}
    found = _candidates(seeds, selected_ids, selected_keys, index, user)
    people, names = _people(selected_ids | {item.candidate.photo_id for item in found}, user)
    candidate_keys = _specific_keys(item.candidate.photo_id for item in found)
    selected = [SheetPhoto(photo=photo, event_keys=keys.get(photo.pk, [])) for photo in photos]
    candidates = [
        SheetPhoto(
            photo=item.candidate.photo,
            checked=item.strong,
            score=item.score,
            strong=item.strong,
            reason=_reason(item, people, names),
            event_keys=candidate_keys.get(item.candidate.photo_id, []),
        )
        for item in found
    ]
    sheet = Sheet(
        selected=selected,
        candidates=candidates,
        sampled=len(photos) > SAMPLE_SIZE,
    )
    # Event suggestions of the whole selection (as batch tagging): the type to start with,
    # and the events of similar photos that are not candidates (another scan's photos of an
    # event already there: those candidates are left out above).
    suggestions = ps.suggestions_for_selection(photos, index, limit=SUGGESTED_EVENTS)[ps.EVENT]
    sheet.event_type_id = _suggested_type(suggestions)
    ticked = [item for item in [*selected, *candidates] if item.checked]
    dates = [item.date for item in ticked if item.date]
    if dates:
        sheet.date = _most_common(dates)
        sheet.date_checked = len(set(dates)) == 1
    places = [item.photo.location for item in ticked if item.photo.location_id]
    if places:
        sheet.location = _most_common(places)
        sheet.location_checked = len({p.pk for p in places}) == 1
    sheet.existing = existing_events()
    counts = Counter(key for item in [*selected, *candidates] for key in item.event_keys)
    keys = [key for key, _n in counts.most_common()]
    keys += [
        _key(s.event_type.pk, s.description)
        for s in suggestions
        if photo_events.is_specific(s.event_type, s.description)
    ]
    by_key = {event.key: event for event in sheet.existing}
    sheet.suggested = [by_key[key] for key in dict.fromkeys(keys) if key in by_key][
        :SUGGESTED_EVENTS
    ]
    return sheet


def location_names(sheet):
    """{pk: name} of the places the sheet can propose (for the live date/place line)."""
    places = {item.photo.location for item in [*sheet.selected, *sheet.candidates]}
    places |= {event.location for event in sheet.existing}
    return {str(place.pk): place.name for place in places if place is not None}
