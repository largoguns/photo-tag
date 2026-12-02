"""Tagging several photos at once from the gallery (spec 5.5, administrators only).

What an administrator saves is accepted at once (spec 5.4), so each photo goes through the
ordinary proposal service and is settled by the administrator's decision.
"""

from dataclasses import dataclass, field

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils.translation import gettext as _

from accounts.services import audit
from catalog.models import Photo, Proposal
from catalog.services import event_people, voting

FIELDS = ("event", "date", "location")


@dataclass
class FieldResult:
    saved: int = 0
    already: int = 0  # the photo already had this value
    other: int = 0  # the photo had another value and was left alone
    failed: list = field(default_factory=list)


def parse_ids(raw, limit=None):
    """Distinct photo ids from "1,2,3" or a list of strings, in the order given."""
    if isinstance(raw, str):
        raw = raw.split(",")
    ids = []
    for item in raw or []:
        item = str(item).strip()
        if item.isdigit() and int(item) not in ids:
            ids.append(int(item))
    limit = limit or settings.BATCH_MAX_PHOTOS
    if len(ids) > limit:
        raise ValidationError(_("Máximo %(count)s fotos a la vez.") % {"count": limit})
    return ids


def photos_for(ids):
    by_pk = Photo.objects.visible().select_related("event_type", "location").in_bulk(ids)
    return [by_pk[pk] for pk in ids if pk in by_pk]


def _has_value(photo, field_name):
    if field_name == "event":
        return bool(photo.event_type_id)
    if field_name == "date":
        return bool(photo.date_value)
    return bool(photo.location_id)


def _same_value(photo, field_name, values):
    if field_name == "event":
        return (
            photo.event_type_id == values["event_type"].pk
            and photo.event_description == values["description"]
            # A free-text event with the same words gets its protagonists linked.
            and [p.pk for p in values.get("persons") or []]
            == list(photo.event_people.values_list("person_id", flat=True))
        )
    if field_name == "location":
        return photo.location_id == values["location"].pk
    date = values["date"]
    return (
        photo.date_value is not None
        and photo.date_precision == date["precision"]
        and photo.date_value.year == date["year"]
        and (
            date["precision"] != Photo.DatePrecision.EXACT
            or (photo.date_value.month == date["month"] and photo.date_value.day == date["day"])
        )
    )


def resolve(user, *, event=None, date=None, location=None):
    """Validate the values once (a new event type or location is created only once)."""
    values = {}
    if event:
        event_type = event.get("event_type")
        if event.get("event_name", "").strip():
            event_type = voting.resolve_event_type(event["event_name"], user)
        if event_type is None:
            raise ValidationError(_("Elige un tipo de evento."))
        description = " ".join(event.get("description", "").split())[:255]
        persons = []
        if event_people.needs_persons(event_type):
            # Birthdays, weddings…: made from the persons chosen (docs/spec/events.md).
            persons = list(event.get("persons") or []) or event_people.existing(
                event_type, description
            )
            persons = [person.resolved() for person in persons]
            event_people.check(event_type, persons)
            description = event_people.describe(event_type, persons)
        values["event"] = {
            "event_type": event_type,
            "description": description,
            "persons": persons,
        }
    if date:
        values["date"] = {
            "date": voting.normalize_date(
                date.get("precision"), date.get("year"), date.get("month"), date.get("day")
            )
        }
    if location:
        values["location"] = {
            "location": voting.resolve_location(
                location.get("name", ""), user, locality=location.get("locality", "")
            )
        }
    if not values:
        raise ValidationError(_("Elige al menos un dato que guardar."))
    return values


def _save(user, photo, field_name, values):
    if field_name == "event":
        voting.create_proposal(
            user,
            photo,
            Proposal.Kind.EVENT,
            event_type=values["event_type"],
            event_persons=values.get("persons"),
            value={"description": values["description"]},
        )
    elif field_name == "date":
        voting.create_proposal(user, photo, Proposal.Kind.DATE, value=values["date"])
    else:
        voting.create_proposal(user, photo, Proposal.Kind.LOCATION, location=values["location"])


def apply(user, photo_ids, *, event=None, date=None, location=None, overwrite=False):
    """Save the given values in every photo. Returns {field: FieldResult}.

    Photos with another accepted value are left alone unless `overwrite`.
    """
    if not user.is_catalog_admin:
        raise PermissionDenied
    photos = photos_for(photo_ids)
    if not photos:
        raise ValidationError(_("Selecciona alguna foto."))
    values = resolve(user, event=event, date=date, location=location)
    results = {}
    for field_name in FIELDS:
        if field_name not in values:
            continue
        result = results[field_name] = FieldResult()
        for photo in photos:
            photo.refresh_from_db(
                fields=[
                    "event_type",
                    "event_description",
                    "date_precision",
                    "date_value",
                    "location",
                ]
            )
            if _same_value(photo, field_name, values[field_name]):
                result.already += 1
                continue
            if _has_value(photo, field_name) and not overwrite:
                result.other += 1
                continue
            try:
                _save(user, photo, field_name, values[field_name])
            except ValidationError:
                result.failed.append(photo.pk)
                continue
            result.saved += 1
    audit.log(
        user,
        "photo.batch_tag",
        None,
        ids=[p.pk for p in photos],
        overwrite=overwrite,
        **{
            name: {"saved": r.saved, "already": r.already, "other": r.other}
            for name, r in results.items()
        },
    )
    return results
