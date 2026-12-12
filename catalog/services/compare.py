"""Comparing a suggestion side by side with the photo (suggestions-faces-withdraw-compare.md,
3): what each side shows and the other photos or faces of that suggestion.

Only what the user may see: visible photos (as the gallery), no vetoed person named and no
face of one shown.
"""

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
