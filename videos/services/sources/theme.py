"""An event type over the years, by chapters (docs/spec/videos.md, 4.3, 4.4 and 6.4).

Theme: every dated photo whose accepted event is of one type («Navidad»).
Person + theme: the same, only with photos where the person's face is accepted; the
Ken Burns movement then ends on that face.

Chapters are a year («1985») or, for photos dated by decade, a decade («1970s»). The
job stores these language-neutral keys; titles are made when shown or rendered.
"""

from collections import Counter
from dataclasses import dataclass, field

import numpy as np
from django.conf import settings
from django.db.models import Count, Q
from django.utils.translation import gettext as _

from catalog.models import Face, Photo
from videos.services import engine, photos
from videos.services.sources.event import in_order
from videos.services.sources.person import decade_label
from videos.services.styles import ken_burns

NO_DATE = "no_date"
DUPLICATES = "duplicates"
TOO_MANY_CHAPTERS = "too_many_chapters"


def chapter_key(photo):
    """("1985" | "1970s", sort key) of a dated photo; a decade comes before its years."""
    if photo.date_precision == Photo.DatePrecision.DECADE:
        return f"{photo.decade}s", (photo.decade, 0)
    year = photo.date_value.year
    return str(year), (year, 1)


def chapter_title(key, type_name):
    """«Navidad 1985» or «Navidad · años 70», in the active language."""
    if key.endswith("s"):
        return _("%(type)s · %(decade)s") % {
            "type": type_name,
            "decade": decade_label(int(key[:-1])),
        }
    return f"{type_name} {key}"


@dataclass
class Chapter:
    key: str
    photos: list  # every usable photo of the chapter, in video order
    chosen: set  # pks used by default

    @property
    def year(self):
        return int(self.key.rstrip("s"))


@dataclass
class ThemeSelection:
    event_type: object
    person: object
    title: str
    chapters: list
    focus: dict = field(default_factory=dict)  # photo pk → face pk of the person
    discarded: Counter = field(default_factory=Counter)

    @property
    def min_chapters(self):
        return settings.VIDEO_THEME_MIN_YEARS

    @property
    def max_photos(self):
        return min(
            settings.VIDEO_MAX_FRAMES,
            ken_burns.max_photos(len(self.chapters), settings.VIDEO_MAX_DURATION_SECONDS),
        )

    @property
    def enough(self):
        return len(self.chapters) >= self.min_chapters

    @property
    def chosen_count(self):
        return sum(len(chapter.chosen) for chapter in self.chapters)

    @property
    def photo_count(self):
        return sum(len(chapter.photos) for chapter in self.chapters)

    def titled_chapters(self):
        """[(title, chapter)] for the form, in the active language."""
        name = str(self.event_type)
        return [(chapter_title(chapter.key, name), chapter) for chapter in self.chapters]

    def items(self, picks=None):
        """Items by chapter; picks: pks ticked in the form (None = the default choice).

        A chapter left without photos disappears.
        """
        items = []
        for chapter in self.chapters:
            wanted = chapter.chosen if picks is None else picks
            for photo in chapter.photos:
                if photo.pk in wanted:
                    focus = self.focus.get(photo.pk)
                    items.append(photos.photo_item(photo, chapter=chapter.key, focus=focus))
        return items

    def selection(self, picks=None):
        items = self.items(picks)
        years = [item.year for item in items if item.year]
        return engine.Selection(
            title=self.title,
            items=items,
            year_from=min(years, default=None),
            year_to=max(years, default=None),
        )

    def chapter_count(self, picks=None):
        return len({item.chapter for item in self.items(picks)})

    def fingerprint(self):
        """Every usable photo with its chapter: new photos or changed dates change it."""
        return engine.fingerprint(
            [
                {"photo": photo.pk, "chapter": chapter.key}
                for chapter in self.chapters
                for photo in chapter.photos
            ]
        )


def _spread(chapters, limit):
    """At most `limit` chapters, evenly spread (by position) over all of them."""
    if len(chapters) <= limit:
        return chapters
    indexes = sorted({round(i) for i in np.linspace(0, len(chapters) - 1, limit)})
    return [chapters[i] for i in indexes]


def select(event_type, person=None):
    typed = Photo.objects.visible().filter(event_type=event_type)
    person_faces = {}
    if person is not None:
        faces = Face.objects.filter(
            person=person, status=Face.Status.ACTIVE, photo__event_type=event_type
        ).order_by("-h", "pk")
        for photo_id, face_id in faces.values_list("photo_id", "pk"):
            person_faces.setdefault(photo_id, face_id)  # the biggest face of the person
        typed = typed.filter(pk__in=list(person_faces))

    discarded = Counter()
    undated = typed.filter(Q(date_value__isnull=True) | Q(date_precision="")).count()
    if undated:
        discarded[NO_DATE] = undated
    rows = list(
        typed.exclude(date_value__isnull=True)
        .exclude(date_precision="")
        .select_related("scan")
        .annotate(
            identified_faces=Count(
                "faces",
                filter=Q(faces__status=Face.Status.ACTIVE, faces__person__isnull=False),
            )
        )
    )
    scores = photos.score(rows)
    kept, duplicates = photos.without_duplicates(rows, scores)
    if duplicates:
        discarded[DUPLICATES] = len(duplicates)

    groups, order = {}, {}
    for photo in kept:
        key, sort_key = chapter_key(photo)
        groups.setdefault(key, []).append(photo)
        order[key] = sort_key
    keys = sorted(groups, key=lambda k: order[k])
    kept_keys = _spread(keys, settings.VIDEO_THEME_MAX_CHAPTERS)
    if len(kept_keys) < len(keys):
        discarded[TOO_MANY_CHAPTERS] = sum(len(groups[k]) for k in keys if k not in kept_keys)

    count = max(1, len(kept_keys))
    budget = min(
        settings.VIDEO_MAX_FRAMES,
        ken_burns.max_photos(len(kept_keys), settings.VIDEO_MAX_DURATION_SECONDS),
    )
    per_chapter = max(
        settings.VIDEO_THEME_MIN_PER_CHAPTER,
        min(settings.VIDEO_THEME_MAX_PER_CHAPTER, budget // count),
    )
    chapters = []
    for key in kept_keys:
        ordered = in_order(groups[key])
        chosen = photos.pick_varied(ordered, scores, per_chapter)
        chapters.append(Chapter(key, ordered, {photo.pk for photo in chosen}))

    title = event_type.name if person is None else f"{person.shown_name} · {event_type.name}"
    return ThemeSelection(
        event_type=event_type,
        person=person,
        title=title,
        chapters=chapters,
        focus=person_faces,
        discarded=discarded,
    )


class ThemeSource:
    def select(self, event_type, person=None):
        return select(event_type, person).selection()


engine.register_source("event_type", ThemeSource())
engine.register_source("person_event_type", ThemeSource())
