"""Photos over the years, by chapters (docs/spec/videos.md, 4.3, 4.4, 4.6 and 6.4).

Theme: every photo whose accepted event is of one type («Navidad»).
Person + theme: the same, only with photos where the person's face is accepted; the
Ken Burns movement then ends on that face.
«Todas sus fotos»: every photo where the person's face is accepted, of any event or none.

Chapters are a year («1985») or, for photos dated by decade, a decade («1970s»). The
job stores these language-neutral keys; titles are made when shown or rendered.

Videos made by hand also use undated photos, in a last chapter «Sin fecha» (key
`undated`), and only need two photos; automatic ones keep to dated photos and
VIDEO_THEME_MIN_YEARS years.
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
UNDATED = "undated"  # chapter of the photos without an accepted date (manual videos)


def chapter_key(photo):
    """("1985" | "1970s", sort key) of a dated photo; a decade comes before its years."""
    if photo.date_precision == Photo.DatePrecision.DECADE:
        return f"{photo.decade}s", (photo.decade, 0)
    year = photo.date_value.year
    return str(year), (year, 1)


def chapter_title(key, type_name=""):
    """«Navidad 1985», «Navidad · años 70» or «Navidad · Sin fecha», in the active language.

    Without a type name (all the photos of a person): «1985», «años 70» or «Sin fecha».
    """
    if key == UNDATED:
        when = _("Sin fecha")
    elif key.endswith("s"):
        when = decade_label(int(key[:-1]))
    else:
        return f"{type_name} {key}".strip()
    if not type_name:
        return when
    return _("%(type)s · %(decade)s") % {"type": type_name, "decade": when}


@dataclass
class Chapter:
    key: str
    photos: list  # every usable photo of the chapter, in video order
    chosen: set  # pks used by default


def most_photos(chapters, manual):
    """Photos that fit with `chapters` chapter cards.

    By hand: as many as fit in the maximum length at 2 s each. Automatic: 3 s each and
    never more than VIDEO_MAX_FRAMES.
    """
    limit = settings.VIDEO_MAX_DURATION_SECONDS
    if manual:
        return ken_burns.max_photos(chapters, limit, ken_burns.FAST_HOLD_SECONDS)
    return min(settings.VIDEO_MAX_FRAMES, ken_burns.max_photos(chapters, limit))


@dataclass
class ThemeSelection:
    event_type: object  # None for all the photos of a person
    person: object
    title: str
    chapters: list
    focus: dict = field(default_factory=dict)  # photo pk → face pk of the person
    discarded: Counter = field(default_factory=Counter)
    manual: bool = False

    @property
    def min_chapters(self):
        return 1 if self.manual else settings.VIDEO_THEME_MIN_YEARS

    @property
    def min_photos(self):
        return settings.VIDEO_MANUAL_MIN_PHOTOS if self.manual else 1

    @property
    def max_photos(self):
        return most_photos(len(self.chapters), self.manual)

    @property
    def enough(self):
        return len(self.chapters) >= self.min_chapters and self.photo_count >= self.min_photos

    def problem(self, picks=None):
        """Why the photos picked cannot make a video (a message), or None."""
        chapters = self.chapter_count(picks)
        count = len(self.items(picks))
        if chapters < self.min_chapters:
            return _("Hacen falta fotos de al menos %(min)d años distintos (hay %(count)d).") % {
                "min": self.min_chapters,
                "count": chapters,
            }
        if count < self.min_photos:
            return _("Hacen falta al menos %(min)d fotos (hay %(count)d elegidas).") % {
                "min": self.min_photos,
                "count": count,
            }
        most = most_photos(chapters, self.manual)
        if count > most:
            return _("Como máximo caben %(max)d fotos (hay %(count)d elegidas).") % {
                "max": most,
                "count": count,
            }
        return None

    def pace(self, picks=None):
        """Seconds per photo for the photos picked (3 s, or down to 2 s so they fit)."""
        return ken_burns.pace(
            len(self.items(picks)),
            self.chapter_count(picks),
            settings.VIDEO_MAX_DURATION_SECONDS,
        )

    @property
    def chosen_count(self):
        return sum(len(chapter.chosen) for chapter in self.chapters)

    @property
    def photo_count(self):
        return sum(len(chapter.photos) for chapter in self.chapters)

    def titled_chapters(self):
        """[(title, chapter)] for the form, in the active language."""
        name = str(self.event_type) if self.event_type else ""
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

    def fingerprint(self, versions=True):
        """Every usable photo with its chapter and version: new photos, changed dates or
        another version change it."""
        return engine.fingerprint(
            [
                engine.with_stamp({"photo": photo.pk, "chapter": chapter.key}, photo, versions)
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


def _share(sizes, budget):
    """Photos per chapter for `budget` photos: as even as possible, within each size."""
    counts = [0] * len(sizes)
    left = budget
    open_chapters = [index for index, size in enumerate(sizes) if size]
    while left > 0 and open_chapters:
        each = max(1, left // len(open_chapters))
        for index in list(open_chapters):
            take = min(each, sizes[index] - counts[index], left)
            counts[index] += take
            left -= take
            if counts[index] == sizes[index]:
                open_chapters.remove(index)
            if not left:
                break
    return counts


def select(event_type=None, person=None, manual=False):
    """Photos by chapter of an event type, a person + event type or (no type) a person.

    manual: a video made by hand (undated photos in a last chapter, the photos picked
    to fill the maximum length at 2 s each) rather than an automatic one.
    """
    if event_type is None and person is None:
        raise ValueError("A theme needs an event type, a person or both")
    typed = Photo.objects.visible()
    if event_type is not None:
        typed = typed.with_event_type(event_type)
    person_faces = {}
    if person is not None:
        faces = Face.objects.filter(person=person, status=Face.Status.ACTIVE)
        if event_type is not None:
            faces = faces.filter(photo__in=Photo.objects.with_event_type(event_type))
        for photo_id, face_id in faces.order_by("-h", "pk").values_list("photo_id", "pk"):
            person_faces.setdefault(photo_id, face_id)  # the biggest face of the person
        typed = typed.filter(pk__in=list(person_faces))

    discarded = Counter()
    undated_rows = Q(date_value__isnull=True) | Q(date_precision="")
    if not manual:
        undated = typed.filter(undated_rows).count()
        if undated:
            discarded[NO_DATE] = undated
        typed = typed.exclude(undated_rows)
    rows = list(
        typed.select_related("scan").annotate(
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
    undated_photos = []
    for photo in kept:
        if not photo.date_value or not photo.date_precision:
            undated_photos.append(photo)
            continue
        key, sort_key = chapter_key(photo)
        groups.setdefault(key, []).append(photo)
        order[key] = sort_key
    keys = sorted(groups, key=lambda k: order[k])
    limit = settings.VIDEO_THEME_MAX_CHAPTERS - (1 if undated_photos else 0)
    kept_keys = _spread(keys, limit)
    if len(kept_keys) < len(keys):
        discarded[TOO_MANY_CHAPTERS] = sum(len(groups[k]) for k in keys if k not in kept_keys)
    if undated_photos:
        groups[UNDATED] = undated_photos
        kept_keys.append(UNDATED)

    ordered = {key: in_order(groups[key]) for key in kept_keys}
    budget = most_photos(len(kept_keys), manual)
    if manual:
        sizes = [len(ordered[key]) for key in kept_keys]
        counts = sizes if sum(sizes) <= budget else _share(sizes, budget)
    else:
        count = max(1, len(kept_keys))
        per_chapter = max(
            settings.VIDEO_THEME_MIN_PER_CHAPTER,
            min(settings.VIDEO_THEME_MAX_PER_CHAPTER, budget // count),
        )
        counts = [per_chapter] * len(kept_keys)
    chapters = []
    for key, wanted in zip(kept_keys, counts, strict=True):
        chosen = photos.pick_varied(ordered[key], scores, wanted)
        chapters.append(Chapter(key, ordered[key], {photo.pk for photo in chosen}))

    if person is None:
        title = event_type.name
    elif event_type is None:
        title = person.shown_name
    else:
        title = f"{person.shown_name} · {event_type.name}"
    return ThemeSelection(
        event_type=event_type,
        person=person,
        title=title,
        chapters=chapters,
        focus=person_faces,
        discarded=discarded,
        manual=manual,
    )


class ThemeSource:
    def select(self, event_type=None, person=None, manual=False):
        return select(event_type, person, manual).selection()


engine.register_source("event_type", ThemeSource())
engine.register_source("person_event_type", ThemeSource())
engine.register_source("person_photos", ThemeSource())
