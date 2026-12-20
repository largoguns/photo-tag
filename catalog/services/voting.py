"""Proposal and voting rules (spec section 5.4).

All cataloging changes go through this module: views only collect input and call it.
"""

import datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _

from accounts.services import audit
from catalog.models import (
    CatalogSettings,
    EventType,
    Face,
    Location,
    Person,
    Photo,
    Proposal,
    Vote,
)
from catalog.services import date_estimate, event_people, photo_events
from catalog.services.names import name_key, normalize_label, normalize_name, split_honorific

Kind = Proposal.Kind
Status = Proposal.Status
EventAction = Proposal.EventAction


# ---------------------------------------------------------------------------
# Proposal creation
# ---------------------------------------------------------------------------


def people_named(name, exclude=None):
    """Active people whose name or shown name ("Abuela Ana") matches, ignoring accents and
    case ("adri" = "ADRÍ")."""
    key = name_key(name)
    people = Person.objects.active().exclude(pk=exclude).order_by("id")
    return [
        p
        for p in people.only("id", "display_name", "honorific")
        if key in (name_key(p.display_name), name_key(p.shown_name))
    ]


def resolve_person(name, user, *, new=False):
    """The person a typed name refers to. Names can repeat in a family: the only match is
    used, none (or `new`) creates a provisional person, and several ask to choose one.
    A form of address typed first goes to the honorific: "abuela ana" → "Abuela" + "Ana"."""
    name = normalize_name(name)
    if not name:
        raise ValidationError(_("El nombre no puede estar vacío."))
    matches = [] if new else people_named(name)
    if len(matches) > 1:
        raise ValidationError(
            _("Hay varias personas llamadas «%(name)s»: elige la correcta en la lista.")
            % {"name": name}
        )
    if matches:
        return Person.objects.get(pk=matches[0].pk)
    honorific, rest = split_honorific(name)
    return Person.objects.create(
        display_name=rest, honorific=honorific, created_by=user, is_provisional=True
    )


def resolve_event_type(name, user):
    """Existing event type by name (any language, ignoring accents) or a new provisional one."""
    label = normalize_label(name)[:100]
    if not label:
        raise ValidationError(_("Escribe qué evento es."))
    key = name_key(label)
    for event_type in EventType.objects.order_by("-active", "id"):
        if key in (name_key(event_type.name), name_key(event_type.name_en)):
            return event_type
    return EventType.objects.create(name=label, created_by=user, is_provisional=True, order=900)


def resolve_location(name, user, locality=""):
    """Existing location by name (ignoring accents and case) or a new provisional one.

    The typed text is kept as written, only trimmed: "Casa de Los Tarantos".
    """
    text = " ".join(str(name).split())[:150]
    if not text:
        raise ValidationError(_("Escribe dónde se hizo la foto."))
    locality = " ".join(str(locality or "").split())[:150]
    existing = Location.objects.filter(name_key=name_key(text)).first()
    if existing:
        existing = existing.resolved()
        # The town helps whoever places it on the map; an existing one is never replaced.
        if locality and not existing.locality:
            existing.locality = locality
            existing.save(update_fields=["locality"])
        return existing
    return Location.objects.create(
        name=text,
        name_key=name_key(text),
        locality=locality,
        created_by=user,
        is_provisional=True,
    )


def normalize_date(precision, year, month=None, day=None):
    """Validate a date proposal and return its JSON value."""
    try:
        year = int(year)
    except (TypeError, ValueError) as exc:
        raise ValidationError(_("Año no válido.")) from exc
    if not 1800 <= year <= timezone.now().year:
        raise ValidationError(_("Año fuera de rango."))
    if precision == Photo.DatePrecision.DECADE:
        return {"precision": precision, "year": year // 10 * 10}
    if precision == Photo.DatePrecision.YEAR:
        return {"precision": precision, "year": year}
    if precision == Photo.DatePrecision.EXACT:
        try:
            datetime.date(year, int(month), int(day))
        except (TypeError, ValueError) as exc:
            raise ValidationError(_("Fecha no válida.")) from exc
        return {"precision": precision, "year": year, "month": int(month), "day": int(day)}
    raise ValidationError(_("Precisión de fecha no válida."))


def _same_field(proposal):
    """Proposals competing for the same catalog field as `proposal`."""
    if proposal.about_person:  # a person's birth or death date (life-dates.md)
        return Proposal.objects.filter(person_id=proposal.person_id, kind=proposal.kind)
    qs = Proposal.objects.filter(photo_id=proposal.photo_id, kind=proposal.kind)
    if proposal.kind in (Kind.FACE_IDENTITY, Kind.REMOVE_FACE):
        return qs.filter(face_id=proposal.face_id)
    if proposal.kind == Kind.ADD_FACE:
        return qs.filter(pk=proposal.pk)
    return qs


def _find_duplicate(
    photo, kind, face, person, event_type, value, location=None, action=None, target=None
):
    qs = Proposal.objects.filter(photo=photo, kind=kind, face=face, status=Status.OPEN)
    if kind == Kind.FACE_IDENTITY:
        return qs.filter(person=person).first()
    if kind == Kind.EVENT:
        description = value.get("description", "")
        persons = value.get("persons") or []
        return next(
            (
                p
                for p in qs.filter(event_type=event_type, event_action=action, target_event=target)
                if p.value.get("description", "") == description
                and (p.value.get("persons") or []) == persons
            ),
            None,
        )
    if kind == Kind.DATE:
        return next((p for p in qs if p.value == value), None)
    if kind == Kind.LOCATION:
        return qs.filter(location=location).first()
    if kind == Kind.REMOVE_FACE:
        return qs.first()
    return None


@transaction.atomic
def create_proposal(
    user,
    photo,
    kind,
    *,
    face=None,
    person=None,
    person_name=None,
    new_person=False,
    event_type=None,
    event_name=None,
    event_persons=None,
    event_action=EventAction.ADD,
    target_event=None,
    location=None,
    location_name=None,
    locality="",
    value=None,
):
    """Create a proposal (counting as the author's +1) and evaluate it.

    If an identical open proposal already exists, the user's +1 is added to it instead.
    event_persons: the protagonists of an event type that has them (docs/spec/events.md).
    event_action / target_event: add an event, or replace or remove `target_event`, one of
    the photo's accepted events (docs/spec/multiple-events.md).
    """
    value = dict(value or {})
    photo = Photo.objects.select_for_update().get(pk=photo.pk)

    if face is not None:
        face = Face.objects.select_related("person").get(pk=face.pk)
    if kind in (Kind.FACE_IDENTITY, Kind.REMOVE_FACE):
        if face is None or face.photo_id != photo.pk or not face.is_visible:
            raise ValidationError(_("Cara no válida."))
        if kind == Kind.FACE_IDENTITY:
            if person is None:
                person = resolve_person(person_name or "", user, new=new_person)
            person = person.resolved()
            if face.person_id == person.pk:
                raise ValidationError(_("Esa persona ya está aceptada para esta cara."))
    elif kind == Kind.EVENT:
        event_type, value, event_action, target_event = _event_proposal(
            user, photo, event_type, event_name, event_persons, value, event_action, target_event
        )
    elif kind == Kind.DATE:
        value = normalize_date(
            value.get("precision"), value.get("year"), value.get("month"), value.get("day")
        )
    elif kind == Kind.LOCATION:
        if location_name and location_name.strip():
            location = resolve_location(location_name, user, locality=locality)
        if location is None:
            raise ValidationError(_("Escribe dónde se hizo la foto."))
        location = location.resolved()
        # Kept so the proposal still reads well if a provisional location is removed.
        value = {"location_name": location.name}
        if photo.location_id == location.pk:
            raise ValidationError(_("Esa ubicación ya está aceptada."))
    elif kind == Kind.ADD_FACE:
        face = _create_proposed_face(user, photo, value)
        value = {"x": face.x, "y": face.y, "w": face.w, "h": face.h}
    else:
        raise ValidationError(_("Tipo de propuesta desconocido."))

    if kind != Kind.EVENT:
        event_action, target_event = EventAction.ADD, None
    duplicate = _find_duplicate(
        photo, kind, face, person, event_type, value, location, event_action, target_event
    )
    if duplicate:
        return _settle_by_admin(user, cast_vote(user, duplicate, Vote.UP))

    proposal = Proposal.objects.create(
        photo=photo,
        face=face,
        kind=kind,
        value=value,
        person=person,
        event_type=event_type,
        event_action=event_action,
        target_event=target_event,
        location=location,
        author=user,
    )
    Vote.objects.create(proposal=proposal, user=user, value=Vote.UP)
    details = {"kind": kind, "photo_id": photo.pk, "label": proposal.label()}
    if kind == Kind.EVENT:
        details.update(event_action=event_action, target_event=getattr(target_event, "pk", None))
    audit.log(user, "proposal.create", proposal, **details)
    evaluate(proposal)
    proposal.refresh_from_db()
    return _settle_by_admin(user, proposal)


def _event_proposal(user, photo, event_type, event_name, persons, value, action, target):
    """(event type, value, action, target) of an event proposal, checked against the
    photo's events: an «add» may become a «replace» (docs/spec/multiple-events.md)."""
    if action not in EventAction.values:
        raise ValidationError(_("Acción no válida."))
    if action == EventAction.REMOVE:
        if target is None or target.photo_id != photo.pk:
            raise ValidationError(_("Ese evento ya no está en la foto."))
        # What is removed, so the proposal still reads well once the event is gone.
        event_type = target.event_type
        value = {"description": target.description, "event_name": event_type.name}
        ids = photo_events.person_ids(target)
        if ids:
            value["persons"] = ids
        action, target = photo_events.plan(
            photo, action, event_type, value["description"], ids, target
        )
        return event_type, value, action, target

    # «Otro…» with a name: an existing type, or a new one that an administrator reviews
    # (accepts, rejects or rewrites) before anyone can choose it.
    if event_name and event_name.strip():
        event_type = resolve_event_type(event_name, user)
    if event_type is None:
        raise ValidationError(_("Elige un tipo de evento."))
    description = " ".join(value.get("description", "").split())[:255]
    value = {
        "description": description,
        # Kept so the proposal still reads well if a provisional type is removed.
        "event_name": event_type.name,
    }
    if event_people.needs_persons(event_type):
        # Made from the protagonists, never typed; a known event (from a suggestion)
        # brings its own.
        persons = list(persons or []) or event_people.existing(event_type, description)
        persons = [person.resolved() for person in persons]
        event_people.check(event_type, persons)
        value["description"] = event_people.describe(event_type, persons)
        value["persons"] = [person.pk for person in persons]
    action, target = photo_events.plan(
        photo, action, event_type, value["description"], value.get("persons") or [], target
    )
    return event_type, value, action, target


def _settle_by_admin(user, proposal):
    """Administrators do not propose: what they save is accepted at once."""
    if user.is_catalog_admin and proposal.is_open:
        admin_decide(user, proposal, accept=True)
        proposal.refresh_from_db()
    return proposal


def _create_proposed_face(user, photo, box):
    try:
        x, y, w, h = (int(round(float(box[k]))) for k in ("x", "y", "w", "h"))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValidationError(_("Recuadro no válido.")) from exc
    x, y = max(0, x), max(0, y)
    w, h = min(w, photo.width - x), min(h, photo.height - y)
    if w < 8 or h < 8:
        raise ValidationError(_("El recuadro es demasiado pequeño."))
    return Face.objects.create(
        photo=photo,
        x=x,
        y=y,
        w=w,
        h=h,
        source=Face.Source.MANUAL,
        status=Face.Status.PROPOSED,
        created_by=user,
    )


# ---------------------------------------------------------------------------
# Voting
# ---------------------------------------------------------------------------


@transaction.atomic
def cast_vote(user, proposal, value):
    if value not in (Vote.UP, Vote.DOWN):
        raise ValidationError(_("Voto no válido."))
    proposal = Proposal.objects.select_for_update().get(pk=proposal.pk)
    if not proposal.is_open:
        raise ValidationError(_("La propuesta ya está cerrada."))
    existing = Vote.objects.filter(proposal=proposal, user=user).first()
    if existing is not None and existing.value == value:
        # The same vote again takes it away (suggestions-faces-withdraw-compare.md, 2.1).
        existing.delete()
        audit.log(user, "vote.removed", proposal, value=value)
        evaluate(proposal)
        proposal.refresh_from_db()
        return proposal
    vote, _created = Vote.objects.update_or_create(
        proposal=proposal, user=user, defaults={"value": value}
    )
    audit.log(user, "vote.cast", proposal, value=value)
    evaluate(proposal)
    proposal.refresh_from_db()
    if not proposal.is_open:  # this vote decided it
        from gamification.services import scoring

        scoring.vote_decided(vote)
    return proposal


@transaction.atomic
def withdraw(user, proposal):
    """The author takes back an open proposal nobody else has voted
    (suggestions-faces-withdraw-compare.md, 2.2): it is cancelled, with no points and no
    rejection for anyone. Once someone else has voted it, only an administrator can reject it."""
    proposal = Proposal.objects.select_for_update().get(pk=proposal.pk)
    if proposal.author_id != user.pk:
        raise PermissionDenied
    if not proposal.is_open:
        raise ValidationError(_("La propuesta ya está cerrada."))
    if proposal.votes.exclude(user=user).exists():
        raise ValidationError(
            _("Ya la ha votado alguien más: pide a un administrador que la rechace.")
        )
    previous = proposal.status
    proposal.status = Status.CANCELLED
    proposal.decided_at = timezone.now()
    proposal.decided_by = user  # the author: nothing to tell them in the digest
    proposal.save(update_fields=["status", "decided_at", "decided_by"])
    proposal.votes.filter(user=user).delete()
    audit.log(user, "proposal.withdrawn", proposal, label=proposal.label())
    from gamification.services import scoring

    scoring.proposal_closed(proposal, previous)  # awards nothing for a cancelled proposal
    if proposal.about_person:
        return proposal
    if proposal.kind == Kind.ADD_FACE and proposal.face:
        # The face drawn for it goes with it, as when it is rejected.
        proposal.face.status = Face.Status.REJECTED
        proposal.face.save(update_fields=["status"])
        Proposal.objects.filter(face=proposal.face, status=Status.OPEN).update(
            status=Status.SUPERSEDED, decided_at=timezone.now()
        )
    cleanup_provisional_person(proposal.person)
    _cleanup_event_persons(proposal)
    _cleanup_provisional_event_type(proposal.event_type)
    cleanup_provisional_location(proposal.location)
    refresh_photo_status(Photo.objects.select_for_update().get(pk=proposal.photo_id))
    return proposal


def tally(proposal):
    ups = proposal.votes.filter(value=Vote.UP).count()
    downs = proposal.votes.filter(value=Vote.DOWN).count()
    return ups, downs


def outcome(ups, downs, min_approvals, ratio):
    """Pure decision rule: 'accepted', 'rejected' or None (still open)."""
    total = ups + downs
    if total and ups >= min_approvals and ups / total >= ratio:
        return Status.ACCEPTED
    if downs >= min_approvals and downs > ups:
        return Status.REJECTED
    return None


def evaluate(proposal):
    if not proposal.is_open or proposal.in_review:  # new type or place: an admin decides
        return proposal.status
    conf = CatalogSettings.load()
    ups, downs = tally(proposal)
    result = outcome(ups, downs, conf.vote_min_approvals, conf.vote_approval_ratio)
    if result == Status.ACCEPTED:
        _accept(proposal)
    elif result == Status.REJECTED:
        _reject(proposal)
    return proposal.status


@transaction.atomic
def admin_decide(admin, proposal, accept):
    """An administrator accepts or rejects a proposal directly."""
    if not admin.is_catalog_admin:
        raise PermissionDenied
    proposal = Proposal.objects.select_for_update().get(pk=proposal.pk)
    if not proposal.is_open:
        raise ValidationError(_("La propuesta ya está cerrada."))
    proposal.decided_by = admin
    if accept:
        _accept(proposal)
    else:
        _reject(proposal)
    audit.log(admin, "proposal.admin_accept" if accept else "proposal.admin_reject", proposal)
    return proposal


# ---------------------------------------------------------------------------
# State transitions
# ---------------------------------------------------------------------------


def _close(proposal, status):
    from gamification.services import scoring

    previous = proposal.status
    proposal.status = status
    proposal.decided_at = timezone.now()
    proposal.save(update_fields=["status", "decided_at", "decided_by"])
    scoring.proposal_closed(proposal, previous)


def _accept_about_person(proposal):
    from catalog.services import life_dates

    life_dates.apply(proposal)
    _close(proposal, Status.ACCEPTED)
    date_estimate.bump()  # births and deaths limit the date estimates
    others = _same_field(proposal).exclude(pk=proposal.pk)
    for other in others.filter(status__in=[Status.OPEN, Status.ACCEPTED]):
        _close(other, Status.SUPERSEDED)


def _supersede_catch_all(photo, proposal):
    """A specific event accepted on a photo whose only event is «Misceláneo» (or of its type
    without a description) replaces it instead of being added (photo-suggestions.md)."""
    only = photo_events.catch_all_to_replace(photo, proposal)
    if only is None:
        return
    previous = photo_events.label(only)
    proposal.event_action, proposal.target_event = EventAction.REPLACE, only
    proposal.save(update_fields=["event_action", "target_event"])
    audit.log(
        proposal.decided_by,
        "event.superseded",
        proposal,
        photo_id=photo.pk,
        previous=previous,
        label=proposal.label(),
    )


DATE_ESTIMATE_KINDS = (Kind.FACE_IDENTITY, Kind.DATE, Kind.ADD_FACE, Kind.REMOVE_FACE)


def _accept(proposal):
    if proposal.about_person:
        _accept_about_person(proposal)
        return
    photo = Photo.objects.select_for_update().get(pk=proposal.photo_id)
    face = proposal.face

    if proposal.kind == Kind.FACE_IDENTITY:
        person = proposal.person.resolved()
        face.person = person
        # A name for a face nobody was going to catalogue: it is no longer ignored.
        face.ignored, face.ignored_by, face.ignored_at = False, None, None
        face.save(update_fields=["person", "ignored", "ignored_by", "ignored_at"])
        if person.is_provisional:
            person.is_provisional = False
            person.save(update_fields=["is_provisional"])
    elif proposal.kind == Kind.EVENT:
        _supersede_catch_all(photo, proposal)
        if photo_events.conflict(photo, proposal):
            # Another proposal took its place meanwhile (the last free place, the same
            # type, or its event is gone): it no longer applies.
            _close(proposal, Status.SUPERSEDED)
            _cleanup_event_persons(proposal)
            _cleanup_provisional_event_type(proposal.event_type)
            refresh_photo_status(photo)
            return
        losers = list(photo_events.competitors(proposal))
        previous = photo_events.apply(proposal)
        if previous is not None and previous.status == Status.ACCEPTED:
            losers.append(previous)  # the event it made was changed or removed
        protagonists = proposal.value.get("persons") or []
        if proposal.event_action != EventAction.REMOVE:
            Person.objects.filter(pk__in=protagonists, is_provisional=True).update(
                is_provisional=False
            )
            if proposal.event_type.is_provisional:
                proposal.event_type.is_provisional = False
                proposal.event_type.save(update_fields=["is_provisional"])
                from catalog.services import event_type_ai

                event_type_ai.queue_name_en(proposal.event_type)  # its English, by the AI
    elif proposal.kind == Kind.LOCATION:
        photo.location = proposal.location
        if proposal.location.is_provisional:
            proposal.location.is_provisional = False
            proposal.location.save(update_fields=["is_provisional"])
    elif proposal.kind == Kind.DATE:
        value = proposal.value
        photo.date_precision = value["precision"]
        photo.date_value = datetime.date(value["year"], value.get("month", 1), value.get("day", 1))
    elif proposal.kind == Kind.ADD_FACE:
        face.status = Face.Status.ACTIVE
        face.save(update_fields=["status"])
    elif proposal.kind == Kind.REMOVE_FACE:
        face.status = Face.Status.REMOVED
        face.save(update_fields=["status"])

    _close(proposal, Status.ACCEPTED)

    # Competing proposals and the previously accepted value are superseded.
    others = (
        _same_field(proposal)
        .exclude(pk=proposal.pk)
        .filter(status__in=[Status.OPEN, Status.ACCEPTED])
    )
    if proposal.kind == Kind.EVENT:
        others = losers
    elif proposal.kind == Kind.REMOVE_FACE:
        others = Proposal.objects.filter(face=face, status=Status.OPEN).exclude(pk=proposal.pk)
    for other in others:
        _close(other, Status.SUPERSEDED)
        _cleanup_event_persons(other)
        cleanup_provisional_person(other.person)
        _cleanup_provisional_event_type(other.event_type)
        cleanup_provisional_location(other.location)

    _mark_changed(photo)
    if proposal.kind in DATE_ESTIMATE_KINDS:
        date_estimate.bump()  # «¿De cuándo es esta foto?» compares dates and faces


def _reject(proposal):
    _close(proposal, Status.REJECTED)
    if proposal.about_person:
        return
    if proposal.kind == Kind.ADD_FACE and proposal.face:
        proposal.face.status = Face.Status.REJECTED
        proposal.face.save(update_fields=["status"])
        Proposal.objects.filter(face=proposal.face, status=Status.OPEN).update(
            status=Status.SUPERSEDED, decided_at=timezone.now()
        )
    cleanup_provisional_person(proposal.person)
    _cleanup_event_persons(proposal)
    _cleanup_provisional_event_type(proposal.event_type)
    cleanup_provisional_location(proposal.location)
    photo = Photo.objects.select_for_update().get(pk=proposal.photo_id)
    refresh_photo_status(photo)


def cleanup_provisional_person(person):
    """Delete a provisional person created by a proposal that did not succeed."""
    if person is None or not person.is_provisional:
        return
    person.refresh_from_db()
    in_use = (
        person.faces.exists()
        or person.user_id
        or person.merged_persons.exists()
        or person.proposals.filter(status__in=[Status.OPEN, Status.ACCEPTED]).exists()
        or person.relationships_from.exists()
        or person.relationships_to.exists()
        or person.event_roles.exists()
        or event_people.named_in_open_event(person)
    )
    if not in_use:
        person.delete()


def _cleanup_event_persons(proposal):
    """Provisional protagonists typed for an event proposal that did not succeed."""
    if proposal.kind != Kind.EVENT:
        return
    ids = (proposal.value or {}).get("persons") or []
    for person in Person.objects.filter(pk__in=ids, is_provisional=True):
        cleanup_provisional_person(person)


def _cleanup_provisional_event_type(event_type):
    """Delete a user-proposed event type whose proposals did not succeed."""
    if event_type is None or not event_type.is_provisional:
        return
    event_type.refresh_from_db()
    in_use = (
        event_type.photo_events.exists()
        or event_type.proposals.filter(status__in=[Status.OPEN, Status.ACCEPTED]).exists()
    )
    if not in_use:
        # Closed proposals keep the name in value["event_name"].
        event_type.proposals.update(event_type=None)
        event_type.delete()


def cleanup_provisional_location(location):
    """Delete a user-proposed location whose proposals did not succeed."""
    if location is None or not location.is_provisional:
        return
    location.refresh_from_db()
    in_use = (
        location.photos.exists()
        or location.merged_locations.exists()
        or location.proposals.filter(status__in=[Status.OPEN, Status.ACCEPTED]).exists()
    )
    if not in_use:
        # Closed proposals keep the name in value["location_name"].
        location.proposals.update(location=None)
        location.delete()


def _mark_changed(photo):
    photo.catalog_changed_at = timezone.now()
    refresh_photo_status(
        photo,
        extra_fields=[
            "date_precision",
            "date_value",
            "location",
            "catalog_changed_at",
        ],
    )


def is_cataloged(photo):
    if not photo.events.exists():  # at least one accepted event
        return False
    faces = photo.faces.filter(status=Face.Status.ACTIVE)
    # An ignored face counts as resolved (docs/spec/delete-persons.md).
    return not faces.filter(person__isnull=True, ignored=False).exists()


def refresh_photo_status(photo, extra_fields=()):
    status = Photo.Status.CATALOGED if is_cataloged(photo) else Photo.Status.PENDING
    photo.status = status
    photo.save(update_fields=["status", *extra_fields])
    return status


# ---------------------------------------------------------------------------
# Queries used by the UI
# ---------------------------------------------------------------------------


def pending_for_user(user):
    """Open proposals the user has not voted on yet (none about persons they vetoed)."""
    from catalog.services import vetoes

    pending = (
        Proposal.objects.filter(status=Status.OPEN)
        .filter(Q(photo__isnull=True) | Q(photo__discarded=False, photo__scan__reviewed=True))
        .exclude(kind=Kind.EVENT, event_type__is_provisional=True)  # in review: not voted
        .exclude(kind=Kind.LOCATION, location__is_provisional=True)
        .exclude(votes__user=user)
        .select_related("photo", "person", "event_type", "location", "face")
    )
    hidden = vetoes.vetoed_ids(user)
    if hidden:
        pending = pending.exclude(person_id__in=hidden).exclude(face__person_id__in=hidden)
    return pending


def photos_pending_for_user(user):
    return Photo.objects.visible().filter(proposals__in=pending_for_user(user)).distinct()


def event_types():
    """Event types offered in photos: accepted ones (new ones await an administrator)."""
    return EventType.objects.enabled()


def locations():
    """Locations offered as suggestions (accepted, active and not merged)."""
    return Location.objects.enabled()
