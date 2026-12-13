"""The new Inicio (docs/spec/home.md): first a memory; then, what can I do today.

Nothing heavy is computed when Inicio opens: the memory is chosen once per user and day
(HomeMemory), the faces that repeat come from the worker's ranking (UnnamedFaceGroup), and
what everyone shares (progress, the week, the decades) is cached for a few minutes.
"""

import datetime
import logging
import random
from urllib.parse import urlencode

import numpy as np
from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError
from django.db.models import Count, Exists, OuterRef, Q
from django.db.models.functions import ExtractYear
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from catalog.models import (
    Face,
    HomeMemory,
    NowPhoto,
    Photo,
    PhotoEvent,
    PhotoStory,
    Proposal,
    UnnamedFaceGroup,
)
from catalog.services import focal, vetoes

logger = logging.getLogger("catalog")

MEMORY_REPEAT_DAYS = 60
NOW_NEW_DAYS = 7
FACE_GROUPS = 30  # ranking kept by the worker
CACHE_SECONDS = 600
SHOWN_FACES = 3


def _today():
    return timezone.localdate()


# ---------------------------------------------------------------------------
# Recuerdo del día
# ---------------------------------------------------------------------------


def _hidden_photos(user):
    """Photos with a person `user` vetoed (never a memory for them)."""
    hidden = vetoes.vetoed_ids(user)
    if not hidden:
        return Photo.objects.none().values("pk")
    return Face.objects.filter(person_id__in=hidden, status=Face.Status.ACTIVE).values("photo_id")


def _candidates(user, today):
    known = Face.objects.filter(
        photo=OuterRef("pk"), status=Face.Status.ACTIVE, person__isnull=False
    )
    recent = HomeMemory.objects.filter(
        user=user, shown_on__gt=today - datetime.timedelta(days=MEMORY_REPEAT_DAYS)
    ).values("photo_id")
    return (
        Photo.objects.visible()
        .filter(status=Photo.Status.CATALOGED, date_value__isnull=False)
        .filter(Exists(known))
        .exclude(pk__in=_hidden_photos(user))
        .exclude(pk__in=recent)
        .annotate(
            known_faces=Count(
                "faces",
                filter=Q(faces__status=Face.Status.ACTIVE, faces__person__isnull=False),
                distinct=True,
            ),
            told=Exists(
                PhotoStory.objects.filter(photo=OuterRef("pk"), status=PhotoStory.Status.READY)
            ),
            in_event=Exists(_events(OuterRef("pk"))),
        )
    )


def _events(photo):
    """The photo's events that have a page (a description: «Cumpleaños de Yolanda»)."""
    return PhotoEvent.objects.filter(photo=photo).exclude(description_key="")


def _choose(rows, today, rng):
    """Same day and month in other years, else the same month, else any; weighted by the
    faces identified, sharpness and having a story, and three times as likely when it is
    from an event (a memory to walk into)."""
    exact = Photo.DatePrecision.EXACT
    same_day = [
        r
        for r in rows
        if r.date_precision == exact
        and (r.date_value.month, r.date_value.day) == (today.month, today.day)
        and r.date_value.year < today.year
    ]
    same_month = [
        r for r in rows if r.date_precision == exact and r.date_value.month == today.month
    ]
    pool = same_day or same_month or rows
    if not pool:
        return None
    weights = [
        (1 + min(r.known_faces, 6) + 3 * (r.sharpness or 0) + 3 * r.told)
        * (3 if getattr(r, "in_event", False) else 1)
        for r in pool
    ]
    return rng.choices(pool, weights=weights, k=1)[0]


def _new_then_and_now(user, today):
    since = timezone.now() - datetime.timedelta(days=NOW_NEW_DAYS)
    shown = HomeMemory.objects.filter(user=user, now_photo__isnull=False).values("now_photo_id")
    return (
        NowPhoto.objects.filter(
            status=NowPhoto.Status.READY,
            photo__discarded=False,
            photo__scan__reviewed=True,
            created_at__gte=since,
        )
        .exclude(pk__in=shown)
        .exclude(photo_id__in=_hidden_photos(user))
        .order_by("-created_at")
        .first()
    )


def _remember(user, today, photo, now_photo=None):
    try:
        return HomeMemory.objects.create(
            user=user, photo=photo, shown_on=today, now_photo=now_photo
        )
    except IntegrityError:  # chosen at the same time by another request
        return HomeMemory.objects.get(user=user, shown_on=today)


def memory_for(user, today=None):
    """Today's memory for `user` (stable for the day): a dict for the template, or None
    when nothing is catalogued yet."""
    today = today or _today()
    found = (
        HomeMemory.objects.filter(user=user, shown_on=today)
        .select_related("photo__scan", "now_photo")
        .first()
    )
    if found is None or not found.photo.in_catalog:
        if found is not None:
            found.delete()
        now = _new_then_and_now(user, today)
        if now is not None:
            found = _remember(user, today, now.photo, now)
        else:
            rng = random.Random(f"{user.pk}-{today.isoformat()}")
            chosen = _choose(list(_candidates(user, today)), today, rng)
            if chosen is None:
                return _first_memory(user)
            found = _remember(user, today, chosen)
    key = (
        f"home:memory:{user.pk}:{today.isoformat()}:{found.photo_id}"
        f":{found.photo.image_version}:{user.veto_version}"
    )
    return cache.get_or_set(
        key, lambda: describe(found.photo, user, today, now_photo=found.now_photo), CACHE_SECONDS
    )


def _first_memory(user):
    """A new installation: the newest catalogued photo, «Vuestro primer recuerdo»."""
    photo = (
        Photo.objects.visible()
        .filter(status=Photo.Status.CATALOGED)
        .exclude(pk__in=_hidden_photos(user))
        .order_by("-pk")
        .first()
    )
    if photo is None:
        return None
    return describe(photo, user, _today(), first=True)


def describe(photo, user, today, now_photo=None, first=False):
    """What the memory card says: when, what, who."""
    from catalog.models import Location
    from catalog.services.avatars import avatar_faces

    when = ""
    if photo.date_value:
        year = photo.date_value.year
        if photo.date_precision == Photo.DatePrecision.DECADE:
            when = decade_label(photo.decade)
        elif year < today.year:
            years = today.year - year
            when = ngettext(
                "Hace %(count)d año · %(year)d", "Hace %(count)d años · %(year)d", years
            ) % {"count": years, "year": year}
        else:
            when = str(year)
    # The memory is the photo's event: the first one with a page, else the first one.
    event = (
        _events(photo).select_related("event_type").first()
        or PhotoEvent.objects.filter(photo=photo).select_related("event_type").first()
    )
    title = ""
    if event is not None:
        title = event.description or event.event_type.localized_name
    elif photo.location_id:
        title = Location.objects.filter(pk=photo.location_id).values_list("name", flat=True).first()
    hidden = vetoes.vetoed_ids(user)
    people = []
    for face in (
        Face.objects.filter(photo=photo, status=Face.Status.ACTIVE, person__isnull=False)
        .select_related("person")
        .order_by("x")
    ):
        person = face.person.resolved()
        if person.pk not in hidden and person not in people:
            people.append(person)
    avatars = avatar_faces([p.pk for p in people[:SHOWN_FACES]])
    names = [p.shown_name for p in people]
    if len(names) > SHOWN_FACES:
        who = ngettext("%(names)s y %(count)d más", "%(names)s y %(count)d más", len(names) - 2) % {
            "names": ", ".join(names[:2]),
            "count": len(names) - 2,
        }
    elif len(names) > 1:
        who = _("%(names)s y %(last)s") % {"names": ", ".join(names[:-1]), "last": names[-1]}
    else:
        who = names[0] if names else ""
    return {
        "photo": photo,
        "when": when,
        "title": title,
        "people": [(p, avatars.get(p.pk)) for p in people[:SHOWN_FACES]],
        "who": who,
        "all_names": ", ".join(names),
        "now_photo": now_photo,
        "first": first,
        "url": memory_url(photo, event),
        "focal": focal.css(focal.focal_point(photo, user)),
        "portrait": photo.height > photo.width,
    }


def memory_url(photo, event):
    """Where «Ver recuerdo» leads: the page of the photo's event, opened from the memory
    (its photo first on the cover, back to Inicio); without one, the photo moving only
    through the photos of its exact day, or alone (docs/spec/home.md)."""
    if event is not None and event.description_key:
        query = {"d": event.description.strip(), "from": "memory", "photo": photo.pk}
        return f"{reverse('event_detail', args=[event.event_type_id])}?{urlencode(query)}"
    same_day = (
        photo.date_precision == Photo.DatePrecision.EXACT
        and photo.date_value is not None
        and Photo.objects.visible()
        .filter(date_value=photo.date_value, date_precision=Photo.DatePrecision.EXACT)
        .exclude(pk=photo.pk)
        .exists()
    )
    nav = f"same_day={photo.pk}" if same_day else f"only={photo.pk}"
    return f"{reverse('photo_detail', args=[photo.pk])}?{urlencode({'g': nav})}"


# ---------------------------------------------------------------------------
# Tu siguiente paso
# ---------------------------------------------------------------------------

SKIP_KEY = "home_skipped"


def skipped(session, today=None):
    today = (today or _today()).isoformat()
    data = session.get(SKIP_KEY) or {}
    return set(data.get("items", [])) if data.get("day") == today else set()


def skip(session, item, today=None):
    today = (today or _today()).isoformat()
    items = skipped(session) | {item}
    session[SKIP_KEY] = {"day": today, "items": sorted(items)}


def _missing(photo):
    """«Le falta el evento y la fecha»: what keeps a photo from being catalogued."""
    parts = []
    if not PhotoEvent.objects.filter(photo=photo).exists():
        parts.append(_("el evento"))
    if not photo.date_value:
        parts.append(_("la fecha"))
    if not photo.location_id:
        parts.append(_("la ubicación"))
    unnamed = photo.faces.filter(
        status=Face.Status.ACTIVE, person__isnull=True, ignored=False
    ).count()
    if unnamed:
        parts.append(
            ngettext("el nombre de %(count)d cara", "el nombre de %(count)d caras", unnamed)
            % {"count": unnamed}
        )
    if not parts:
        return _("Le faltan votos para quedar catalogada")
    if len(parts) == 1:
        listed = parts[0]
    else:
        listed = _("%(names)s y %(last)s") % {"names": ", ".join(parts[:-1]), "last": parts[-1]}
    return _("Le falta %(what)s") % {"what": listed}


def next_step(user, skipped_items=()):
    """The one action that helps most now, with a concrete picture."""
    from catalog.services import questions

    skipped_items = set(skipped_items)
    asked = (
        questions._for_me(user).select_related("photo__scan", "face").order_by("-created_at", "-pk")
    )
    for question in asked[:10]:
        if f"q{question.pk}" not in skipped_items and question.photo.in_catalog:
            return {"kind": "question", "key": f"q{question.pk}", "question": question}

    open_identity = Proposal.objects.filter(
        face=OuterRef("face_id"),
        kind=Proposal.Kind.FACE_IDENTITY,
        status=Proposal.Status.OPEN,
    )
    hidden_photos = _hidden_photos(user)
    groups = (
        UnnamedFaceGroup.objects.filter(
            face__person__isnull=True,
            face__ignored=False,
            face__status=Face.Status.ACTIVE,
            face__photo__discarded=False,
            face__photo__scan__reviewed=True,
        )
        .exclude(Exists(open_identity))
        .exclude(face__photo_id__in=hidden_photos)
        .select_related("face__photo")
    )
    for group in groups[:FACE_GROUPS]:
        if f"f{group.face_id}" not in skipped_items:
            face = group.face
            return {
                "kind": "face",
                "key": f"f{face.pk}",
                "face": face,
                "photo": face.photo,
                "box": face.as_percent(),
                "count": group.photo_count,
            }

    pending = (
        Photo.objects.visible()
        .exclude(status=Photo.Status.CATALOGED)
        .exclude(pk__in=hidden_photos)
        .order_by("pk")
    )
    skipped_photos = [int(k[1:]) for k in skipped_items if k.startswith("p")]
    photo = pending.exclude(pk__in=skipped_photos).first()
    if photo is not None:
        return {"kind": "photo", "key": f"p{photo.pk}", "photo": photo, "missing": _missing(photo)}
    return {"kind": "game", "key": "game"}


def votes_waiting(user):
    from catalog.services.voting import pending_for_user

    return pending_for_user(user).exclude(author=user).count()


# ---------------------------------------------------------------------------
# Faces without a name that repeat (worker)
# ---------------------------------------------------------------------------


def refresh_unnamed_groups(now=None):
    """Worker, nightly and after each scan: for every face without a name (nor an open
    identity proposal), how many other photos have a face without a name that looks like
    it (cosine similarity ≥ FACE_MATCH_THRESHOLD). Keeps the top FACE_GROUPS."""
    from catalog.services.similarity import _unknown_faces

    now = now or timezone.now()
    open_identity = Proposal.objects.filter(
        face=OuterRef("pk"), kind=Proposal.Kind.FACE_IDENTITY, status=Proposal.Status.OPEN
    )
    rows = list(
        _unknown_faces()
        .filter(ignored=False)  # never suggested (docs/spec/delete-persons.md)
        .exclude(Exists(open_identity))
        .values_list("pk", "photo_id", "embedding")
    )
    if len(rows) < 2:
        UnnamedFaceGroup.objects.all().delete()
        return 0
    ids = [pk for pk, _photo, _vector in rows]
    photos = np.array([photo for _pk, photo, _vector in rows])
    vectors = np.stack(
        [np.frombuffer(bytes(vector), dtype=np.float32) for _pk, _photo, vector in rows]
    )
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    vectors = vectors / np.where(norms == 0, 1, norms)
    similar = (vectors @ vectors.T) >= settings.FACE_MATCH_THRESHOLD
    counts = []
    for index in range(len(ids)):
        others = set(photos[similar[index]].tolist()) - {photos[index]}
        if others:
            counts.append((len(others), ids[index]))
    counts.sort(key=lambda item: (-item[0], item[1]))
    UnnamedFaceGroup.objects.all().delete()
    UnnamedFaceGroup.objects.bulk_create(
        UnnamedFaceGroup(face_id=face_id, photo_count=count, computed_at=now)
        for count, face_id in counts[:FACE_GROUPS]
    )
    logger.info("event=unnamed_face_groups count=%d", min(len(counts), FACE_GROUPS))
    return min(len(counts), FACE_GROUPS)


# ---------------------------------------------------------------------------
# Entre todos, Jugar, décadas
# ---------------------------------------------------------------------------


def together():
    """What the whole family has done (cached for everyone)."""

    def build():
        photos = Photo.objects.visible()
        total = photos.count()
        cataloged = photos.filter(status=Photo.Status.CATALOGED).count()
        since = timezone.now() - datetime.timedelta(days=7)
        week = (
            Proposal.objects.filter(
                kind=Proposal.Kind.FACE_IDENTITY,
                status=Proposal.Status.ACCEPTED,
                decided_at__gte=since,
            )
            .values("face_id")
            .distinct()
            .count()
        )
        percent = round(100 * cataloged / total) if total else 0
        return {"total": total, "cataloged": cataloged, "percent": percent, "week_faces": week}

    return cache.get_or_set("home:together", build, CACHE_SECONDS)


def progress(user):
    """Level and points of a collaborator for «Entre todos» (cached a few minutes)."""
    if not user.is_player:
        return None
    from gamification.services import scoring

    return cache.get_or_set(
        f"home:progress:{user.pk}", lambda: scoring.progress(user), CACHE_SECONDS
    )


def games(user):
    """The «Jugar» cards with a hook from real data (cached per user)."""
    from catalog.services import anecdotes, questions
    from gamification.models import QuizAttempt
    from gamification.services import quiz

    def build():
        kind = QuizAttempt.Kind
        cards = []
        faces = quiz.availability(kind.FACES, user)
        if faces.ready:
            left = quiz.scored_left(user, kind.FACES)
            if not user.is_player:
                hook = _("Juega cuando quieras")
            elif left:
                hook = ngettext(
                    "%(count)d partida con puntos hoy", "%(count)d partidas con puntos hoy", left
                ) % {"count": left}
            else:
                hook = _("Ya has jugado tus %(count)d de hoy") % {"count": quiz.DAILY_SCORED}
        else:
            hook = str(faces.missing)
        cards.append({"key": "quiz", "label": _("Quiz familiar"), "hook": hook, "icon": "quiz"})
        # Only with the anecdote game: in story mode they are watched in Galería → Anécdotas.
        if anecdotes.game_enabled():
            stories = quiz.availability(kind.ANECDOTES, user)
            if stories.ready:
                unseen = anecdotes.playable_for(user).filter(last_seen__isnull=True).count()
                hook = (
                    ngettext(
                        "%(count)d nueva por adivinar", "%(count)d nuevas por adivinar", unseen
                    )
                    % {"count": unseen}
                    if unseen
                    else _("Vuelve a jugarlas")
                )
            else:
                missing = stories.need - stories.have
                hook = ngettext(
                    "Falta %(count)d para empezar", "Faltan %(count)d para empezar", missing
                ) % {"count": missing}
            cards.append(
                {"key": "anecdotes", "label": _("Anécdotas"), "hook": hook, "icon": "edit_note"}
            )
        if quiz.availability(kind.HIDDEN, user).ready:
            cards.append(
                {
                    "key": "hidden",
                    "label": _("¿Quién se esconde?"),
                    "hook": _("Contrarreloj"),
                    "icon": "blur_on",
                }
            )
        waiting = questions.pending_count(user)
        hook = (
            ngettext("%(count)d es para ti", "%(count)d son para ti", waiting) % {"count": waiting}
            if waiting
            else _("Ninguna pendiente")
        )
        cards.append({"key": "questions", "label": _("Preguntas"), "hook": hook, "icon": "help"})
        return cards

    return cache.get_or_set(f"home:games:{user.pk}", build, CACHE_SECONDS)


def decades(today=None):
    """One card per decade with dated photos: a cover chosen at random each day."""
    today = today or _today()

    def build():
        rows = (
            Photo.objects.visible()
            .filter(status=Photo.Status.CATALOGED, date_value__isnull=False)
            .annotate(year=ExtractYear("date_value"))
            .values_list("pk", "year", "image_version", "width", "height", "ph_color")
        )
        by_decade = {}
        for pk, year, version, width, height, color in rows:
            by_decade.setdefault(year // 10 * 10, []).append((pk, version, width, height, color))
        rng = random.Random(today.isoformat())
        cards = []
        for decade in sorted(by_decade):
            photos = by_decade[decade]
            pk, version, width, height, color = rng.choice(photos)
            cards.append(
                {
                    "decade": decade,
                    "count": len(photos),
                    "cover": pk,
                    "version": version,
                    "width": width,
                    "height": height,
                    "color": color,
                }
            )
        return cards

    return cache.get_or_set(f"home:decades:{today.isoformat()}", build, CACHE_SECONDS)


def decade_cards(user, today=None):
    """The decade cards for `user`: label and the faces' focal point of each cover."""
    cards = decades(today)
    points = focal.focal_points(
        [card["cover"] for card in cards],
        user,
        sizes={card["cover"]: (card["width"], card["height"]) for card in cards},
    )
    return [
        {
            **card,
            "label": decade_label(card["decade"]),
            "focal": focal.css(points[card["cover"]]),
        }
        for card in cards
    ]


def decade_label(decade):
    """«Años 70» (or «Años 2000»), as in the gallery filter."""
    from catalog.models import short_decade

    if decade >= 2000:  # «Años 2000», never «años 00»
        return _("Años %(decade)d") % {"decade": decade}
    label = short_decade(decade)
    return label[:1].upper() + label[1:]
