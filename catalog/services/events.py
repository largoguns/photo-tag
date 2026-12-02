"""The «Eventos» screen: every event and event type with photos (docs/spec/events.md).

An event is an accepted event type plus a non-empty accepted description, compared
without case or surrounding spaces («Boda» + «Boda de Luis y Ana»); there is no Event
entity. Grouping is done in Python over one query: a family album has a few thousand
photos at most, and SQLite and PostgreSQL disagree on accent-insensitive matching.
"""

from collections import Counter
from dataclasses import dataclass, field

from django.urls import reverse
from django.utils.http import urlencode

from catalog.models import EventType, Photo
from catalog.services.names import matches


@dataclass
class EventRow:
    event_type: EventType
    description: str
    photo_count: int = 0
    year_from: int | None = None
    year_to: int | None = None
    cover: dict | None = None  # pk and image_version of the cover photo
    has_video: bool = False
    _titles: Counter = field(default_factory=Counter, repr=False)

    @property
    def url(self):
        base = reverse("event_detail", args=[self.event_type.pk])
        return f"{base}?{urlencode({'d': self.description})}"


@dataclass
class TypeRow:
    event_type: EventType
    photo_count: int = 0
    event_count: int = 0
    year_from: int | None = None
    year_to: int | None = None
    cover: dict | None = None
    has_video: bool = False

    @property
    def url(self):
        return reverse("event_type_detail", args=[self.event_type.pk])


def _key(description):
    return (description or "").strip().casefold()


def _photos():
    return (
        Photo.objects.visible()
        .exclude(event_type__isnull=True)
        .values_list(
            "pk", "event_type_id", "event_description", "date_value", "sharpness", "image_version"
        )
        .order_by("pk")
    )


def _better_cover(current, sharpness, pk, version):
    """The sharpest photo is the cover (the first one when sharpness is unknown)."""
    candidate = {"pk": pk, "image_version": version, "sharpness": sharpness or -1.0}
    if current is None or candidate["sharpness"] > current["sharpness"]:
        return candidate
    return current


def _years(row, date):
    if date:
        row.year_from = min(row.year_from or date.year, date.year)
        row.year_to = max(row.year_to or date.year, date.year)


def _videos():
    """(events with a finished video, event types with a finished video)."""
    from videos.models import VideoJob

    done = VideoJob.objects.filter(status=VideoJob.Status.DONE)
    events = {
        (type_id, _key(description))
        for type_id, description in done.filter(source_type=VideoJob.SourceType.EVENT).values_list(
            "event_type_id", "event_description"
        )
    }
    theme_kinds = (VideoJob.SourceType.EVENT_TYPE, VideoJob.SourceType.PERSON_EVENT_TYPE)
    types = set(done.filter(source_type__in=theme_kinds).values_list("event_type_id", flat=True))
    return events, types


def _newest_first(rows, name):
    rows.sort(key=lambda row: name(row).casefold())
    rows.sort(key=lambda row: row.year_to is None)  # undated at the end (stable sorts)
    rows.sort(key=lambda row: -(row.year_to or 0))
    return rows


def collect():
    """(events, types) with photos, newest first."""
    types = EventType.objects.in_bulk()
    events, by_type = {}, {}
    for pk, type_id, description, date, sharpness, version in _photos():
        type_row = by_type.setdefault(type_id, TypeRow(types[type_id]))
        type_row.photo_count += 1
        _years(type_row, date)
        type_row.cover = _better_cover(type_row.cover, sharpness, pk, version)
        key = _key(description)
        if not key:
            continue
        row = events.get((type_id, key))
        if row is None:
            row = events[(type_id, key)] = EventRow(types[type_id], description.strip())
            type_row.event_count += 1
        row.photo_count += 1
        row._titles[description.strip()] += 1
        _years(row, date)
        row.cover = _better_cover(row.cover, sharpness, pk, version)

    with_video, types_with_video = _videos()
    for (type_id, key), row in events.items():
        row.description = row._titles.most_common(1)[0][0]  # as most photos write it
        row.has_video = (type_id, key) in with_video
    for type_id, row in by_type.items():
        row.has_video = type_id in types_with_video
    event_rows = _newest_first(list(events.values()), lambda row: row.description)
    type_rows = sorted(by_type.values(), key=lambda row: (-row.photo_count, str(row.event_type)))
    return event_rows, type_rows


def filter_events(rows, query="", event_type=None):
    """Events of one type (or all) matching a loose search (accents and case ignored)."""
    if event_type is not None:
        rows = [row for row in rows if row.event_type.pk == event_type.pk]
    if query.strip():
        rows = [
            row
            for row in rows
            if matches(query, row.description, row.event_type.name, row.event_type.name_en)
        ]
    return rows


def filter_types(rows, query=""):
    if query.strip():
        rows = [row for row in rows if matches(query, row.event_type.name, row.event_type.name_en)]
    return rows


def screen(query="", event_type=None):
    """(events, types) for the «Eventos» screen, in one pass over the photos."""
    events, types = collect()
    return filter_events(events, query, event_type), filter_types(types, query)
