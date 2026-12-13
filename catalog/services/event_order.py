"""Display order of an event's photos (docs/spec/event-detail-redesign.md): newest year
first, grouped by year. Videos keep their own chronological order
(videos.services.sources.event.in_order).

A photo without a date inherits the year of its scan when every other dated photo of that
scan is from the same year (an album page is usually one birthday); it is marked
`inferred_year`.
"""

from collections import defaultdict
from dataclasses import dataclass, field

from django.utils.translation import gettext as _

from catalog.models import Photo

PRECISE = (Photo.DatePrecision.EXACT, Photo.DatePrecision.YEAR)


@dataclass
class YearGroup:
    key: str  # "y1992", "d1980" or "none"
    label: str  # «1992», «Años 80», «Sin fecha»
    photos: list = field(default_factory=list)

    @property
    def count(self):
        return len(self.photos)


def _album_key(photo):
    return (photo.scan.processed_at, photo.scan_id, photo.index, photo.pk)


def _scan_years(rows):
    """Scan id -> the single year of its dated photos (exact or year), when there is one."""
    scan_ids = {p.scan_id for p in rows if not p.date_value}
    if not scan_ids:
        return {}
    years = defaultdict(set)
    dated = Photo.objects.visible().filter(
        scan_id__in=scan_ids, date_value__isnull=False, date_precision__in=PRECISE
    )
    for scan_id, date_value in dated.values_list("scan_id", "date_value"):
        years[scan_id].add(date_value.year)
    return {scan_id: next(iter(found)) for scan_id, found in years.items() if len(found) == 1}


def for_display(rows):
    """The photos (with `scan` loaded) in groups: years newest first, each decade-only group
    after the years of its decade, undated last. Within a group, exact dates newest first,
    then the rest in album order."""
    inherited = _scan_years(rows)
    groups = {}
    for photo in rows:
        photo.inferred_year = False
        if photo.date_value and photo.date_precision == Photo.DatePrecision.DECADE:
            decade = photo.date_value.year // 10 * 10
            key = f"d{decade}"
            label = _("Años %(decade)s") % {"decade": f"{decade % 100:02d}"}
            sort = (0, decade, 0, 0)
        else:
            year = photo.date_value.year if photo.date_value else inherited.get(photo.scan_id)
            if year is None:
                key, label, sort = "none", _("Sin fecha"), (1, 0, 0, 0)
            else:
                photo.inferred_year = not photo.date_value
                key, label, sort = f"y{year}", str(year), (0, year // 10 * 10, 1, year)
        groups.setdefault(key, (sort, YearGroup(key, label)))[1].photos.append(photo)

    def within(photo):
        exact = photo.date_precision == Photo.DatePrecision.EXACT and photo.date_value
        return (
            (0, -photo.date_value.toordinal(), _album_key(photo))
            if exact
            else (1, 0, _album_key(photo))
        )

    ordered = sorted(groups.values(), key=lambda item: _group_order(item[0]))
    for _sort, group in ordered:
        group.photos.sort(key=within)
    return [group for _sort, group in ordered]


def _group_order(sort):
    """Undated last; then decades newest first, each decade's years (newest first) before
    its decade-only group."""
    undated, decade, is_year, year = sort
    return (undated, -decade, -is_year, -year)


def flatten(groups):
    return [photo for group in groups for photo in group.photos]
