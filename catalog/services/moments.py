"""«Crear evento para este momento» (docs/spec/photo-suggestions.md, «Mismo momento»).

The photos that look like the same moment as one (photo_suggestions.same_moment) get one
event in one go: an ordinary EVENT proposal per photo, with the user's vote (so the votes,
or an administrator saving it, decide), and optionally the date and place that the others
already have, only where they are missing.
"""

from collections import Counter
from dataclasses import dataclass, field

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from accounts.services import audit
from catalog.models import Photo, PhotoEvent, Proposal, event_key
from catalog.services import photo_events, voting
from catalog.services.photo_suggestions import MOMENT_MAX

Kind = Proposal.Kind


@dataclass
class Sheet:
    """What the sheet offers: the candidates, the type to start with, the date and place."""

    candidates: list
    event_type_id: int | None = None
    catch_all_hint: bool = False
    date: tuple | None = None  # (precision, year)
    date_checked: bool = False
    location: object = None
    location_checked: bool = False

    @property
    def strong(self):
        return [c for c in self.candidates if c.strong]

    @property
    def maybe(self):
        return [c for c in self.candidates if not c.strong]

    @property
    def date_text(self):
        if not self.date:
            return ""
        precision, year = self.date
        if precision == Photo.DatePrecision.DECADE:
            return _("década de %(decade)s") % {"decade": year // 10 * 10}
        return str(year)


def _most_common(values):
    counts = Counter(v for v in values if v is not None)
    return counts.most_common(1)[0][0] if counts else None


def sheet_for(photo, candidates, suggested_type=None):
    """The sheet of `photo` and its candidates (same_moment). `suggested_type`: the type of
    the first event suggestion, if any; otherwise the one most candidates have."""
    # Those that already share a specific event with the photo are done.
    own = {
        (e.event_type_id, e.description_key)
        for e in photo_events.events_of(photo)
        if photo_events.is_specific(e.event_type, e.description)
    }
    candidates = [
        c
        for c in candidates
        if not any(
            photo_events.is_specific(t, d) and (t.pk, event_key(d)) in own for t, d in c.events
        )
    ]
    if not candidates:
        return None
    event_type = suggested_type or _most_common(
        t for c in candidates for t, _d in c.events or [(None, "")]
    )
    sheet = Sheet(candidates=candidates)
    if event_type is not None and event_type.subjects:
        event_type = None  # the description is typed: never a type with protagonists
    if event_type is not None and event_type.is_catch_all:
        sheet.catch_all_hint = True
    elif event_type is not None:
        sheet.event_type_id = event_type.pk
    dates = [c.date for c in candidates if c.date]
    if dates:
        sheet.date = _most_common(dates)
        sheet.date_checked = len(set(dates)) == 1
    places = [c.location for c in candidates if c.location]
    if places:
        sheet.location = _most_common(places)
        sheet.location_checked = len({p.pk for p in places}) == 1
    return sheet


@dataclass
class Result:
    proposed: list = field(default_factory=list)
    skipped_open: int = 0
    skipped_other: int = 0
    skipped_done: int = 0  # the photo already has that event

    def message(self, user, description):
        """«Crear evento para este momento»."""
        count = len(self.proposed)
        if user.is_catalog_admin:
            text = _("Guardado")
        else:
            text = ngettext(
                'Propuesto el evento "%(name)s" para %(count)s foto',
                'Propuesto el evento "%(name)s" para %(count)s fotos',
                count,
            ) % {"name": description, "count": count}
        return self._with_notes(text)

    def selection_message(self, user, name, existing=False):
        """«Crear evento» from the gallery selection: `name` is «Tipo — Descripción»."""
        count = len(self.proposed)
        if existing:
            text = ngettext(
                "Añadida %(count)s foto a «%(name)s»",
                "Añadidas %(count)s fotos a «%(name)s»",
                count,
            )
        elif user.is_catalog_admin:
            text = ngettext(
                "Guardado «%(name)s» en %(count)s foto",
                "Guardado «%(name)s» en %(count)s fotos",
                count,
            )
        else:
            text = ngettext(
                "Propuesto «%(name)s» para %(count)s foto",
                "Propuesto «%(name)s» para %(count)s fotos",
                count,
            )
        return self._with_notes(text % {"name": name, "count": count})

    def _with_notes(self, text):
        notes = []
        if self.skipped_done:
            notes.append(
                ngettext(
                    "%(count)s ya lo tenía",
                    "%(count)s ya lo tenían",
                    self.skipped_done,
                )
                % {"count": self.skipped_done}
            )
        if self.skipped_open:
            notes.append(
                ngettext(
                    "%(count)s ya tenía una propuesta abierta de ese evento",
                    "%(count)s ya tenían una propuesta abierta de ese evento",
                    self.skipped_open,
                )
                % {"count": self.skipped_open}
            )
        if self.skipped_other:
            notes.append(
                ngettext(
                    "%(count)s no admite ese evento (ya lo tiene o no le cabe)",
                    "%(count)s no admiten ese evento (ya lo tienen o no les cabe)",
                    self.skipped_other,
                )
                % {"count": self.skipped_other}
            )
        return f"{text}. {'; '.join(notes)}." if notes else text


def _clean(event_type, description):
    description = " ".join((description or "").split())
    if event_type is None:
        raise ValidationError(_("Elige un tipo de evento."))
    if not description:
        raise ValidationError(_("Escribe una descripción del momento."))
    return description


def _with_open_event(photo_ids, event_type, description):
    """Pks of the photos with an open proposal of this very event."""
    key = event_key(description)
    rows = Proposal.objects.filter(
        photo_id__in=photo_ids,
        kind=Kind.EVENT,
        status=Proposal.Status.OPEN,
        event_type=event_type,
    ).values_list("photo_id", "value")
    return {pk for pk, value in rows if event_key((value or {}).get("description", "")) == key}


def _with_event(photo_ids, event_type, description):
    """Pks of the photos that already have this event."""
    return set(
        PhotoEvent.objects.filter(
            photo_id__in=photo_ids, event_type=event_type, description_key=event_key(description)
        ).values_list("photo_id", flat=True)
    )


@transaction.atomic
def create_for_moment(user, photo, photo_ids, event_type, description, date=None, location=None):
    """One EVENT proposal per photo (`photo` always included), plus the DATE and LOCATION
    ones where the photo has none. Returns a Result. At most MOMENT_MAX photos."""
    description = _clean(event_type, description)
    ids = [photo.pk] + [pk for pk in dict.fromkeys(photo_ids) if pk != photo.pk]
    if len(ids) > MOMENT_MAX:
        raise ValidationError(_("Como mucho %(count)s fotos a la vez.") % {"count": MOMENT_MAX})
    photos = Photo.objects.visible().in_bulk(ids)
    if photo.pk not in photos:
        raise ValidationError(_("La foto no está disponible."))
    result = create_for_photos(
        user,
        [photos[pk] for pk in ids if pk in photos],
        event_type,
        description,
        date=date,
        location=location,
    )
    result.skipped_other += len(ids) - len(photos)
    audit.log(
        user,
        "event.moment_created",
        photo,
        photos=len(result.proposed),
        skipped=result.skipped_open + result.skipped_other + result.skipped_done,
        event_type=event_type.pk,
        description=description,
    )
    return result


@transaction.atomic
def create_for_photos(user, photos, event_type, description, date=None, location=None):
    """One EVENT proposal per photo (Photo instances, already visible), plus the DATE and
    LOCATION ones where the photo has none. No limit on how many: the caller bounds them.
    The same type and description as an existing event join it (description_key)."""
    description = _clean(event_type, description)
    photos = list({photo.pk: photo for photo in photos}.values())
    ids = [photo.pk for photo in photos]
    done = _with_event(ids, event_type, description)
    open_ = _with_open_event(ids, event_type, description)
    result = Result()
    for target in photos:
        if target.pk in done:
            result.skipped_done += 1
            continue
        if target.pk in open_:
            result.skipped_open += 1
            continue
        try:
            with transaction.atomic():
                voting.create_proposal(
                    user,
                    target,
                    Kind.EVENT,
                    event_type=event_type,
                    value={"description": description},
                )
        except ValidationError:
            result.skipped_other += 1
            continue
        result.proposed.append(target)
        if date and not target.date_value:
            precision, year = date
            _optional(user, target, Kind.DATE, value={"precision": precision, "year": year})
        if location is not None and not target.location_id:
            _optional(user, target, Kind.LOCATION, location=location)
    return result


def _optional(user, photo, kind, **kwargs):
    """The date or place too: an error there never stops the event."""
    try:
        with transaction.atomic():
            voting.create_proposal(user, photo, kind, **kwargs)
    except ValidationError:
        pass
