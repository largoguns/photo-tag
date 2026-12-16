"""Birth and death dates of the persons (docs/spec/life-dates.md).

Dates are stored as the start of their period with a precision (day, month, year or
decade); every comparison works with the possible range of that period. Proposals about a
person's dates are voted like a photo's date (voting.py calls `apply` when one wins).
"""

import calendar
import datetime

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import formats, timezone
from django.utils.translation import gettext as _
from django.utils.translation import ngettext, pgettext

from accounts.services import audit
from catalog.models import Face, LifePrecision, Person, Photo, Proposal, Vote, short_decade

Kind = Proposal.Kind
Status = Proposal.Status
KINDS = {"birth": Kind.PERSON_BIRTH, "death": Kind.PERSON_DEATH}
MIN_PARENT_AGE = 12  # a younger parent is suspicious (only warned)
APPROXIMATE_SPREAD = 0  # ages differing more than this are shown as «hacia N»


# ---------------------------------------------------------------------------
# Periods
# ---------------------------------------------------------------------------


def period(start, precision):
    """(first day, last day) of a date stored as the start of its period."""
    if start is None:
        return None
    if precision == LifePrecision.DAY or precision == Photo.DatePrecision.EXACT:
        return start, start
    if precision == LifePrecision.MONTH:
        last = calendar.monthrange(start.year, start.month)[1]
        return start, start.replace(day=last)
    if precision == LifePrecision.YEAR or precision == Photo.DatePrecision.YEAR:
        return datetime.date(start.year, 1, 1), datetime.date(start.year, 12, 31)
    if precision == LifePrecision.DECADE or precision == Photo.DatePrecision.DECADE:
        decade = start.year // 10 * 10
        return datetime.date(decade, 1, 1), datetime.date(decade + 9, 12, 31)
    return start, start


def birth_period(person):
    return period(person.birth_date, person.birth_precision)


def death_period(person):
    return period(person.death_date, person.death_precision)


def photo_period(photo):
    return period(photo.date_value, photo.date_precision) if photo.date_value else None


def value_date(value):
    """The stored date (start of the period) of a proposal's value."""
    precision = value["precision"]
    if precision == LifePrecision.DECADE:
        return datetime.date(value["year"] // 10 * 10, 1, 1)
    if precision == LifePrecision.YEAR:
        return datetime.date(value["year"], 1, 1)
    if precision == LifePrecision.MONTH:
        return datetime.date(value["year"], value["month"], 1)
    return datetime.date(value["year"], value["month"], value["day"])


def normalize(precision, year, month=None, day=None):
    """Validated value of a birth or death date proposal (not in the future)."""
    try:
        year = int(year)
    except (TypeError, ValueError) as exc:
        raise ValidationError(_("Año no válido.")) from exc
    today = timezone.localdate()
    if not 1800 <= year <= today.year:
        raise ValidationError(_("Año fuera de rango."))
    value = {"precision": precision, "year": year}
    try:
        if precision == LifePrecision.DECADE:
            value["year"] = year // 10 * 10
        elif precision == LifePrecision.MONTH:
            value["month"] = int(month)
            datetime.date(year, value["month"], 1)
        elif precision == LifePrecision.DAY:
            value["month"], value["day"] = int(month), int(day)
            datetime.date(year, value["month"], value["day"])
        elif precision != LifePrecision.YEAR:
            raise ValidationError(_("Precisión de fecha no válida."))
    except (TypeError, ValueError) as exc:
        raise ValidationError(_("Fecha no válida.")) from exc
    if value_date(value) > today:
        raise ValidationError(_("La fecha no puede ser posterior a hoy."))
    return value


# ---------------------------------------------------------------------------
# Labels
# ---------------------------------------------------------------------------


def date_label(start, precision, long=False):
    """«12 jun 1950», «jun 1950», «1950», «años 50» (long: «12 de junio de 1950»)."""
    if start is None:
        return ""
    if precision == LifePrecision.DECADE:
        return short_decade(start.year // 10 * 10)
    if precision == LifePrecision.YEAR:
        return str(start.year)
    if precision == LifePrecision.MONTH:
        return formats.date_format(
            start, "YEAR_MONTH_FORMAT" if long else pgettext("short month format", "b Y")
        )
    if long:
        return formats.date_format(start, "DATE_FORMAT")
    return formats.date_format(start, pgettext("short date format", "j b Y"))


def value_label(value):
    try:
        return date_label(value_date(value), value["precision"])
    except (KeyError, TypeError, ValueError):
        return "?"


def years_between(earlier, later):
    """Whole years from `earlier` to `later`."""
    years = later.year - earlier.year
    if (later.month, later.day) < (earlier.month, earlier.day):
        years -= 1
    return years


def age_range(person, when):
    """(youngest, oldest) age of `person` during the period `when`, or None."""
    birth = birth_period(person)
    if birth is None or when is None:
        return None
    youngest = years_between(birth[1], when[0])
    oldest = years_between(birth[0], when[1])
    if oldest < 0:
        return None
    return max(0, youngest), oldest


def months_between(earlier, later):
    """Whole months from `earlier` to `later`."""
    months = (later.year - earlier.year) * 12 + later.month - earlier.month
    if later.day < earlier.day:
        months -= 1
    return months


def month_range(person, when):
    """(youngest, oldest) age in months of `person` during the period `when`, or None
    (the counterpart of age_range, for babies)."""
    birth = birth_period(person)
    if birth is None or when is None:
        return None
    youngest = months_between(birth[1], when[0])
    oldest = months_between(birth[0], when[1])
    if oldest < 0:
        return None
    return max(0, youngest), oldest


def _age(ages):
    """(age, exact): the age, or the middle of the range when the dates leave a margin."""
    youngest, oldest = ages
    if oldest - youngest <= APPROXIMATE_SPREAD:
        return oldest, True
    return round((youngest + oldest) / 2), False


MONTHS_EXACT = 1  # a range of months this wide is shown as its upper end
MONTHS_ABOUT = 3  # up to this wide, «unos N meses»; wider, «menos de 1 año»


def _baby(months):
    """Under a year: ("under_month" | "exact" | "about" | "under_year", months)."""
    if months is None:
        return "under_year", None
    youngest, oldest = months
    if oldest == 0:
        return "under_month", 0
    if oldest - youngest <= MONTHS_EXACT:
        return "exact", oldest
    if oldest - youngest <= MONTHS_ABOUT:
        return "about", round((youngest + oldest) / 2)
    return "under_year", None


def _baby_text(months):
    kind, n = _baby(months)
    if kind == "under_month":
        return _("menos de 1 mes")
    if kind == "exact":
        return ngettext("%(n)s mes", "%(n)s meses", n) % {"n": n}
    if kind == "about":
        return ngettext("alrededor de %(n)s mes", "unos %(n)s meses", n) % {"n": n}
    return _("menos de 1 año")


def _baby_caption(months):
    kind, n = _baby(months)
    if kind == "under_month":
        return _("Tenía menos de 1 mes")
    if kind == "exact":
        return ngettext("Tenía %(n)s mes", "Tenía %(n)s meses", n) % {"n": n}
    if kind == "about":
        return ngettext("Tenía alrededor de %(n)s mes", "Tenía unos %(n)s meses", n) % {"n": n}
    return _("Tenía menos de 1 año")


def age_text(ages, months=None):
    """For the photo page: «29 años», «unos 30 años» when the precisions leave a margin;
    under a year, from `months` (month_range): «5 meses», «unos 4 meses», «menos de 1 año»."""
    if ages is None:
        return ""
    age, exact = _age(ages)
    if age == 0:
        return _baby_text(months)
    if exact:
        return ngettext("%(age)s año", "%(age)s años", age) % {"age": age}
    return ngettext("unos %(age)s año", "unos %(age)s años", age) % {"age": age}


def age_caption(ages, months=None):
    """For the videos' captions: «Tenía 29 años», «Tenía unos 30 años», «Tenía 5 meses»."""
    if ages is None:
        return ""
    age, exact = _age(ages)
    if age == 0:
        return _baby_caption(months)
    if exact:
        return ngettext("Tenía %(age)s año", "Tenía %(age)s años", age) % {"age": age}
    return ngettext("Tenía unos %(age)s año", "Tenía unos %(age)s años", age) % {"age": age}


def life_label(person):
    """Under the name: «n. 12 jun 1950» or «1950 – 2010»."""
    birth = date_label(person.birth_date, person.birth_precision)
    death = date_label(person.death_date, person.death_precision)
    if birth and death:
        return f"{birth} – {death}"
    if birth:
        return _("n. %(date)s") % {"date": birth}
    if death:
        return _("† %(date)s") % {"date": death}
    return ""


def years_label(person):
    """In the tree: «1950–2010», «1950–» or «–2010»."""
    birth = birth_period(person)
    death = death_period(person)
    if not birth and not death:
        return ""
    return f"{birth[0].year if birth else ''}–{death[0].year if death else ''}"


def current_age_label(person, today=None):
    """«76 años» (alive) or the age they died at, «murió con 60 años»."""
    today = today or timezone.localdate()
    death = death_period(person)
    if death:
        ages = age_range(person, death)
        if ages is None:
            return ""
        text = age_text(ages, months=month_range(person, death))
        return _("murió con %(age)s") % {"age": text} if text else ""
    now = (today, today)
    return age_text(age_range(person, now), months=month_range(person, now))


# ---------------------------------------------------------------------------
# Proposals
# ---------------------------------------------------------------------------


def accepted_photo_dates(person):
    """Accepted dates of the photos where `person` is (accepted face)."""
    return (
        Photo.objects.visible()
        .filter(faces__person=person, faces__status=Face.Status.ACTIVE, date_value__isnull=False)
        .distinct()
    )


def warnings_for(person, kind, value):
    """Things that do not fit but may be right (the photo may be badly dated)."""
    found = []
    start = value_date(value)
    when = period(start, value["precision"])
    if kind == Kind.PERSON_BIRTH:
        earliest = accepted_photo_dates(person).order_by("date_value").first()
        if earliest is not None and photo_period(earliest)[1] < when[0]:
            found.append(
                _(
                    "%(name)s sale en una foto de %(date)s, antes de esa fecha de nacimiento: "
                    "puede que la foto esté mal datada."
                )
                % {"name": person.shown_name, "date": earliest.date_label()}
            )
    return found


@transaction.atomic
def propose(user, person, which, precision, year, month=None, day=None):
    """Propose `person`'s birth or death date (`which`: "birth" or "death"), voted like a
    photo's date. Returns (proposal, warnings)."""
    from catalog.services import voting

    kind = KINDS[which]
    person = Person.objects.select_for_update().get(pk=person.resolved().pk)
    value = normalize(precision, year, month, day)
    when = period(value_date(value), value["precision"])
    if kind == Kind.PERSON_DEATH:
        birth = birth_period(person)
        if birth and when[1] < birth[0]:
            raise ValidationError(_("El fallecimiento no puede ser anterior al nacimiento."))
    else:
        death = death_period(person)
        if death and death[1] < when[0]:
            raise ValidationError(_("El nacimiento no puede ser posterior al fallecimiento."))
    current = (
        (person.birth_date, person.birth_precision)
        if kind == Kind.PERSON_BIRTH
        else (person.death_date, person.death_precision)
    )
    if current == (value_date(value), value["precision"]):
        raise ValidationError(_("Esa fecha ya está aceptada."))
    warnings = warnings_for(person, kind, value)
    duplicate = next(
        (
            p
            for p in Proposal.objects.filter(person=person, kind=kind, status=Status.OPEN)
            if p.value == value
        ),
        None,
    )
    if duplicate:
        return voting._settle_by_admin(user, voting.cast_vote(user, duplicate, Vote.UP)), warnings
    proposal = Proposal.objects.create(kind=kind, person=person, value=value, author=user)
    Vote.objects.create(proposal=proposal, user=user, value=Vote.UP)
    audit.log(
        user, "proposal.create", proposal, kind=kind, person_id=person.pk, label=proposal.label()
    )
    voting.evaluate(proposal)
    proposal.refresh_from_db()
    return voting._settle_by_admin(user, proposal), warnings


def apply(proposal):
    """An accepted birth or death date goes to the person (voting._accept)."""
    person = Person.objects.select_for_update().get(pk=proposal.person_id)
    start = value_date(proposal.value)
    if proposal.kind == Kind.PERSON_BIRTH:
        person.birth_date, person.birth_precision = start, proposal.value["precision"]
        person.save(update_fields=["birth_date", "birth_precision"])
    else:
        person.death_date, person.death_precision = start, proposal.value["precision"]
        person.save(update_fields=["death_date", "death_precision"])


def open_proposals(person, user):
    from catalog.presenters import with_tally

    return list(
        with_tally(
            Proposal.objects.filter(person=person, kind__in=KINDS.values(), status=Status.OPEN),
            user,
        ).order_by("created_at", "id")
    )


# ---------------------------------------------------------------------------
# Dating photos by who is in them
# ---------------------------------------------------------------------------


def _persons_in(photo):
    return [
        face.person
        for face in Face.objects.filter(
            photo=photo, status=Face.Status.ACTIVE, person__isnull=False
        ).select_related("person")
    ]


def possible_range(photo, persons=None):
    """When the photo can have been taken, by who is in it: {"start", "end", "born",
    "died"} (the persons setting each limit), or None when nobody has dates.

    Not before the latest birth among them (start of its period); not after the earliest
    death (end of its period). Computed on the fly: two light queries per photo.
    """
    persons = _persons_in(photo) if persons is None else persons
    start = end = born = died = None
    for person in persons:
        birth = birth_period(person)
        if birth and (start is None or birth[0] > start):
            start, born = birth[0], person
        death = death_period(person)
        if death and (end is None or death[1] < end):
            end, died = death[1], person
    if start is None and end is None:
        return None
    return {"start": start, "end": end, "born": born, "died": died}


def out_of_range_warning(photo, value):
    """A photo date proposal that does not fit who is in it: «Sonia nació en 1980: ¿seguro
    que es de 1975?», or ""."""
    from catalog.models import date_label as photo_date_label

    found = possible_range(photo)
    if not found:
        return ""
    when = period(
        datetime.date(value["year"], value.get("month", 1), value.get("day", 1)),
        value["precision"],
    )
    if found["start"] and when[1] < found["start"]:
        return _("%(name)s nació en %(birth)s: ¿seguro que es de %(date)s?") % {
            "name": found["born"].shown_name,
            "birth": date_label(found["born"].birth_date, found["born"].birth_precision),
            "date": photo_date_label(value),
        }
    if found["end"] and when[0] > found["end"]:
        return _("%(name)s falleció en %(death)s: ¿seguro que es de %(date)s?") % {
            "name": found["died"].shown_name,
            "death": date_label(found["died"].death_date, found["died"].death_precision),
            "date": photo_date_label(value),
        }
    return ""


def suggestion(photo, today=None):
    """Date suggestion for the date panel of an undated photo, by who is in it:
    {"text", "value"} (value: a year or decade proposal when the range is narrow enough,
    else None), or None. Uses the apparent ages when they are known."""
    from catalog.services import apparent_age

    if photo.date_value:
        return None
    persons = _persons_in(photo)
    estimate = apparent_age.estimate_photo_years(photo, persons)
    if estimate:
        first, last = estimate["years"]
        names = ", ".join(
            _("%(name)s (%(low)s–%(high)s años)")
            % {"name": person.shown_name, "low": low, "high": high}
            for person, low, high in estimate["persons"]
        )
        return {
            "text": _("Hacia %(first)s–%(last)s, por la edad de %(names)s")
            % {"first": first, "last": last, "names": names},
            "value": _range_value(first, last),
        }
    found = possible_range(photo, persons)
    if not found:
        return None
    today = today or timezone.localdate()
    first = found["start"].year if found["start"] else None
    last = (found["end"] or today).year
    if first is None:
        text = _("No después de %(last)s, por quién sale") % {"last": last}
        return {"text": text, "value": None}
    text = _("Entre %(first)s y %(last)s, por quién sale") % {"first": first, "last": last}
    return {"text": text, "value": _range_value(first, last)}


def _range_value(first, last):
    """A year (range of one year) or a decade (within one decade) to propose, or None."""
    if first == last:
        return {"precision": Photo.DatePrecision.YEAR, "year": first}
    if first // 10 == last // 10:
        return {"precision": Photo.DatePrecision.DECADE, "year": first // 10 * 10}
    return None


def photo_when(photo):
    """The photo's date inside a sentence: «1975», «12/06/1985», «la década de 1980»."""
    if photo.date_precision == Photo.DatePrecision.DECADE:
        return _("la década de %(decade)s") % {"decade": photo.decade}
    return photo.date_label()


def incoherent_photos():
    """[(photo, reason)]: photos whose accepted date is out of their possible range."""
    from catalog.models import LifeDateReview

    reviewed = set(LifeDateReview.objects.values_list("photo_id", flat=True))
    faces = (
        Face.objects.filter(
            status=Face.Status.ACTIVE,
            photo__discarded=False,
            photo__scan__reviewed=True,
            photo__date_value__isnull=False,
        )
        .filter(Q(person__birth_date__isnull=False) | Q(person__death_date__isnull=False))
        .select_related("person", "photo")
        .order_by("photo_id")
    )
    found = []
    for face in faces:
        photo, person = face.photo, face.person
        if photo.pk in reviewed:
            continue
        when = photo_period(photo)
        birth, death = birth_period(person), death_period(person)
        reason = ""
        if birth and when[1] < birth[0]:
            reason = _("Sale %(name)s (nacimiento: %(birth)s) en una foto de %(date)s") % {
                "name": person.shown_name,
                "birth": date_label(person.birth_date, person.birth_precision),
                "date": photo_when(photo),
            }
        elif death and when[0] > death[1]:
            reason = _("Sale %(name)s (fallecimiento: %(death)s) en una foto de %(date)s") % {
                "name": person.shown_name,
                "death": date_label(person.death_date, person.death_precision),
                "date": photo_when(photo),
            }
        if reason and not any(p.pk == photo.pk for p, _r in found):
            found.append((photo, reason))
    return found


def possible_in_decade(decade, user=None):
    """Undated photos whose possible range falls within the decade (gallery hint)."""
    first, last = datetime.date(decade, 1, 1), datetime.date(decade + 9, 12, 31)
    candidates = (
        Face.objects.filter(
            status=Face.Status.ACTIVE,
            photo__discarded=False,
            photo__scan__reviewed=True,
            photo__date_value__isnull=True,
            person__isnull=False,
        )
        .filter(Q(person__birth_date__isnull=False) | Q(person__death_date__isnull=False))
        .values_list("photo_id", flat=True)
        .distinct()
    )
    found = []
    for photo in Photo.objects.filter(pk__in=list(candidates)):
        bounds = possible_range(photo)
        if not bounds:
            continue
        start = bounds["start"] or datetime.date(1800, 1, 1)
        end = bounds["end"] or timezone.localdate()
        if first <= start and end <= last:
            found.append(photo.pk)
    return found


def parent_too_young(parent, child):
    """Warning (never blocking) when a parent would be under 12 when the child was born."""
    parent_birth, child_birth = birth_period(parent), birth_period(child)
    if not parent_birth or not child_birth:
        return ""
    if years_between(parent_birth[0], child_birth[1]) < MIN_PARENT_AGE:
        return _(
            "%(parent)s tendría menos de %(age)s años al nacer %(child)s: revisa las fechas "
            "o el parentesco."
        ) % {"parent": parent.shown_name, "age": MIN_PARENT_AGE, "child": child.shown_name}
    return ""


# ---------------------------------------------------------------------------
# Birthdays
# ---------------------------------------------------------------------------


def birthday_matches(person, day):
    """Is `day` this person's birthday? (29 February: the 28th in other years.)"""
    if person.birth_precision != LifePrecision.DAY or person.birth_date is None:
        return False
    birth = person.birth_date
    if (birth.month, birth.day) == (2, 29) and not calendar.isleap(day.year):
        return (day.month, day.day) == (2, 28)
    return (birth.month, birth.day) == (day.month, day.day)


def birthdays_on(day, *, deceased=True, pets=False, exclude=()):
    """Active persons whose birthday is `day` (precision day)."""
    persons = Person.objects.active().filter(
        birth_precision=LifePrecision.DAY, birth_date__isnull=False, is_provisional=False
    )
    if not deceased:
        persons = persons.filter(death_date__isnull=True)
    if not pets:
        persons = persons.filter(is_pet=False)
    persons = persons.exclude(pk__in=list(exclude))
    return [p for p in persons if birthday_matches(p, day)]


def age_on(person, day):
    """Age that `person` turns (or would turn) on `day`."""
    return years_between(person.birth_date, day) if person.birth_date else None


def upcoming_birthdays(today, days, **filters):
    """[(day, person, age)] for the next `days` days after today."""
    found = []
    for offset in range(1, days + 1):
        day = today + datetime.timedelta(days=offset)
        found += [(day, person, age_on(person, day)) for person in birthdays_on(day, **filters)]
    return found
