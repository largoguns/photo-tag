"""The «Eventos» screen: every event and event type with photos (docs/spec/events.md).

An event is an accepted event type plus a non-empty accepted description, compared
without case or surrounding spaces («Boda» + «Boda de Luis y Ana»); there is no Event
entity: each photo has its own (PhotoEvent), and a photo with two events counts in both
(docs/spec/multiple-events.md). Grouping is done in Python over one query: a family album
has a few thousand photos at most, and SQLite and PostgreSQL disagree on accent-insensitive
matching.
"""

from collections import Counter
from dataclasses import dataclass, field

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models.functions import Trim
from django.urls import reverse
from django.utils.http import urlencode
from django.utils.translation import gettext as _

from accounts.services import audit
from catalog.models import EventType, Face, PhotoEvent, Proposal, event_key
from catalog.services import display, photo_events, vetoes
from catalog.services.names import matches


@dataclass
class EventRow:
    event_type: EventType
    description: str
    photo_count: int = 0
    year_from: int | None = None
    year_to: int | None = None
    cover: dict | None = None  # pk and what display.url needs of the cover photo
    has_video: bool = False
    _titles: Counter = field(default_factory=Counter, repr=False)
    _dates: list = field(default_factory=list, repr=False)  # (precision, date) of its photos

    @property
    def url(self):
        base = reverse("event_detail", args=[self.event_type.pk])
        return f"{base}?{urlencode({'d': self.description})}"

    @property
    def key(self):
        return event_key(self.description)

    @property
    def span(self):
        """(first, last) year (photo_events.year_span), None without dated photos."""
        return photo_events.year_span(self._dates)

    @property
    def years(self):
        """«1992», «1991–1992» or ""."""
        if self.span is None:
            return ""
        first, last = self.span
        return str(first) if first == last else f"{first}–{last}"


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


_key = event_key


def _photos(event_type=None, user=None):
    """One row per accepted event of a visible photo (of one type; without the photos where
    someone `user` vetoed appears)."""
    rows = PhotoEvent.objects.filter(photo__discarded=False, photo__scan__reviewed=True)
    if event_type is not None:
        rows = rows.filter(event_type=event_type)
    vetoed = vetoes.vetoed_ids(user)
    if vetoed:
        rows = rows.exclude(
            photo_id__in=Face.objects.filter(
                person_id__in=vetoed, status=Face.Status.ACTIVE
            ).values("photo_id")
        )
    return rows.values_list(
        "photo_id",
        "event_type_id",
        "description",
        "photo__date_value",
        "photo__sharpness",
        "photo__ph_color",
        "photo__date_precision",
        *(f"photo__{name}" for name in display.FIELDS),
    ).order_by("photo_id", "pk")


def _better_cover(current, sharpness, pk, shown, color=""):
    """The sharpest photo is the cover (the first one when sharpness is unknown). `shown`:
    its columns of display.FIELDS, for the URL of its image."""
    candidate = {
        "pk": pk,
        **dict(zip(display.FIELDS, shown, strict=True)),
        "ph_color": color,
        "sharpness": sharpness or -1.0,
    }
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


def collect(event_type=None, user=None):
    """(events, types) with photos, newest first; only those of `event_type` when given, and
    without the photos `user` has vetoed."""
    types = EventType.objects.in_bulk()
    events, by_type, counted = {}, {}, set()
    for pk, type_id, description, date, sharpness, color, precision, *shown in _photos(
        event_type, user
    ):
        type_row = by_type.setdefault(type_id, TypeRow(types[type_id]))
        if (type_id, pk) not in counted:  # two birthdays in one photo: one photo of the type
            counted.add((type_id, pk))
            type_row.photo_count += 1
            _years(type_row, date)
            type_row.cover = _better_cover(type_row.cover, sharpness, pk, shown, color)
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
        row._dates.append((precision, date))
        row.cover = _better_cover(row.cover, sharpness, pk, shown, color)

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


def frame_covers(rows, user):
    """Add the faces' focal point («42% 18%») to the cover of each row shown, in one query
    (catalog/services/focal.py)."""
    from catalog.services import focal

    covered = [row for row in rows if row.cover]
    points = focal.focal_points({row.cover["pk"] for row in covered}, user)
    for row in covered:
        row.cover["focal"] = focal.css(points[row.cover["pk"]])


def screen(query="", event_type=None):
    """(events, types) for the «Eventos» screen, in one pass over the photos."""
    events, types = collect()
    return filter_events(events, query, event_type), filter_types(types, query)


# ---------------------------------------------------------------------------
# Renaming an event (administrators)
# ---------------------------------------------------------------------------


@dataclass
class Renamed:
    event_type: EventType
    description: str
    photos: int  # photos of the event that now have the new name
    merged: int = 0  # other photos that already had the new name (that event, now joined)
    skipped: int = 0  # photos where the new name does not fit (another event of that type)

    @property
    def url(self):
        base = reverse("event_detail", args=[self.event_type.pk])
        return f"{base}?{urlencode({'d': self.description})}"


def move_videos(event_type, description, new_type, new_description):
    """The videos of an event follow it to its new name. Returns how many."""
    from videos.models import VideoJob

    return (
        VideoJob.objects.filter(source_type=VideoJob.SourceType.EVENT, event_type=event_type)
        .alias(description_key=Trim("event_description"))
        .filter(description_key__iexact=description.strip())
        .update(event_type=new_type, event_description=new_description)
    )


def rename(user, event_type, description, new_type, new_description, new_persons=None):
    """Give every photo of an event another type and description (docs/spec/events.md).

    Only that event of each photo changes, the photo's other events stay
    (docs/spec/multiple-events.md). Each photo gets a proposal decided by the
    administrator, so the change is accepted at once.
    The event's videos move with it. A photo that already had the new name keeps that
    event (and its protagonists) and loses the old one: both become one (`merged`).
    A type with protagonists takes them in `new_persons` and makes the name from them.
    """
    from catalog.services import event_people, voting

    if not user.is_catalog_admin:
        raise PermissionDenied
    new_description = " ".join((new_description or "").split())[:255]
    new_persons = [person.resolved() for person in new_persons or []]
    if event_people.needs_persons(new_type):
        event_people.check(new_type, new_persons)
        new_description = event_people.describe(new_type, new_persons)
    if not new_description:
        raise ValidationError(_("Escribe el nombre del evento."))
    old_events = list(
        PhotoEvent.objects.filter(
            photo__discarded=False,
            photo__scan__reviewed=True,
            event_type=event_type,
            description_key=_key(description),
        ).select_related("photo")
    )
    if not old_events or not _key(description):
        raise ValidationError(_("Este evento ya no tiene fotos."))
    same_event = (new_type.pk, _key(new_description)) == (event_type.pk, _key(description))
    merged = (
        0
        if same_event
        else PhotoEvent.objects.filter(
            photo__discarded=False,
            photo__scan__reviewed=True,
            event_type=new_type,
            description_key=_key(new_description),
        )
        .exclude(photo_id__in=[old.photo_id for old in old_events])
        .count()
    )
    changed = skipped = 0
    for old in old_events:
        twin = (
            PhotoEvent.objects.filter(
                photo_id=old.photo_id, event_type=new_type, description_key=_key(new_description)
            )
            .exclude(pk=old.pk)
            .exists()
        )
        try:
            if twin:
                voting.create_proposal(
                    user,
                    old.photo,
                    Proposal.Kind.EVENT,
                    event_action=Proposal.EventAction.REMOVE,
                    target_event=old,
                )
            else:
                voting.create_proposal(
                    user,
                    old.photo,
                    Proposal.Kind.EVENT,
                    event_type=new_type,
                    event_persons=new_persons,
                    event_action=Proposal.EventAction.REPLACE,
                    target_event=old,
                    value={"description": new_description},
                )
            changed += 1
        except ValidationError:
            skipped += 1  # the same name, or another event of that type in the photo
    moved = move_videos(event_type, description, new_type, new_description)
    audit.log(
        user,
        "event.rename",
        None,
        old_type=event_type.pk,
        old=description.strip(),
        new_type=new_type.pk,
        new=new_description,
        photos=changed,
        merged=merged,
        skipped=skipped,
        videos=moved,
    )
    return Renamed(new_type, new_description, changed, merged, skipped)
