"""Family anecdotes (docs/spec/anecdotes.md): written, about one to four persons, and played
in the quiz with the protagonists' names hidden.

Not voted: an anecdote is the memory of whoever tells it. Anyone can report that the
protagonists are wrong; while a report is open the anecdote is out of the quiz.
"""

import datetime
import logging
import re
import unicodedata

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q, Subquery
from django.utils import timezone
from django.utils.translation import gettext as _

from accounts.services import audit
from catalog.models import (
    Anecdote,
    AnecdoteGuess,
    AnecdoteReport,
    AnecdoteSeen,
    Person,
    Photo,
)
from catalog.services import names, vetoes

logger = logging.getLogger("catalog")

TEXT_MIN, TEXT_MAX = 40, 1500
REASON_MAX = 300
MASK = "███"

POINTS = ("anecdote", 10)  # per anecdote of at least POINTS_MIN_CHARS characters
POINTS_MIN_CHARS = 100
POINTS_PER_DAY = 3
GUESSED = ("anecdote_guessed", 1)  # to the author, each time someone guesses it
GUESSED_MAX = 5
PERSON_SEEN_DAYS = 30  # read on a person's page: out of that user's quiz for a while
REPORT_DAYS = 14  # an open report without the author's answer goes to the administrators

# Words of a name that are not hidden on their own: «María José de la Cruz».
PARTICLES = names.PARTICLES | {"da", "das", "do", "dos", "van", "von", "der", "di"}
# Names that are also common words: only hidden with a capital initial, so «una rosa»
# stays and «Rosa» goes. Compared with names.name_key.
COMMON_WORDS = {
    names.name_key(word)
    for word in (
        "Rosa Pilar Luz Paz Sol Flor Blanca Nieves Rocío Aurora Gloria Victoria Mercedes "
        "Dolores Consuelo Amparo Esperanza Cruz Ángeles Socorro Remedios Milagros Estrella "
        "Alegría Salud Fe Caridad Concepción Asunción Encarnación Purificación Soledad "
        "Moreno Blanco Rubio Calvo Castillo Molina Romero León Lobo Toro Serrano Pastor "
        "Prado Campo Iglesias Rey Delgado Gallego Cordero Herrero Ferrero Guerra Santos "
        "Bueno Vega Campos Flores Cano Peña Rico Mora Medina Rojo Pardo Leal Bravo Franco"
    ).split()
}


# ---------------------------------------------------------------------------
# Hiding the protagonists' names
# ---------------------------------------------------------------------------


def _fold(text):
    """(folded text, original index of each folded character): no accents, no case."""
    folded, positions = [], []
    for index, char in enumerate(text):
        for part in unicodedata.normalize("NFKD", char):
            if unicodedata.combining(part):
                continue
            for out in part.casefold():
                folded.append(out)
                positions.append(index)
    return "".join(folded), positions


def game_enabled():
    """Anecdotes as a guessing game (ANECDOTE_GAME): quiz, questions, hidden names and
    riddle videos. Off (the default), they are stories to watch, nothing hidden. The only
    place that reads the setting."""
    from django.conf import settings

    return bool(getattr(settings, "ANECDOTE_GAME", False))


def terms_for(person, nicknames=None):
    """What gives `person` away: full name, honorific + name, each word of the name and
    every nickname."""
    found = {person.display_name, person.shown_name}
    found.update(
        word
        for word in person.display_name.split()
        if names.name_key(word) not in PARTICLES and len(word) > 1
    )
    if nicknames is None:
        nicknames = list(person.nicknames.values_list("text", flat=True))
    found.update(nicknames)
    return {term.strip() for term in found if term and term.strip()}


def mask(text, protagonists):
    """`text` with every mention of the protagonists replaced by «███»."""
    from catalog.models import PersonNickname

    ids = [person.pk for person in protagonists]
    nicknames = {}
    for person_id, nickname in PersonNickname.objects.filter(person_id__in=ids).values_list(
        "person_id", "text"
    ):
        nicknames.setdefault(person_id, []).append(nickname)
    terms = set()
    for person in protagonists:
        terms |= terms_for(person, nicknames.get(person.pk, []))
    for start, end in sorted(spans(text, terms), reverse=True):
        text = text[:start] + MASK + text[end:]
    return text


def spans(text, terms):
    """(start, end) of every mention of `terms` in `text`, as whole words, without accents
    or case, the longest terms first; names that are common words only with a capital."""
    folded, positions = _fold(text)
    taken = []  # (start, end) in `text`, longest terms first
    for term in sorted(terms, key=lambda t: (-len(t), t)):
        key = _fold(term)[0]
        common = " " not in term and names.name_key(term) in COMMON_WORDS
        pattern = re.compile(rf"(?<!\w){re.escape(key)}(?!\w)")
        for match in pattern.finditer(folded):
            start = positions[match.start()]
            end = positions[match.end() - 1] + 1
            if common and not text[start].isupper():
                continue
            if any(start < other_end and other_start < end for other_start, other_end in taken):
                continue
            taken.append((start, end))
    return taken


def mask_everyone(text, protagonists):
    """What is sent to a text AI: the protagonists hidden as in the game and, besides,
    anyone of the catalogue written as a name (with its capital): full names, each word of
    them and nicknames. Never shown to players, for whom other names are fair clues."""
    from catalog.models import PersonNickname

    text = mask(text, protagonists)
    terms = set()
    for name in (
        Person.objects.active().filter(is_provisional=False).values_list("display_name", flat=True)
    ):
        terms.add(name)
        terms.update(
            word for word in name.split() if names.name_key(word) not in PARTICLES and len(word) > 1
        )
    terms.update(PersonNickname.objects.values_list("text", flat=True))
    terms = {term.strip() for term in terms if term and term.strip()}
    found = [(start, end) for start, end in spans(text, terms) if text[start].isupper()]
    for start, end in sorted(found, reverse=True):
        text = text[:start] + MASK + text[end:]
    return text


def masked(anecdote):
    return mask(anecdote.text, list(anecdote.protagonists.all()))


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


def can_change(user, anecdote):
    return bool(user and user.is_authenticated) and (
        user.is_catalog_admin or anecdote.author_id == user.pk
    )


def _persons(ids):
    ids = [int(pk) for pk in ids if str(pk).isdigit()]
    found = []
    for person in Person.objects.filter(pk__in=ids):
        person = person.resolved()
        if person not in found and not person.is_provisional:
            found.append(person)
    return found


def clean(protagonist_ids, text, era_year=None, era_precision="", told_by_id=None, photo_id=None):
    """Validated values of an anecdote. Raises ValidationError with a message per field."""
    errors = {}
    protagonists = _persons(protagonist_ids)
    if not protagonists:
        errors["protagonists"] = _("Elige al menos un protagonista.")
    text = " ".join(line.strip() for line in str(text or "").strip().splitlines()).strip()
    text = re.sub(r" {2,}", " ", text)
    if len(text) < TEXT_MIN:
        errors["text"] = _("Cuéntala con algo más de detalle: al menos %(min)d caracteres.") % {
            "min": TEXT_MIN
        }
    elif len(text) > TEXT_MAX:
        errors["text"] = _("Como mucho %(max)d caracteres.") % {"max": TEXT_MAX}
    year, precision = None, ""
    if era_year not in (None, ""):
        try:
            year = int(era_year)
        except (TypeError, ValueError):
            errors["era"] = _("Año no válido.")
        else:
            if not 1800 <= year <= timezone.localdate().year:
                errors["era"] = _("Año fuera de rango.")
            precision = (
                Anecdote.EraPrecision.DECADE
                if era_precision == Anecdote.EraPrecision.DECADE
                else Anecdote.EraPrecision.YEAR
            )
            if precision == Anecdote.EraPrecision.DECADE:
                year = year // 10 * 10
    told_by = None
    if told_by_id not in (None, ""):
        found = _persons([told_by_id])
        if not found:
            errors["told_by"] = _("Elige quién la cuenta.")
        else:
            told_by = found[0]
    photo = None
    if photo_id not in (None, ""):
        if str(photo_id).isdigit():
            photo = Photo.objects.visible().filter(pk=photo_id).first()
        if photo is None:
            errors["photo"] = _("La foto ya no existe.")
    if errors:
        raise ValidationError(errors)
    return {
        "protagonists": protagonists,
        "text": text,
        "era_year": year,
        "era_precision": precision,
        "told_by": told_by,
        "photo": photo,
    }


@transaction.atomic
def create(user, **values):
    """A new anecdote by `user`. values: the output of clean()."""
    protagonists = values.pop("protagonists")
    anecdote = Anecdote.objects.create(author=user, **values)
    anecdote.protagonists.set(protagonists)
    audit.log(user, "anecdote.create", anecdote, protagonists=[p.pk for p in protagonists])
    _award_or_revoke(anecdote)
    # Its title (and game question) and its tone come later from the worker: publishing
    # never waits for the AI. Only the title or the question of the current mode is asked
    # for; the other stays pending.
    from catalog.services import anecdote_mood, anecdote_question, anecdote_title

    anecdote_question.queue(anecdote)
    anecdote_title.queue(anecdote)
    anecdote_mood.queue(anecdote)
    return anecdote


@transaction.atomic
def edit(user, anecdote, **values):
    if not can_change(user, anecdote):
        raise PermissionDenied
    protagonists = values.pop("protagonists")
    for field, value in values.items():
        setattr(anecdote, field, value)
    anecdote.save()
    anecdote.protagonists.set(protagonists)
    audit.log(user, "anecdote.edit", anecdote, protagonists=[p.pk for p in protagonists])
    _award_or_revoke(anecdote)
    from catalog.services import anecdote_mood, anecdote_question, anecdote_title

    anecdote_question.text_changed(anecdote)
    anecdote_title.text_changed(anecdote)
    anecdote_mood.text_changed(anecdote)
    from catalog.services import narration

    narration.realign(anecdote)  # the subtitles follow the new text (anecdote-videos.md)
    return anecdote


@transaction.atomic
def delete(user, anecdote):
    from gamification.services import scoring

    if not can_change(user, anecdote):
        raise PermissionDenied
    audit.log(user, "anecdote.delete", anecdote, text=anecdote.text[:80])
    scoring.revoke(anecdote, [POINTS[0]])
    for guess in anecdote.guesses.all():
        scoring.revoke(guess, [GUESSED[0]])
    anecdote.delete()


def _award_or_revoke(anecdote):
    """+10 to the author for a long enough anecdote, 3 a day at most; taken back when it
    gets shorter (or is deleted)."""
    from gamification.models import ScoreEvent
    from gamification.services import scoring

    author = anecdote.author
    if author is None:
        return
    if len(anecdote.text) < POINTS_MIN_CHARS:
        scoring.revoke(anecdote, [POINTS[0]])
        return
    events = ScoreEvent.objects.filter(user=author, reason=POINTS[0])
    if events.filter(ref_type="catalog.anecdote", ref_id=str(anecdote.pk)).exists():
        return
    today = timezone.localdate()
    start = timezone.make_aware(datetime.datetime.combine(today, datetime.time.min))
    if events.filter(created_at__gte=start).count() >= POINTS_PER_DAY:
        return
    scoring.safe(scoring.award)(author, *POINTS, anecdote)


# ---------------------------------------------------------------------------
# Who sees what
# ---------------------------------------------------------------------------


def _vetoed_q(user):
    hidden = vetoes.vetoed_ids(user)
    return Q(protagonists__in=hidden) if hidden else Q(pk__in=[])


def visible_for(user):
    """Anecdotes the user may see: none with a protagonist they vetoed."""
    return (
        Anecdote.objects.exclude(pk__in=Anecdote.objects.filter(_vetoed_q(user)).values("pk"))
        .select_related("author", "told_by", "photo")
        .prefetch_related("protagonists")
    )


def playable_for(user):
    """Anecdotes `user` can play, unseen first, then the ones seen longest ago.

    Never their own ones, hidden ones, ones with an open report or a vetoed protagonist,
    nor the ones read on a person's page in the last PERSON_SEEN_DAYS days. The ones
    where the player is a protagonist do come in.
    """
    recent = timezone.now() - datetime.timedelta(days=PERSON_SEEN_DAYS)
    seen = AnecdoteSeen.objects.filter(user=user, anecdote=OuterRef("pk"))
    return (
        visible_for(user)
        .filter(hidden_from_quiz=False)
        .exclude(author=user)
        .exclude(reports__status=AnecdoteReport.Status.OPEN)
        .exclude(Exists(seen.filter(source=AnecdoteSeen.Source.PERSON, seen_at__gte=recent)))
        .annotate(last_seen=Subquery(seen.values("seen_at")[:1]))
        .order_by(models_nulls_first("last_seen"), "created_at", "pk")
        .distinct()
    )


def models_nulls_first(field):
    from django.db.models import F

    return F(field).asc(nulls_first=True)


def revealed_ids(user, anecdote_ids=None):
    """Anecdotes `user` may read complete on the page: their own and the ones they have
    seen (played, revealed or read on a person's page)."""
    own = Anecdote.objects.filter(author=user)
    seen = AnecdoteSeen.objects.filter(user=user)
    if anecdote_ids is not None:
        own, seen = own.filter(pk__in=anecdote_ids), seen.filter(anecdote_id__in=anecdote_ids)
    return set(own.values_list("pk", flat=True)) | set(seen.values_list("anecdote_id", flat=True))


def mark_seen(user, anecdotes, source, solved=False):
    """`user` has seen these anecdotes. A solved one stays solved."""
    now = timezone.now()
    for anecdote in anecdotes:
        seen, created = AnecdoteSeen.objects.get_or_create(
            user=user,
            anecdote=anecdote,
            defaults={"source": source, "solved": solved, "seen_at": now},
        )
        if not created:
            seen.source, seen.seen_at = source, now
            seen.solved = seen.solved or solved
            seen.save(update_fields=["source", "seen_at", "solved"])


def answered(user, anecdote, right):
    """A quiz answer: seen (solved if right) and, if right, a point to the author."""
    from gamification.services import scoring

    mark_seen(user, [anecdote], AnecdoteSeen.Source.QUIZ, solved=right)
    if not right or anecdote.author is None or anecdote.author_id == user.pk:
        return
    guess, created = AnecdoteGuess.objects.get_or_create(anecdote=anecdote, user=user)
    if created and anecdote.guesses.count() <= GUESSED_MAX:
        scoring.safe(scoring.award)(anecdote.author, *GUESSED, guess)


# ---------------------------------------------------------------------------
# Reports and privacy
# ---------------------------------------------------------------------------


def report(user, anecdote, reason):
    reason = " ".join(str(reason or "").split())[:REASON_MAX]
    if not reason:
        raise ValidationError(_("Cuenta brevemente qué está mal."))
    if anecdote.author_id == user.pk:
        raise ValidationError(_("Es tu anécdota: puedes corregirla tú."))
    found, created = AnecdoteReport.objects.get_or_create(
        anecdote=anecdote,
        user=user,
        status=AnecdoteReport.Status.OPEN,
        defaults={"reason": reason},
    )
    if created:
        audit.log(user, "anecdote.report", anecdote, reason=reason)
        _tell_author(anecdote)
    return found


def _tell_author(anecdote):
    """Push to the author, right away and without names (docs/spec/anecdotes.md)."""
    from django.urls import reverse
    from django.utils import translation

    from notifications.models import NotificationSettings, PushSubscription
    from notifications.services import payloads, push

    author = anecdote.author
    if author is None or not push.is_enabled():
        return
    if not NotificationSettings.for_user(author).anecdotes:
        return
    url = reverse("anecdote_detail", args=[anecdote.pk])
    for subscription in PushSubscription.objects.filter(user=author):
        with translation.override(subscription.language):
            payload = payloads.build(
                "anecdotes",
                _("Alguien cree que los protagonistas de tu anécdota no son correctos."),
                url,
                "phototag-anecdote-report",
            )
        try:
            push.send(subscription, payload)
        except Exception:
            logger.exception("event=anecdote_report_push_failed anecdote=%s", anecdote.pk)


def open_reports(anecdote):
    return anecdote.reports.filter(status=AnecdoteReport.Status.OPEN)


def can_decide(user, anecdote):
    """The author decides on reports; an administrator too."""
    return bool(user and user.is_authenticated) and (
        user.is_catalog_admin or anecdote.author_id == user.pk
    )


@transaction.atomic
def correct(user, anecdote, protagonist_ids):
    """New protagonists: every open report is resolved."""
    if not can_decide(user, anecdote):
        raise PermissionDenied
    values = clean(protagonist_ids, anecdote.text)
    anecdote.protagonists.set(values["protagonists"])
    _close_reports(user, anecdote, AnecdoteReport.Status.RESOLVED)


@transaction.atomic
def keep(user, anecdote):
    """The protagonists are right: every open report is dismissed."""
    if not can_decide(user, anecdote):
        raise PermissionDenied
    _close_reports(user, anecdote, AnecdoteReport.Status.DISMISSED)


def _close_reports(user, anecdote, status):
    closed = open_reports(anecdote).update(status=status, resolved_at=timezone.now())
    if closed:
        audit.log(user, "anecdote.report_resolve", anecdote, status=status)


def for_administrators():
    """Anecdotes with a report the author has not answered in REPORT_DAYS days, or whose
    author is gone."""
    limit = timezone.now() - datetime.timedelta(days=REPORT_DAYS)
    late = Q(reports__status=AnecdoteReport.Status.OPEN) & (
        Q(reports__created_at__lte=limit) | Q(author__isnull=True) | Q(author__is_active=False)
    )
    return (
        Anecdote.objects.filter(late)
        .distinct()
        .select_related("author")
        .prefetch_related("protagonists", "reports")
    )


def can_hide(user, anecdote):
    """Whoever is a protagonist («Soy yo») can take it out of the quiz; administrators too."""
    if not (user and user.is_authenticated):
        return False
    if user.is_catalog_admin:
        return True
    person_id = getattr(getattr(user, "person", None), "pk", None)
    return bool(person_id) and anecdote.protagonists.filter(pk=person_id).exists()


def hide_from_quiz(user, anecdote, hidden=True):
    if not can_hide(user, anecdote):
        raise PermissionDenied
    if anecdote.hidden_from_quiz != hidden:
        anecdote.hidden_from_quiz = hidden
        anecdote.save(update_fields=["hidden_from_quiz", "updated_at"])
        audit.log(user, "anecdote.hide_from_quiz", anecdote, hidden=hidden)


# ---------------------------------------------------------------------------
# Photos to pick from: those of the chosen protagonists
# ---------------------------------------------------------------------------

PHOTO_CHOICES = 48


def photos_of(protagonist_ids, user, event_type_id=None):
    """Photos where any of the protagonists is (accepted), newest first, without the ones
    the user should not see."""
    from catalog.models import Face, PhotoEvent

    ids = [int(pk) for pk in protagonist_ids if str(pk).isdigit()]
    if not ids:
        return Photo.objects.none()
    photos = Photo.objects.visible().filter(
        pk__in=Face.objects.filter(person_id__in=ids, status=Face.Status.ACTIVE).values("photo_id")
    )
    hidden = vetoes.vetoed_ids(user)
    if hidden:
        photos = photos.exclude(pk__in=Face.objects.filter(person_id__in=hidden).values("photo_id"))
    if event_type_id and str(event_type_id).isdigit():
        photos = photos.filter(
            pk__in=PhotoEvent.objects.filter(event_type_id=event_type_id).values("photo_id")
        )
    return photos.order_by("-date_value", "-pk")
