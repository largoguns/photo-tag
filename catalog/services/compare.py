"""Comparing a suggestion side by side with the photo (suggestions-faces-withdraw-compare.md,
3): what each side shows and the other photos or faces of that suggestion.

Only what the user may see: visible photos (as the gallery), no vetoed person named and no
face of one shown.
"""

from collections import Counter
from dataclasses import dataclass, field

from django.http import Http404

from catalog.models import EventType, Face, Location, Photo
from catalog.services import photo_events, photo_suggestions, vetoes
from catalog.services.photo_suggestions import DATE, EVENT, LOCATION

FACE = "face"
FIELDS = (EVENT, DATE, LOCATION, FACE)
MORE_PHOTOS = 8  # the reference and up to 7 more with that event or place
MORE_FACES = 6  # other faces of the person, besides the one that matched


@dataclass
class Side:
    """One photo (or one face of it) and what it has that helps decide."""

    photo: Photo
    face: Face | None = None
    people: list = field(default_factory=list)
    events: list = field(default_factory=list)
    date: str = ""
    location: str = ""
    also: dict | None = None  # «También» of «Sí, es este evento» (also_options)


def describe(photos, user, faces=None):
    """A Side per photo (in order), with its people, events, date and place; `faces`
    ({photo pk: face}) when the sides are faces."""
    photos = list(photos)
    vetoed = vetoes.vetoed_ids(user)
    people = {photo.pk: [] for photo in photos}
    rows = (
        Face.objects.filter(photo_id__in=people, status=Face.Status.ACTIVE, person__isnull=False)
        .exclude(person_id__in=vetoed)
        .select_related("person")
        .order_by("x", "pk")
    )
    for face in rows:
        names = people[face.photo_id]
        if face.person.display_name not in names:
            names.append(face.person.display_name)
    sides = []
    for photo in photos:
        sides.append(
            Side(
                photo=photo,
                face=(faces or {}).get(photo.pk),
                people=people[photo.pk],
                events=[photo_events.label(e) for e in photo_events.events_of(photo)],
                date=photo.date_label(),
                location=photo.location.name if photo.location_id else "",
            )
        )
    return sides


def suggestion(params, field_name):
    """The suggestion being compared, from the query (a photo_suggestions.Suggestion, so
    its text and its fields are the same as on its card). 404 when it does not parse."""
    found = photo_suggestions.Suggestion(field=field_name, score=0, reason="")
    if field_name == EVENT:
        pk = params.get("event_type", "")
        found.event_type = EventType.objects.filter(pk=pk if pk.isdigit() else 0).first()
        found.description = params.get("description", "")
        if found.event_type is None:
            raise Http404
    elif field_name == LOCATION:
        pk = params.get("location", "")
        found.location = Location.objects.filter(pk=pk if pk.isdigit() else 0).first()
        if found.location is None:
            raise Http404
    else:
        year = params.get("year", "")
        if (
            params.get("precision")
            not in (
                Photo.DatePrecision.YEAR,
                Photo.DatePrecision.DECADE,
            )
            or not year.isdigit()
        ):
            raise Http404
        found.precision, found.year = params["precision"], int(year)
    return found


def _similarity(photo, field_name):
    """{photo pk: how much it looks like `photo`} from the suggestions' index."""
    index = photo_suggestions.SceneIndex()
    target = index.entry_for(photo)
    if target is None or not index.references:
        return {}
    scores, _reasons = index.combine(index.signals(target), photo_suggestions.WEIGHTS[field_name])
    return {entry.pk: float(scores[i]) for i, entry in enumerate(index.references)}


def more_photos(photo, reference, found):
    """The reference first, then up to MORE_PHOTOS - 1 visible photos that already have that
    event or place, the most similar to `photo` first (then the newest). Dates: only the
    reference."""
    if found.field == EVENT:
        others = Photo.objects.visible().with_event(found.event_type, found.description)
    elif found.field == LOCATION:
        others = Photo.objects.visible().filter(location=found.location)
    else:
        return [reference]
    rows = list(others.exclude(pk__in=[photo.pk, reference.pk]).values_list("pk", "date_value"))
    if not rows:
        return [reference]
    scores = _similarity(photo, found.field)
    rows.sort(key=lambda row: (-scores.get(row[0], 0.0), -(row[1].toordinal() if row[1] else 0)))
    pks = [pk for pk, _date in rows[: MORE_PHOTOS - 1]]
    loaded = Photo.objects.select_related("location").in_bulk(pks)
    return [reference] + [loaded[pk] for pk in pks if pk in loaded]


def visible_face(pk, user):
    """A face shown in a comparison: active, in a visible photo, not hidden from `user`."""
    face = (
        Face.objects.select_related("photo__location", "person")
        .filter(
            pk=pk, status=Face.Status.ACTIVE, photo__discarded=False, photo__scan__reviewed=True
        )
        .first()
    )
    if face is None or vetoes.hidden_among(user, [face.pk]):
        raise Http404
    return face


def more_faces(face, match, user):
    """The face that matched, then up to MORE_FACES other faces of its person, the most
    similar to `face` first (ages vary: one alike helps), none `user` may not see."""
    from catalog.services.similarity import IdentityIndex, _vector

    if face.embedding is None:
        return [match]
    ids = IdentityIndex().similar_faces(
        _vector(face.embedding), match.person_id, limit=MORE_FACES + 1
    )
    ids = [pk for pk in ids if pk != match.pk][:MORE_FACES]
    hidden = vetoes.hidden_among(user, ids)
    loaded = Face.objects.select_related("photo__location", "person").in_bulk(ids)
    return [match] + [loaded[pk] for pk in ids if pk in loaded and pk not in hidden]


def _date_key(photo):
    """What a photo's date says, to tell «the same date» (the label is localised)."""
    if not photo.date_value:
        return None
    if photo.date_precision == Photo.DatePrecision.DECADE:
        return (photo.date_precision, photo.decade)
    if photo.date_precision == Photo.DatePrecision.YEAR:
        return (photo.date_precision, photo.date_value.year)
    return (photo.date_precision, photo.date_value)


def event_year(event_type, description):
    """(year, whether it is the only one): the most frequent year of the event's photos.
    None when it is not a specific event or none of its photos has a year."""
    if not photo_events.is_specific(event_type, description):
        return None
    years = Counter(
        value.year
        for value in Photo.objects.visible()
        .with_event(event_type, description)
        .filter(date_value__isnull=False)
        .exclude(date_precision=Photo.DatePrecision.DECADE)
        .values_list("date_value", flat=True)
    )
    if not years:
        return None
    return min(years, key=lambda year: (-years[year], year)), len(years) == 1


def also_options(photo, others, user, event_type=None, event_year=None):
    """For «Sí, es este evento» (compare-accept-date-location.md, 1): per other photo, its
    date and place offered to propose too ({"date": …, "location": …}, None when not shown).

    Ticked when my photo has no value nor an open proposal of mine for it; unticked, with
    my value («ahora: …»), when it differs; hidden when it is the same. A catch-all event
    («Misceláneo») is not the same day: its date is offered unticked.

    `event_year` (an event's candidate): an undated photo is offered the event's year, ticked
    when all the event is of that year and unticked when it spans several.
    """
    from catalog.models import Proposal

    open_kinds = set(
        Proposal.objects.filter(
            photo=photo,
            author=user,
            status=Proposal.Status.OPEN,
            kind__in=[Proposal.Kind.DATE, Proposal.Kind.LOCATION],
        ).values_list("kind", flat=True)
    )
    catch_all = bool(event_type and event_type.is_catch_all)
    mine_date = _date_key(photo)
    options = []
    for other in others:
        date = None
        other_date = _date_key(other)
        if other_date and other_date != mine_date:
            precision, value = other_date
            date = {
                "label": other.date_label(),
                "precision": precision,
                "year": value if precision == Photo.DatePrecision.DECADE else other.date_value.year,
                "date": other.date_value.isoformat()
                if precision == Photo.DatePrecision.EXACT
                else "",
                "now": photo.date_label() if mine_date else "",
                "checked": not mine_date and Proposal.Kind.DATE not in open_kinds and not catch_all,
            }
        if event_year and not mine_date:
            year, only_year = event_year
            if date is None or not only_year or date["precision"] == Photo.DatePrecision.DECADE:
                date = {
                    "label": str(year),
                    "precision": Photo.DatePrecision.YEAR,
                    "year": year,
                    "date": "",
                    "now": "",
                    "checked": only_year and Proposal.Kind.DATE not in open_kinds,
                }
        location = None
        if other.location_id and other.location_id != photo.location_id:
            location = {
                "pk": other.location_id,
                "label": other.location.name,
                "now": photo.location.name if photo.location_id else "",
                "checked": not photo.location_id and Proposal.Kind.LOCATION not in open_kinds,
            }
        options.append({"date": date, "location": location})
    return options
