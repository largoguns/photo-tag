"""Existing events to choose from in the description box of the event forms: the specific
events of a type, so a photo joins one instead of creating a near-duplicate.

First the ones suggested for the photo (its event suggestions and the events of the photos of
its same moment), then those of the photo's year, then the rest, newest first. Photos where
someone the user vetoed appears neither count nor show.
"""

from dataclasses import dataclass

from django.utils.translation import gettext as _

from catalog.models import Photo, event_key
from catalog.services import events, photo_events
from catalog.services import photo_suggestions as ps

MAX_SUGGESTED = 3
SUGGESTION_POOL = 50  # suggestions of any type looked at to find those of the chosen one


@dataclass
class Option:
    """An existing event in the list."""

    row: events.EventRow
    suggested: bool = False
    year_warning: str = ""  # «Este evento es de 1992 y la foto es de 1985»


def _suggested_keys(photo, event_type):
    """Keys of this type's specific events the photo's suggestions and its same moment point
    to, best first; without the events the photo already has."""
    index = ps.SceneIndex()
    # As if it had nothing accepted: «Vacaciones» alone must not hide «Vacaciones — Conil».
    found = ps.suggestions_for_photo(photo, index, limit=SUGGESTION_POOL, hide_accepted=True)
    pairs = [(s.event_type, s.description) for s in found[ps.EVENT]]
    for candidate in ps.same_moment(photo, index, other_events=True):
        pairs += candidate.events
    own = {
        event.description_key
        for event in photo_events.events_of(photo)
        if event.event_type_id == event_type.pk
    }
    keys = (event_key(description) for found_type, description in pairs if found_type == event_type)
    return [key for key in dict.fromkeys(keys) if key and key not in own]


def _overlap(a, b):
    return a is not None and b is not None and a[0] <= b[1] and b[0] <= a[1]


def _year_warning(row, photo):
    """The photo has a year and the event's years do not include it."""
    if photo is None or not photo.date_value or row.span is None:
        return ""
    if photo.date_precision == Photo.DatePrecision.DECADE:
        return ""
    year = photo.date_value.year
    if row.span[0] <= year <= row.span[1]:
        return ""
    return _("Este evento es de %(event_years)s y la foto es de %(photo_year)s") % {
        "event_years": row.years,
        "photo_year": year,
    }


def options(event_type, user, photo=None):
    """The specific events of `event_type`, in the order they are offered for `photo`."""
    # Types with protagonists name their events after them: there is no description box.
    if event_type.is_catch_all or event_type.subjects:
        return []
    rows, _types = events.collect(event_type, user)
    if not rows:
        return []
    suggested = []
    if photo is not None:
        by_key = {row.key: row for row in rows}
        keys = [key for key in _suggested_keys(photo, event_type) if key in by_key]
        suggested = [by_key[key] for key in keys[:MAX_SUGGESTED]]
        span = photo_events.year_span([(photo.date_precision, photo.date_value)])
        rows.sort(key=lambda row: not _overlap(row.span, span))  # stable: newest first
    chosen = {row.key for row in suggested}
    return [
        Option(row, suggested=row.key in chosen, year_warning=_year_warning(row, photo))
        for row in [*suggested, *(row for row in rows if row.key not in chosen)]
    ]
