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
from catalog.services import event_people, photo_events, voting

FIELDS = ("event", "date", "location")


@dataclass
class FieldResult:
    saved: int = 0
    already: int = 0  # the photo already had this value
    other: int = 0  # the photo had another value (event: of that type) and was left alone
    full: int = 0  # event: the photo had no room for another one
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
    by_pk = Photo.objects.visible().select_related("location").in_bulk(ids)
    return [by_pk[pk] for pk in ids if pk in by_pk]


def _has_value(photo, field_name):
    if field_name == "date":
        return bool(photo.date_value)
    return bool(photo.location_id)


def _same_value(photo, field_name, values):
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


def _event_outcome(photo, values, overwrite):
    """(what happens, target) when adding the event to `photo` (multiple-events.md):
    "already", "full", "other" (another event of that type, left alone) or "save"."""
    try:
        action, target = photo_events.plan(
            photo,
            Proposal.EventAction.ADD,
            values["event_type"],
            values["description"],
            [person.pk for person in values.get("persons") or []],
        )
    except photo_events.EventExists:
        return "already", None
    except photo_events.NoRoom:
        return "full", None
    if action == Proposal.EventAction.REPLACE and not overwrite:
        # Another event of that type (or the same one with other protagonists).
        return "other", None
    return "save", target


def _save_event(user, photo, values, target):
    action = Proposal.EventAction.REPLACE if target else Proposal.EventAction.ADD
    voting.create_proposal(
        user,
        photo,
        Proposal.Kind.EVENT,
        event_type=values["event_type"],
        event_persons=values.get("persons"),
        event_action=action,
        target_event=target,
        value={"description": values["description"]},
    )


def _save(user, photo, field_name, values):
    if field_name == "date":
        voting.create_proposal(user, photo, Proposal.Kind.DATE, value=values["date"])
    else:
        voting.create_proposal(user, photo, Proposal.Kind.LOCATION, location=values["location"])


def apply(user, photo_ids, *, event=None, date=None, location=None, overwrite=False):
    """Save the given values in every photo. Returns {field: FieldResult}.

    Photos with another accepted value are left alone unless `overwrite`. The event is
    added to each photo; `overwrite` replaces another event of the same type instead of
    skipping the photo (docs/spec/multiple-events.md).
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
            if field_name == "event":
                outcome, target = _event_outcome(photo, values["event"], overwrite)
                if outcome == "save":
                    try:
                        _save_event(user, photo, values["event"], target)
                    except ValidationError:
                        result.failed.append(photo.pk)
                        continue
                    result.saved += 1
                else:
                    setattr(result, outcome, getattr(result, outcome) + 1)
                continue
            photo.refresh_from_db(fields=["date_precision", "date_value", "location"])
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
            name: {"saved": r.saved, "already": r.already, "other": r.other, "full": r.full}
            for name, r in results.items()
        },
    )
    return results
