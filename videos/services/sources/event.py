"""Photos of one event (docs/spec/videos.md, 4.2).

An event is the accepted event type plus the accepted free description of its photos
(«Boda» + «Boda de Luis y Ana»); there is no Event entity (docs/spec/videos.md, section 18).
A photo with several events (PhotoEvent) is in the video of each one.
"""

from collections import Counter
from dataclasses import dataclass, field

from django.conf import settings
from django.db.models import Count, Q
from django.utils.translation import gettext as _

from catalog.models import Face, Photo, PhotoEvent, event_key
from videos.services import engine, photos
from videos.services.styles import ken_burns


def most_photos(manual):
    """By hand: as many as fit in the maximum length at 2 s each; else VIDEO_MAX_FRAMES."""
    if manual:
        return ken_burns.max_photos(
            0, settings.VIDEO_MAX_DURATION_SECONDS, ken_burns.FAST_HOLD_SECONDS
        )
    return settings.VIDEO_MAX_FRAMES


def event_photos(event_type, description):
    """Visible photos with this accepted event: type and description (any case)."""
    if not event_key(description):
        return Photo.objects.none()
    return Photo.objects.visible().with_event(event_type, description)


def in_order(rows):
    """By date when every photo has a distinct-enough exact date, else in album order."""
    album = sorted(rows, key=lambda p: (p.scan.processed_at, p.scan_id, p.index, p.pk))
    exact = all(p.date_precision == Photo.DatePrecision.EXACT and p.date_value for p in rows)
    if exact and len({p.date_value for p in rows}) > 1:
        position = {p.pk: index for index, p in enumerate(album)}
        return sorted(rows, key=lambda p: (p.date_value, position[p.pk]))
    return album


@dataclass
class EventSelection:
    event_type: object
    title: str
    photos: list  # every usable photo (duplicates removed), in video order
    chosen: set  # pks used by default
    duplicates: list = field(default_factory=list)
    scores: dict = field(default_factory=dict)
    manual: bool = False

    @property
    def min_photos(self):
        return settings.VIDEO_MANUAL_MIN_PHOTOS if self.manual else settings.VIDEO_EVENT_MIN_PHOTOS

    @property
    def max_photos(self):
        return most_photos(self.manual)

    def problem(self, picks=None):
        """Why the photos picked cannot make a video (a message), or None."""
        count = len(self.items(picks))
        if count < self.min_photos:
            return _("Hacen falta al menos %(min)d fotos del evento (hay %(count)d elegidas).") % {
                "min": self.min_photos,
                "count": count,
            }
        if count > self.max_photos:
            return _("Como máximo caben %(max)d fotos (hay %(count)d elegidas).") % {
                "max": self.max_photos,
                "count": count,
            }
        return None

    def pace(self, picks=None):
        """Seconds per photo for the photos picked (3 s, or down to 2 s so they fit)."""
        return ken_burns.pace(len(self.items(picks)), 0, settings.VIDEO_MAX_DURATION_SECONDS)

    @property
    def enough(self):
        return len(self.photos) >= self.min_photos

    @property
    def years(self):
        return sorted({item.year for item in self.items(all_photos=True) if item.year})

    def items(self, picks=None, all_photos=False):
        """Items in video order; picks: pks chosen in the form (None = the default)."""
        wanted = None if all_photos else set(picks) if picks is not None else self.chosen
        return [
            photos.photo_item(photo)
            for photo in self.photos
            if wanted is None or photo.pk in wanted
        ]

    def selection(self, picks=None):
        items = self.items(picks)
        years = [item.year for item in items if item.year]
        return engine.Selection(
            title=self.title,
            items=items,
            year_from=min(years, default=None),
            year_to=max(years, default=None),
        )

    def fingerprint(self, versions=True):
        """Every photo of the event (duplicates too): changes when the event changes, or
        the version of a photo that the video shows."""
        everything = sorted([*self.photos, *self.duplicates], key=lambda photo: photo.pk)
        return engine.fingerprint(
            [engine.with_stamp({"photo": photo.pk}, photo, versions) for photo in everything]
        )


def select(event_type, description, manual=False):
    """The event's photos; manual: a video made by hand (2 photos minimum, up to ~100)."""
    rows = list(
        event_photos(event_type, description)
        .select_related("scan")
        .annotate(
            identified_faces=Count(
                "faces",
                filter=Q(faces__status=Face.Status.ACTIVE, faces__person__isnull=False),
            )
        )
    )
    titles = Counter(
        text.strip()
        for text in PhotoEvent.objects.filter(
            photo__in=rows, event_type=event_type, description_key=event_key(description)
        ).values_list("description", flat=True)
    )
    title = titles.most_common(1)[0][0] if titles else (description or "").strip()
    ordered = in_order(rows)
    scores = photos.score(ordered)
    kept, duplicates = photos.without_duplicates(ordered, scores)
    chosen = photos.best_in_order(kept, scores, most_photos(manual))
    return EventSelection(
        event_type=event_type,
        title=title,
        photos=kept,
        chosen={photo.pk for photo in chosen},
        duplicates=duplicates,
        scores=scores,
        manual=manual,
    )


class EventSource:
    def select(self, event_type, description, manual=False):
        return select(event_type, description, manual).selection()


engine.register_source("event", EventSource())
