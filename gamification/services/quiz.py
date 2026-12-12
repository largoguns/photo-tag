"""Family quiz (spec section 5.14): 10 questions with 4 options built from accepted data.

Kinds: who is this face, whose nickname is this, which year (or decade) is this photo,
what is one relative of another, where was this photo taken, who is hiding in a
pixelated photo that sharpens with time and who is behind each emoji (the last two are
timed: faster right answers earn more). A kind is available only when there is data for 10
questions with 4 different options. The right answer is stored with the attempt and is
only shown after answering.

Points: 1 per right answer (3/2/1 by speed in timed kinds) and a bonus for 10/10, only
for the first quizzes of each kind per day (decided when the quiz starts) and only for
players (scoring.award).

Photos are shown through the quiz's own image view (`quiz_image`), never by photo id: the
id would lead to the photo's page and its answer. The id stays in the private part of the
question (PRIVATE_KEYS), with the answer.
"""

import random
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from gamification.models import Achievement, QuizAttempt, ScoreEvent
from gamification.services import scoring

Kind = QuizAttempt.Kind

QUESTIONS = 10
OPTIONS = 4
DAILY_SCORED = 3  # quizzes of each kind per day that give points
PERFECT_BONUS = 10
DATE_SPREAD = 8  # wrong years within ±8 of the right one
CLOSE_ERA = 6  # distractors for faces are drawn among the 6 closest in time
CLOSE_PLACES = 5  # distractors for locations are drawn among the 5 most alike

# Timed kinds: the photo sharpens one pixelation level every REVEAL_STEP seconds and a
# right answer earns 3, 2 or 1 points depending on how fast it came.
TIMED = frozenset({Kind.HIDDEN, Kind.EMOJIS})
REVEAL_STEP = 4
SPEED_POINTS = ((8, 3), (16, 2))  # (answered before N seconds, points); 1 after that
GENERIC_EMOJI = "🙂"  # covers faces without an emoji of their own (not asked about)
MAX_MATCHES = 6  # faces to match in one photo at most
LURES = 2  # names offered besides those of the people asked about (at least)
# Never sent to the browser before answering (and the photo id never at all; the anecdote
# id neither: its page would give the protagonists away).
PRIVATE_KEYS = frozenset({"answer", "photo_id", "anecdote_id", "eye_crop_id", "crops", "reveal"})
# Anecdotes (docs/spec/anecdotes.md): options for one protagonist, for two or three, and
# wrong ones besides the protagonists from four on (there is no maximum of protagonists).
ANECDOTE_OPTIONS_MANY = 6
ANECDOTE_WRONG_MANY = 4
# Eye games (docs/spec/quiz-eyes.md): their strips and photo go through their own views
# (`quiz_eye_strip`, `quiz_eye_photo`, the photo only once answered).
EYE_KINDS = frozenset({Kind.EYES, Kind.EYES_GROWN})
EYES_MIN_PEOPLE = 8
EYES_CHILDREN = 3  # child eyes in a quiz of 10, when there are
CHILD_POINTS = 2
GROWN_MIN_PEOPLE = 6
QUESTIONS_GROWN = 5
GROWN_PAIRS = 3
GROWN_FAMILY_FROM = 12  # with more people, the lure is looked for in the family first
ADULT_AGE = 18
GROWN_GAP = 10  # years between the child strip and the grown-up one
CLOSE_FAMILY = frozenset({"sibling", "parent", "child", "cousin", "grandparent", "grandchild"})

# Order of the cards on the quiz page: related kinds side by side.
ORDER = (
    Kind.FACES,
    Kind.HIDDEN,
    Kind.EYES,
    Kind.EYES_GROWN,
    Kind.NICKNAMES,
    Kind.ANECDOTES,
    Kind.EMOJIS,
    Kind.DATES,
    Kind.AGES,
    Kind.LOCATIONS,
    Kind.KINSHIP,
)
KIND_LABELS = {
    Kind.FACES: gettext_lazy("¿Quién es?"),
    Kind.NICKNAMES: gettext_lazy("Apodos"),
    Kind.DATES: gettext_lazy("Fechas"),
    Kind.KINSHIP: gettext_lazy("Parentescos"),
    Kind.LOCATIONS: gettext_lazy("¿Dónde es?"),
    Kind.HIDDEN: gettext_lazy("¿Quién se esconde?"),
    Kind.EMOJIS: gettext_lazy("Emojis"),
    Kind.AGES: gettext_lazy("Edades"),
    Kind.ANECDOTES: gettext_lazy("Anécdotas"),
    Kind.EYES: gettext_lazy("¿De quién son estos ojos?"),
    Kind.EYES_GROWN: gettext_lazy("De pequeño a mayor"),
}
KIND_HINTS = {
    Kind.FACES: gettext_lazy("Adivina quién sale en cada cara."),
    Kind.NICKNAMES: gettext_lazy("¿De quién es cada apodo?"),
    Kind.DATES: gettext_lazy("¿De qué año o década es cada foto?"),
    Kind.KINSHIP: gettext_lazy("¿Qué es cada familiar de otro?"),
    Kind.LOCATIONS: gettext_lazy("¿Dónde se hizo cada foto?"),
    Kind.HIDDEN: gettext_lazy("La foto se va aclarando: cuanto antes aciertes, más puntos."),
    Kind.EMOJIS: gettext_lazy("¿Quién se esconde detrás de cada emoji?"),
    Kind.AGES: gettext_lazy("¿Cuántos años tenía cada uno en la foto?"),
    Kind.ANECDOTES: gettext_lazy("Lee la anécdota y adivina quiénes son sus protagonistas."),
    Kind.EYES: gettext_lazy("Solo se ven los ojos. Los de pequeño valen el doble."),
    Kind.EYES_GROWN: gettext_lazy("Empareja cada mirada de pequeño con la de mayor."),
}
KIND_ICONS = {
    Kind.FACES: "face",
    Kind.NICKNAMES: "badge",
    Kind.DATES: "calendar_month",
    Kind.KINSHIP: "family_history",
    Kind.LOCATIONS: "location_on",
    Kind.HIDDEN: "blur_on",
    Kind.EMOJIS: "mood",
    Kind.AGES: "cake",
    Kind.ANECDOTES: "edit_note",
    Kind.EYES: "visibility",
    Kind.EYES_GROWN: "compare",
}
# What a kind needs, shown while it is not available ("Faltan apodos: hay 4 de 10").
KIND_MISSING = {
    Kind.FACES: gettext_lazy("Faltan personas identificadas: hay %(have)s de %(need)s."),
    Kind.NICKNAMES: gettext_lazy("Faltan apodos: hay %(have)s de %(need)s."),
    Kind.DATES: gettext_lazy("Faltan fotos con fecha: hay %(have)s de %(need)s."),
    Kind.KINSHIP: gettext_lazy("Faltan parentescos: hay %(have)s de %(need)s."),
    Kind.LOCATIONS: gettext_lazy("Faltan fotos con ubicación: hay %(have)s de %(need)s."),
    Kind.HIDDEN: gettext_lazy("Faltan personas identificadas: hay %(have)s de %(need)s."),
    Kind.EMOJIS: gettext_lazy("Faltan fotos con apodos con emoji: hay %(have)s de %(need)s."),
    Kind.AGES: gettext_lazy(
        "Faltan fotos con fecha de personas con fecha de nacimiento: hay %(have)s de %(need)s."
    ),
    Kind.ANECDOTES: gettext_lazy("Faltan anécdotas: hay %(have)s de %(need)s. ¿Cuentas una?"),
    Kind.EYES: gettext_lazy("Faltan ojos bien visibles: hay %(have)s personas de %(need)s."),
    Kind.EYES_GROWN: gettext_lazy(
        "Faltan personas con ojos de pequeño y de mayor (y fecha de nacimiento): "
        "hay %(have)s de %(need)s."
    ),
}


def perfect_reason(kind):
    return f"quiz_perfect_{kind}"


# ---------------------------------------------------------------------------
# Data pools (accepted data only)
# ---------------------------------------------------------------------------


# Persons the player vetoed (docs/spec/vetoes.md): left out of every pool while a quiz
# is built or its availability counted for them.
_HIDDEN = ContextVar("quiz_hidden_people", default=frozenset())
# The player: anecdotes depend on who plays (never their own, unseen first).
_PLAYER = ContextVar("quiz_player", default=None)


@contextmanager
def hiding(user):
    from catalog.services import vetoes

    token = _HIDDEN.set(vetoes.vetoed_ids(user))
    player = _PLAYER.set(user)
    try:
        yield
    finally:
        _HIDDEN.reset(token)
        _PLAYER.reset(player)


def _people():
    from catalog.models import Person

    return Person.objects.active().filter(is_provisional=False).exclude(pk__in=_HIDDEN.get())


def _face_url(face_id):
    from catalog.services.avatars import face_url

    return face_url(face_id)


def _avatars(person_ids):
    from catalog.services.avatars import avatar_faces

    return avatar_faces(list(person_ids))


def _accepted_faces():
    from catalog.models import Face

    return Face.objects.filter(
        status=Face.Status.ACTIVE,
        person__in=_people(),
        photo__discarded=False,
        photo__scan__reviewed=True,
    )


def _faces_pool():
    """{person_id: [face_id, ...]} of accepted faces in visible photos, and each person's
    era (mean year of their dated photos, None if none is dated)."""
    faces = _accepted_faces().values_list("pk", "person_id", "photo__date_value")
    by_person, years = {}, {}
    for face_id, person_id, date_value in faces:
        by_person.setdefault(person_id, []).append(face_id)
        if date_value:
            years.setdefault(person_id, []).append(date_value.year)
    era = {pid: sum(ys) / len(ys) for pid, ys in years.items()}
    # Pets are asked about among pets, people among people (spec 5.16): a group with
    # fewer than 4 cannot make a question, so it is left out.
    pets = set(_people().filter(pk__in=by_person, is_pet=True).values_list("pk", flat=True))
    for group in (pets, set(by_person) - pets):
        if len(group) < OPTIONS:
            for person_id in group:
                by_person.pop(person_id, None)
    return by_person, era, pets & set(by_person)


def _nicknames_pool():
    """[(text, person_id)] of nicknames that belong to a single person."""
    from catalog.models import PersonNickname
    from catalog.services.names import name_key

    owners = {}
    rows = PersonNickname.objects.filter(person__in=_people()).values_list(
        "text", "text_key", "person_id"
    )
    for text, key, person_id in rows:
        owners.setdefault(key or name_key(text), []).append((text, person_id))
    return [items[0] for items in owners.values() if len({p for _t, p in items}) == 1]


def _dates_pool():
    from catalog.models import Photo

    return list(
        Photo.objects.visible()
        .filter(date_value__isnull=False)
        .exclude(date_precision="")
        .only("pk", "date_value", "date_precision")
    )


AGE_STEP = 5  # options are ranges of 5 years: «25–29 años»


def _ages_pool():
    """[(face, age)]: faces of persons with a birth date (year or better) in photos dated
    by year or better, whose age there is known within one range (life-dates.md)."""
    from catalog.models import Face, LifePrecision, Photo
    from catalog.services import life_dates

    faces = (
        Face.objects.filter(
            status=Face.Status.ACTIVE,
            person__in=_people(),
            person__birth_date__isnull=False,
            person__birth_precision__in=[
                LifePrecision.DAY,
                LifePrecision.MONTH,
                LifePrecision.YEAR,
            ],
            photo__discarded=False,
            photo__scan__reviewed=True,
            photo__date_precision__in=[Photo.DatePrecision.EXACT, Photo.DatePrecision.YEAR],
        )
        .select_related("person", "photo")
        .order_by("pk")
    )
    found, seen = [], set()
    for face in faces:
        ages = life_dates.age_range(face.person, life_dates.photo_period(face.photo))
        if ages is None or ages[1] - ages[0] >= AGE_STEP or face.photo_id in seen:
            continue
        seen.add(face.photo_id)  # one question per photo
        found.append((face, round(sum(ages) / 2)))
    return found


def _kinship_pool():
    """[(other_id, subject_id, role)]: «other is <role> of subject», explicit or deduced,
    family only, one per pair of people."""
    from catalog.services import kinship

    people = set(_people().values_list("pk", flat=True))
    graph = kinship.Graph.load(hidden=_HIDDEN.get())
    pairs, seen = [], set()

    def add(other, subject, role):
        key = frozenset((other, subject))
        if other in people and subject in people and key not in seen and role in kinship.ROLES:
            seen.add(key)
            pairs.append((other, subject, role))

    nodes = set()
    for person_from, person_to, kind, _activity in graph.edges:
        nodes.update((person_from, person_to))
        if kinship.tree_of(kind) == kinship.FAMILY:
            add(person_to, person_from, kinship.role_of_other(kind, True))
    for subject in sorted(nodes & people):
        for other, role in graph.deduced(subject).items():
            add(other, subject, role)
    return pairs


def _locations_pool():
    """{location: [photo_id, ...]} of visible photos whose location is accepted (merged
    locations count as the one they were merged into)."""
    from catalog.models import Photo

    by_location = {}
    photos = Photo.objects.visible().filter(location__isnull=False).select_related("location")
    for photo in photos.only("pk", "location"):
        location = photo.location.resolved()
        if location.active and not location.is_provisional:
            by_location.setdefault(location, []).append(photo.pk)
    return by_location


def _emojis_of_people():
    """{person_id: [emoji, ...]} of accepted people with nicknames that have emojis."""
    from catalog.models import PersonNickname

    emojis = {}
    rows = PersonNickname.objects.filter(person__in=_people()).exclude(emoji="")
    for person_id, emoji in rows.values_list("person_id", "emoji"):
        emojis.setdefault(person_id, []).append(emoji)
    return emojis


def _emojis_pool():
    """[photo_id, ...] of visible photos with an accepted face of someone whose nickname
    has an emoji."""
    return sorted(
        set(
            _accepted_faces()
            .filter(person__in=list(_emojis_of_people()))
            .values_list("photo_id", flat=True)
        )
    )


def _places():
    from catalog.models import Location

    return list(Location.objects.enabled())


@dataclass
class Availability:
    kind: str
    have: int
    need: int

    @property
    def ready(self):
        return self.have >= self.need

    @property
    def missing(self):
        return KIND_MISSING[self.kind] % {"have": self.have, "need": self.need}


def availability(kind, user=None):
    """How much usable data there is for `kind` (one question per item), without the
    persons `user` vetoed."""
    if user is not None:
        with hiding(user):
            return availability(kind)
    if kind == Kind.ANECDOTES:
        from django.conf import settings

        player = _PLAYER.get()
        enough = _people().count() >= OPTIONS
        have = _anecdotes_pool(player).count() if player is not None and enough else 0
        return Availability(kind, have, settings.QUIZ_ANECDOTES_MIN)
    if kind == Kind.EYES:
        return Availability(kind, len(_eyes_by_person()), EYES_MIN_PEOPLE)
    if kind == Kind.EYES_GROWN:
        return Availability(kind, len(_grown_pool()), GROWN_MIN_PEOPLE)
    if kind in (Kind.FACES, Kind.HIDDEN):
        by_person, _era, _pets = _faces_pool()
        have = len(by_person)
    elif kind == Kind.NICKNAMES:
        people = _people().count()
        have = len(_nicknames_pool()) if people >= OPTIONS else 0
    elif kind == Kind.DATES:
        have = len(_dates_pool())
    elif kind == Kind.AGES:
        have = len(_ages_pool())
    elif kind == Kind.EMOJIS:
        have = len(_emojis_pool()) if _people().count() >= OPTIONS else 0
    elif kind == Kind.LOCATIONS:
        pool = _locations_pool()
        enough = len({place.name.casefold() for place in _places()}) >= OPTIONS
        have = sum(len(photos) for photos in pool.values()) if enough else 0
    else:
        have = len(_kinship_pool())
    return Availability(kind, have, QUESTIONS)


# ---------------------------------------------------------------------------
# Questions
# ---------------------------------------------------------------------------


def _question(text, right, wrong, rng, images=()):
    """`right` and `wrong` are option dicts ({label, avatar}); the right one is shuffled
    among them and its index kept."""
    options = [right, *wrong[: OPTIONS - 1]]
    rng.shuffle(options)
    return {
        "text": str(text),
        "images": list(images),
        "options": options,
        "answer": options.index(right),
    }


def _person_option(person, avatars, with_avatar=True):
    return {
        "label": person.shown_name,
        "avatar": _face_url(avatars.get(person.pk)) if with_avatar else "",
    }


def _distinct_names(right, candidates, shuffle=None):
    """Candidates whose shown name differs from the right one and from each other (names
    repeat in a family: two «Ana» options would be unanswerable). Order is kept."""
    candidates = list(candidates)
    if shuffle is not None:
        shuffle.shuffle(candidates)
    seen = {right.shown_name.casefold()}
    result = []
    for person in candidates:
        key = person.shown_name.casefold()
        if person.pk != right.pk and key not in seen:
            seen.add(key)
            result.append(person)
    return result


def _face_distractors(person_id, by_person, era, pets, people, rng, exclude=()):
    """Wrong options for a face of `person_id`: people of the same time first (undated
    people last), pets among pets, never namesakes nor anyone in `exclude`."""
    mine = era.get(person_id)
    is_pet = person_id in pets
    others = [
        pid
        for pid in by_person
        if pid != person_id and pid not in exclude and (pid in pets) == is_pet
    ]
    others.sort(
        key=lambda pid: (abs(era[pid] - mine) if mine and pid in era else 1e9, rng.random())
    )
    others = _distinct_names(people[person_id], [people[pid] for pid in others])
    closest = others[: max(CLOSE_ERA, OPTIONS - 1)]
    return rng.sample(closest, min(len(closest), OPTIONS - 1))


def _faces_questions(rng):
    by_person, era, pets = _faces_pool()
    people = _people().in_bulk(list(by_person))
    chosen = rng.sample(sorted(by_person), QUESTIONS)
    questions = []
    for person_id in chosen:
        wrong = _face_distractors(person_id, by_person, era, pets, people, rng)
        face_id = rng.choice(by_person[person_id])
        questions.append(
            _question(
                _("¿Quién es?"),
                _person_option(people[person_id], {}, with_avatar=False),
                [_person_option(p, {}, with_avatar=False) for p in wrong],
                rng,
                images=[_face_url(face_id)],
            )
        )
    return questions


def _hidden_questions(rng):
    """A whole photo, pixelated, with one face framed: «¿Quién se esconde aquí?»."""
    from catalog.models import Face

    by_person, era, pets = _faces_pool()
    people = _people().in_bulk(list(by_person))
    chosen = rng.sample(sorted(by_person), QUESTIONS)
    faces = Face.objects.select_related("photo").in_bulk(
        [rng.choice(by_person[pid]) for pid in chosen]
    )
    face_of = {face.person_id: face for face in faces.values()}
    questions = []
    for person_id in chosen:
        face = face_of[person_id]
        # Whoever else is in the photo is not offered: the frame says which face it is.
        beside = set(
            _accepted_faces().filter(photo=face.photo_id).values_list("person_id", flat=True)
        )
        wrong = _face_distractors(person_id, by_person, era, pets, people, rng, exclude=beside)
        question = _question(
            _("¿Quién se esconde aquí?"),
            _person_option(people[person_id], {}, with_avatar=False),
            [_person_option(p, {}, with_avatar=False) for p in wrong],
            rng,
        )
        box = {key: round(value, 2) for key, value in face.as_percent().items()}
        questions.append({**question, "photo_id": face.photo_id, "frame": box})
    return questions


def _nicknames_questions(rng):
    pool = _nicknames_pool()
    chosen = rng.sample(pool, QUESTIONS)
    people = list(_people().only("pk", "display_name", "honorific"))
    avatars = _avatars([p.pk for p in people])
    with_face = [p for p in people if p.pk in avatars]
    questions = []
    for text, owner_id in chosen:
        owner = next(p for p in people if p.pk == owner_id)
        candidates = _distinct_names(
            owner, with_face if len(with_face) > OPTIONS else people, shuffle=rng
        )
        wrong = rng.sample(candidates, min(len(candidates), OPTIONS - 1))
        questions.append(
            _question(
                _("¿De quién es el apodo «%(nickname)s»?") % {"nickname": text},
                _person_option(owner, avatars),
                [_person_option(p, avatars) for p in wrong],
                rng,
            )
        )
    return questions


def _year_options(year, step, rng):
    """Wrong years (or decades) near the right one, never in the future."""
    this_year = timezone.localdate().year
    near = [year + step * d for d in range(-DATE_SPREAD, DATE_SPREAD + 1) if d]
    if step == 10:
        near = [year + 10 * d for d in (-3, -2, -1, 1, 2, 3)]
    near = [value for value in near if value <= this_year and value > 1800]
    rng.shuffle(near)
    return near[: OPTIONS - 1]


def _dates_questions(rng):
    from catalog.models import Photo

    chosen = rng.sample(_dates_pool(), QUESTIONS)
    questions = []
    for photo in chosen:
        if photo.date_precision == Photo.DatePrecision.DECADE:
            decade = photo.date_value.year // 10 * 10

            def label(value):
                return _("Década de %(decade)s") % {"decade": value}

            right, wrong = decade, _year_options(decade, 10, rng)
            text = _("¿De qué década es esta foto?")
        else:

            def label(value):
                return str(value)

            right, wrong = photo.date_value.year, _year_options(photo.date_value.year, 1, rng)
            text = _("¿De qué año es esta foto?")
        question = _question(
            text,
            {"label": label(right), "avatar": ""},
            [{"label": label(value), "avatar": ""} for value in wrong],
            rng,
        )
        questions.append({**question, "photo_id": photo.pk})
    return questions


def _age_label(start):
    return _("%(low)s–%(high)s años") % {"low": start, "high": start + AGE_STEP - 1}


def _ages_questions(rng):
    chosen = rng.sample(_ages_pool(), QUESTIONS)
    questions = []
    for face, age in chosen:
        right = age // AGE_STEP * AGE_STEP
        near = [right + AGE_STEP * d for d in (-3, -2, -1, 1, 2, 3) if right + AGE_STEP * d >= 0]
        rng.shuffle(near)
        question = _question(
            _("¿Cuántos años tenía %(name)s en esta foto?") % {"name": face.person.shown_name},
            {"label": _age_label(right), "avatar": ""},
            [{"label": _age_label(value), "avatar": ""} for value in near],
            rng,
        )
        questions.append({**question, "photo_id": face.photo_id})
    return questions


def _kinship_questions(rng):
    from catalog.services import kinship

    chosen = rng.sample(_kinship_pool(), QUESTIONS)
    ids = {pid for other, subject, _role in chosen for pid in (other, subject)}
    people = _people().in_bulk(list(ids))
    avatars = _avatars(ids)
    questions = []
    for other, subject, role in chosen:
        # Gendered as the person asked about: «¿Qué es Carmen de Luis?» → «Tía», «Madre»…
        sexes = (people[other].known_sex, people[subject].known_sex)
        labels = {
            str(kinship.role_label(r, kinship.label_sex(r, *sexes))) for r in kinship.FAMILY_ROLES
        }
        right = str(kinship.role_label(role, kinship.label_sex(role, *sexes)))
        wrong = sorted({label for label in labels if label != right})
        rng.shuffle(wrong)
        questions.append(
            _question(
                _("¿Qué es %(other)s de %(subject)s?")
                % {"other": people[other].shown_name, "subject": people[subject].shown_name},
                {"label": right, "avatar": ""},
                [{"label": label, "avatar": ""} for label in wrong],
                rng,
                images=[_face_url(avatars.get(other)), _face_url(avatars.get(subject))],
            )
        )
    return questions


def _place_distance(a, b):
    """Rough distance between two placed locations (degrees; only used to sort)."""
    if not (a.is_placed and b.is_placed):
        return 1e9
    return ((a.latitude - b.latitude) ** 2 + (a.longitude - b.longitude) ** 2) ** 0.5


def _spread_photos(by_location, rng, count):
    """`count` photos taking turns between locations, so the same place repeats only
    when there are not enough places."""
    queues = [rng.sample(photos, len(photos)) for photos in by_location.values()]
    owner = {pid: place for place, photos in by_location.items() for pid in photos}
    rng.shuffle(queues)
    chosen = []
    while len(chosen) < count and any(queues):
        for queue in queues:
            if queue and len(chosen) < count:
                chosen.append(queue.pop())
    return [(pid, owner[pid]) for pid in chosen]


def _locations_questions(rng):
    places = _places()
    questions = []
    for photo_id, place in _spread_photos(_locations_pool(), rng, QUESTIONS):
        locality = place.locality.strip().casefold()
        others = [p for p in places if p.pk != place.pk]
        # Plausible: same town first, then the nearest on the map, then any.
        others.sort(
            key=lambda p, place=place, locality=locality: (
                not (locality and p.locality.strip().casefold() == locality),
                _place_distance(place, p),
                rng.random(),
            )
        )
        seen, alike = {place.name.casefold()}, []
        for other in others:
            if other.name.casefold() not in seen:
                seen.add(other.name.casefold())
                alike.append(other)
        # The most alike always, the rest drawn among the next ones (varied quizzes).
        closest = alike[1 : max(CLOSE_PLACES, OPTIONS - 1)]
        wrong = alike[:1] + rng.sample(closest, min(len(closest), OPTIONS - 2))
        question = _question(
            _("¿Dónde se hizo esta foto?"),
            {"label": place.name, "avatar": ""},
            [{"label": other.name, "avatar": ""} for other in wrong],
            rng,
        )
        questions.append({**question, "photo_id": photo_id})
    return questions


def _emojis_questions(rng):
    """A whole photo, pixelated, with every face covered by an emoji: the person's own
    (one of their nicknames') or a generic one. Each face with its own emoji is matched
    to a person; the answer is the list of right options, in the order of those faces."""
    from catalog.models import Face, Photo

    emojis = _emojis_of_people()
    people = {p.pk: p for p in _people().only("pk", "display_name", "honorific")}
    pool = _emojis_pool()
    photos = Photo.objects.in_bulk(pool)
    # Group photos first (more to match), then random; 10 different photos.
    faces_of = {}
    visible = Face.objects.filter(
        photo__in=pool, status__in=[Face.Status.ACTIVE, Face.Status.PROPOSED]
    ).order_by("x", "pk")
    for face in visible:
        faces_of.setdefault(face.photo_id, []).append(face)
    chosen = sorted(
        pool,
        key=lambda pid: (
            -min(MAX_MATCHES, len({f.person_id for f in faces_of[pid] if f.person_id in emojis})),
            rng.random(),
        ),
    )
    chosen = rng.sample(chosen[: QUESTIONS * 2], QUESTIONS)
    questions = []
    for photo_id in chosen:
        photo = photos[photo_id]
        covers, asked, names = [], [], set()
        for face in faces_of[photo_id]:
            person = people.get(face.person_id) if face.status == Face.Status.ACTIVE else None
            own = emojis.get(face.person_id) if person else None
            key = person.shown_name.casefold() if person else None
            ask = bool(own) and key not in names and len(asked) < MAX_MATCHES
            box = {k: round(v, 2) for k, v in face.as_percent().items()}
            if ask:
                names.add(key)
                asked.append(person)
            covers.append(
                {
                    "emoji": rng.choice(own) if own else GENERIC_EMOJI,
                    "box": box,
                    "number": len(asked) if ask else None,
                }
            )
        lures = _distinct_names(
            asked[0],
            [p for p in people.values() if p.pk not in {a.pk for a in asked}],
            shuffle=rng,
        )
        lures = [p for p in lures if p.shown_name.casefold() not in names]
        with_emoji = [p for p in lures if p.pk in emojis]
        count = max(LURES, OPTIONS - len(asked))  # at least 4 names to choose from
        lures = (with_emoji + [p for p in lures if p.pk not in emojis])[:count]
        options = [_person_option(p, {}, with_avatar=False) for p in [*asked, *lures]]
        rng.shuffle(options)
        labels = [option["label"] for option in options]
        questions.append(
            {
                "text": str(_("¿Quién es quién?")),
                "images": [],
                "options": options,
                "covers": covers,
                "answer": [labels.index(p.shown_name) for p in asked],
                "photo_id": photo.pk,
            }
        )
    return questions


# ---------------------------------------------------------------------------
# Eye games (docs/spec/quiz-eyes.md)
# ---------------------------------------------------------------------------


@dataclass
class _Strip:
    pk: int
    person_id: int
    photo_id: int
    age: int | None
    is_child: bool
    weight: float


def _seen_strips():
    """Strips the player saw in eye games in the last QUIZ_EYES_SEEN_DAYS days (in the
    questions reached: an abandoned quiz does not use up the rest)."""
    from datetime import timedelta

    from django.conf import settings

    player = _PLAYER.get()
    if player is None:
        return set()
    since = timezone.now() - timedelta(days=settings.QUIZ_EYES_SEEN_DAYS)
    seen = set()
    attempts = QuizAttempt.objects.filter(user=player, kind__in=EYE_KINDS, created_at__gte=since)
    # Only the questions reached: those answered and the one on screen.
    for questions, answers in attempts.values_list("questions", "answers"):
        for question in questions[: len(answers) + 1]:
            seen.update(question.get("crops", ()))
    return seen


def _eye_strips(skip_seen=True):
    """[_Strip] usable now: of visible, non-pet people, cut from the photo as it is and
    with the face still theirs; without those seen lately by the player."""
    from catalog.models import EyeCrop, Face
    from scanner.services import eye_crops

    rows = (
        EyeCrop.objects.filter(
            usable=True,
            version=eye_crops.VERSION,
            person_id=F("face__person_id"),
            person__in=_people().filter(is_pet=False),
            image_version=F("face__photo__image_version"),
            face__status=Face.Status.ACTIVE,
            face__photo__discarded=False,
            face__photo__scan__reviewed=True,
        )
        .exclude(image_key="")
        .values_list(
            "pk", "person_id", "face__photo_id", "age", "is_child", "sharpness", "width_px"
        )
        .order_by("pk")
    )
    seen = _seen_strips() if skip_seen else set()
    return [
        _Strip(pk, person, photo, age, child, max(1.0, sharpness) * max(1, width))
        for pk, person, photo, age, child, sharpness, width in rows
        if pk not in seen
    ]


def _eyes_by_person(skip_seen=True):
    by_person = {}
    for strip in _eye_strips(skip_seen):
        by_person.setdefault(strip.person_id, []).append(strip)
    return by_person


def _weighted(strips, rng):
    """One strip, drawn with more chances for sharp, wide ones (so other quizzes show
    other photos of the same person)."""
    total = sum(s.weight for s in strips)
    pick = rng.random() * total
    for strip in strips:
        pick -= strip.weight
        if pick <= 0:
            return strip
    return strips[-1]


def _close_family(person, graph):
    from catalog.services import kinship

    return [
        relation.person.pk
        for relation in kinship.relations_for(person, graph, hidden=_HIDDEN.get())
        if relation.tree == kinship.FAMILY and relation.role in CLOSE_FAMILY
    ]


def _eye_lures(person, family, candidates, era, people, rng):
    """3 wrong names: close family with eyes in the game first, then people of the same
    time, never pets nor namesakes. Persons have no sex in the catalogue, so «of the same
    sex» cannot be applied."""
    family = [pid for pid in family if pid in candidates]
    rng.shuffle(family)
    mine = era.get(person.pk)
    rest = [pid for pid in candidates if pid != person.pk and pid not in family]
    rest.sort(key=lambda pid: (abs(era[pid] - mine) if mine and pid in era else 1e9, rng.random()))
    closest, far = rest[:CLOSE_ERA], rest[CLOSE_ERA:]
    rng.shuffle(closest)
    ordered = [people[pid] for pid in family + closest + far if pid in people]
    return _distinct_names(person, ordered)[: OPTIONS - 1]


def _when(photo):
    from catalog.models import Photo

    if photo is None or photo.date_value is None:
        return None
    decade = photo.date_precision == Photo.DatePrecision.DECADE
    year = photo.date_value.year // 10 * 10 if decade else photo.date_value.year
    return {"year": year, "decade": decade}


def _ages_of(person, photo):
    from catalog.services import life_dates

    ages = life_dates.age_range(person, life_dates.photo_period(photo))
    return list(ages) if ages else None


def _eyes_questions(rng):
    from catalog.models import Photo
    from catalog.services import kinship

    by_person = _eyes_by_person()
    everyone = set(_eyes_by_person(skip_seen=False))  # «with eyes in the game», for lures
    _faces, era, _pets = _faces_pool()
    people = {p.pk: p for p in _people().filter(is_pet=False)}
    graph = kinship.Graph.load(hidden=_HIDDEN.get())
    order = sorted(by_person)
    rng.shuffle(order)
    children = [pid for pid in order if any(s.is_child for s in by_person[pid])]
    adults = [pid for pid in order if any(not s.is_child for s in by_person[pid])]
    chosen = [(pid, True) for pid in children[:EYES_CHILDREN]]
    taken = {pid for pid, _child in chosen}
    chosen += [(pid, False) for pid in adults if pid not in taken][: QUESTIONS - len(chosen)]
    taken = {pid for pid, _child in chosen}
    chosen += [(pid, True) for pid in children if pid not in taken][: QUESTIONS - len(chosen)]
    # With fewer than 10 people (8 are enough to play) some come back, with another strip.
    used = set()
    while len(chosen) < QUESTIONS:
        pid = order[len(chosen) % len(order)]
        chosen.append((pid, any(s.is_child for s in by_person[pid])))
    rng.shuffle(chosen)
    photos = Photo.objects.in_bulk([s.photo_id for strips in by_person.values() for s in strips])
    questions = []
    for pid, child in chosen:
        strips = [s for s in by_person[pid] if s.is_child == child and s.pk not in used]
        strips = strips or [s for s in by_person[pid] if s.pk not in used] or by_person[pid]
        strip = _weighted(strips, rng)
        used.add(strip.pk)
        person = people[pid]
        wrong = _eye_lures(
            person, _close_family(person, graph), everyone | set(people), era, people, rng
        )
        question = _question(
            _("¿De quién son estos ojos?"),
            _person_option(person, {}, with_avatar=False),
            [_person_option(p, {}, with_avatar=False) for p in wrong],
            rng,
        )
        photo = photos.get(strip.photo_id)
        questions.append(
            {
                **question,
                "subtitle": str(_("De pequeño")) if strip.is_child else "",
                "strips": 1,
                "points": CHILD_POINTS if strip.is_child else 1,
                "eye_crop_id": strip.pk,
                "crops": [strip.pk],
                "photo_id": strip.photo_id,
                "reveal": {
                    "name": person.shown_name,
                    "ages": _ages_of(person, photo) if photo else None,
                    "when": _when(photo),
                },
            }
        )
    return questions


def _grown_pool(skip_seen=True):
    """{person_id: [(child strip, grown-up strip), …]}: pairs from different photos, the
    child under 12 and the grown-up from 18 on, at least 10 years apart."""
    pool = {}
    for pid, strips in _eyes_by_person(skip_seen).items():
        young = [s for s in strips if s.age is not None and s.is_child]
        old = [s for s in strips if s.age is not None and s.age >= ADULT_AGE]
        pairs = [
            (y, o)
            for y in young
            for o in old
            if y.photo_id != o.photo_id and o.age - y.age >= GROWN_GAP
        ]
        if pairs:
            pool[pid] = pairs
    return pool


def _grown_lure(trio, adults, graph, people, many, rng):
    """A grown-up strip of someone else: from the family of one of the three first when
    there are many people to choose from."""
    others = [pid for pid in adults if pid not in trio]
    rng.shuffle(others)
    if many:
        family = set()
        for pid in trio:
            family |= set(_close_family(people[pid], graph)) if pid in people else set()
        others.sort(key=lambda pid: pid not in family)
    return others[0] if others else None


def _grown_questions(rng):
    from catalog.services import kinship

    pool = _grown_pool()
    people = {p.pk: p for p in _people().filter(is_pet=False)}
    adults = {
        pid: [s for s in strips if s.age is not None and s.age >= ADULT_AGE]
        for pid, strips in _eyes_by_person().items()
    }
    adults = {pid: strips for pid, strips in adults.items() if strips}
    graph = kinship.Graph.load(hidden=_HIDDEN.get())
    order = sorted(pool)
    rng.shuffle(order)
    queue, questions = [], []
    for _number in range(QUESTIONS_GROWN):
        trio = []
        while len(trio) < GROWN_PAIRS:
            if not queue:  # everyone used: start again (never twice in one question)
                queue = [pid for pid in order]
                rng.shuffle(queue)
            pid = queue.pop()
            if pid not in trio:
                trio.append(pid)
        pairs = [rng.choice(pool[pid]) for pid in trio]
        lure_id = _grown_lure(trio, adults, graph, people, len(pool) > GROWN_FAMILY_FROM, rng)
        grown = [old for _young, old in pairs]
        if lure_id is not None:
            grown.append(_weighted(adults[lure_id], rng))
        rng.shuffle(grown)
        options = [
            {"label": "", "avatar": "", "image": GROWN_PAIRS + index} for index in range(len(grown))
        ]
        questions.append(
            {
                "text": str(_("Relaciona cada mirada de pequeño con la de mayor")),
                "images": [],
                "strips": GROWN_PAIRS + len(grown),
                "pairs": True,
                "options": options,
                "answer": [grown.index(old) for _young, old in pairs],
                "crops": [young.pk for young, _old in pairs] + [s.pk for s in grown],
                "reveal": [
                    {
                        "name": people[pid].shown_name if pid in people else "",
                        "young": young.age,
                        "old": old.age,
                    }
                    for pid, (young, old) in zip(trio, pairs, strict=True)
                ],
            }
        )
    return questions


# ---------------------------------------------------------------------------
# Anecdotes (docs/spec/anecdotes.md)
# ---------------------------------------------------------------------------


def _anecdotes_pool(player):
    from catalog.models import Anecdote
    from catalog.services import anecdotes

    if not anecdotes.game_enabled():  # story mode: anecdotes are not a quiz
        return Anecdote.objects.none()

    return anecdotes.playable_for(player)


class _AnecdoteContext:
    """What every anecdote question of a quiz shares: people, avatars, family and eras."""

    def __init__(self):
        from catalog.services import kinship

        self.people = {p.pk: p for p in _people()}
        self.avatars = _avatars(list(self.people))
        _by_person, self.photo_era, _pets = _faces_pool()
        self.birth = {
            pk: person.birth_date.year for pk, person in self.people.items() if person.birth_date
        }
        self.graph = kinship.Graph.load(hidden=_HIDDEN.get())
        self._cousins = self.graph._uncles_and_cousins()[1]

    def close_to(self, person_id):
        """Family around a person: siblings, cousins, partners and deduced relatives."""
        graph = self.graph
        close = set(graph.siblings_of(person_id))
        close |= set(self._cousins.get(person_id, ()))
        close |= set(graph.partners.get(person_id, ())) | set(graph.ex_partners.get(person_id, ()))
        close |= set(graph.deduced(person_id))
        return close

    def era_gap(self, a, b):
        if a in self.birth and b in self.birth:
            return abs(self.birth[a] - self.birth[b])
        if a in self.photo_era and b in self.photo_era:
            return abs(self.photo_era[a] - self.photo_era[b])
        return 1e9


def _anecdote_question(anecdote, rng, context):
    """«¿De quién es esta anécdota?» (4 options) or «¿Quiénes son? Elige N» (6, or 8 with 4
    protagonists), with the protagonists' names hidden in the text."""
    from catalog.models import Anecdote
    from catalog.services import anecdotes

    protagonists = list(anecdote.protagonists.all())
    count = len(protagonists)
    if count == 1:
        size = OPTIONS
    elif count < 4:
        size = ANECDOTE_OPTIONS_MANY
    else:
        size = count + ANECDOTE_WRONG_MANY
    mine = {p.pk for p in protagonists}
    pets = any(p.is_pet for p in protagonists)
    close = set().union(*(context.close_to(pk) for pk in mine)) - mine
    taken = {p.shown_name.casefold() for p in protagonists}
    candidates = [
        person
        for pk, person in context.people.items()
        if pk not in mine and (pets or not person.is_pet)
    ]
    rng.shuffle(candidates)
    candidates.sort(
        key=lambda person: (
            person.pk not in close,
            min(context.era_gap(person.pk, pk) for pk in mine),
        )
    )
    wrong = []
    for person in candidates:
        key = person.shown_name.casefold()
        if key not in taken:
            taken.add(key)
            wrong.append(person)
        if len(wrong) == size - count:
            break
    options = [*protagonists, *wrong]
    rng.shuffle(options)
    answer = sorted(index for index, person in enumerate(options) if person.pk in mine)
    question = {
        "text": (
            _("¿De quién es esta anécdota?")
            if count == 1
            else _("¿Quiénes son? Elige %(count)d") % {"count": count}
        ),
        "images": [],
        "story": anecdotes.masked(anecdote),
        "era": anecdote.era_label,
        # The game question as the card's headline (docs/spec/anecdote-voice-and-question.md).
        "headline": anecdote.question
        if anecdote.question and anecdote.question_status == Anecdote.QuestionStatus.READY
        else "",
        "options": [_person_option(person, context.avatars) for person in options],
        "answer": answer[0] if count == 1 else answer,
        "anecdote_id": anecdote.pk,
    }
    if count > 1:
        question["choose"] = count
    return question


def _anecdotes_questions(rng):
    """Unseen anecdotes first (shuffled among them), then those seen longest ago."""
    pool = list(_anecdotes_pool(_PLAYER.get()).prefetch_related("protagonists"))
    unseen = [a for a in pool if a.last_seen is None]
    seen = [a for a in pool if a.last_seen is not None]
    rng.shuffle(unseen)
    chosen = (unseen + seen)[:QUESTIONS]
    rng.shuffle(chosen)
    context = _AnecdoteContext()
    return [_anecdote_question(anecdote, rng, context) for anecdote in chosen]


@transaction.atomic
def start_single(user, anecdote, rng=None):
    """«Adivinar» from the anecdotes page: a quiz of that one question, without points."""
    from catalog.services import anecdotes

    with hiding(user):
        if not anecdotes.playable_for(user).filter(pk=anecdote.pk).exists():
            raise ValidationError(_("Esta anécdota no se puede jugar."))
        question = _anecdote_question(anecdote, rng or random.Random(), _AnecdoteContext())
    return QuizAttempt.objects.create(
        user=user, kind=Kind.ANECDOTES, questions=[question], scored=False
    )


BUILDERS = {
    Kind.FACES: _faces_questions,
    Kind.NICKNAMES: _nicknames_questions,
    Kind.DATES: _dates_questions,
    Kind.KINSHIP: _kinship_questions,
    Kind.LOCATIONS: _locations_questions,
    Kind.HIDDEN: _hidden_questions,
    Kind.EMOJIS: _emojis_questions,
    Kind.AGES: _ages_questions,
    Kind.ANECDOTES: _anecdotes_questions,
    Kind.EYES: _eyes_questions,
    Kind.EYES_GROWN: _grown_questions,
}


# ---------------------------------------------------------------------------
# Playing
# ---------------------------------------------------------------------------


def scored_today(user, kind):
    start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    return QuizAttempt.objects.filter(
        user=user, kind=kind, scored=True, created_at__gte=start
    ).count()


def scored_left(user, kind):
    """Quizzes of `kind` that still give points today (0 for non-players)."""
    if not user.is_player:
        return 0
    return max(0, DAILY_SCORED - scored_today(user, kind))


@transaction.atomic
def offered_kinds():
    """The quiz kinds on offer, in ORDER: «Anécdotas» only with the anecdote game."""
    from catalog.services import anecdotes

    game = anecdotes.game_enabled()
    return [kind for kind in ORDER if game or kind != Kind.ANECDOTES]


def start(user, kind, rng=None):
    if kind not in BUILDERS or kind not in offered_kinds():
        raise ValidationError(_("Ese quiz no existe."))
    with hiding(user):
        info = availability(kind)
        if not info.ready:
            raise ValidationError(info.missing)
        rng = rng or random.Random()
        questions = BUILDERS[kind](rng)
    return QuizAttempt.objects.create(
        user=user,
        kind=kind,
        questions=questions,
        scored=scored_left(user, kind) > 0,
    )


def current_index(attempt):
    return len(attempt.answers)


def public_question(question):
    """What the browser may see of a question before it is answered."""
    return {key: value for key, value in question.items() if key not in PRIVATE_KEYS}


def _shown_at(attempt, index):
    timings = attempt.timings
    if index < len(timings) and timings[index].get("shown"):
        return datetime.fromisoformat(timings[index]["shown"])
    return None


@transaction.atomic
def mark_shown(attempt):
    """Record when the current question was first shown (reloading keeps the first time)
    and return the attempt, fresh from the database."""
    attempt = QuizAttempt.objects.select_for_update().get(pk=attempt.pk)
    index = current_index(attempt)
    if attempt.is_finished or _shown_at(attempt, index):
        return attempt
    timings = list(attempt.timings)
    timings.extend({} for _ in range(index + 1 - len(timings)))
    timings[index] = {**timings[index], "shown": timezone.now().isoformat()}
    attempt.timings = timings
    attempt.save(update_fields=["timings"])
    return attempt


def elapsed(attempt, index):
    """Seconds since question `index` was first shown (0 if it has not been yet)."""
    shown = _shown_at(attempt, index)
    return max(0.0, (timezone.now() - shown).total_seconds()) if shown else 0.0


def reveal_level(seconds):
    """Pixelation level reached after `seconds` (pixelate.SHARP once fully revealed)."""
    from gamification.services.pixelate import SHARP

    return min(SHARP, int(seconds // REVEAL_STEP))


def allowed_level(attempt, index):
    """Sharpest image level the player may see now for question `index`, or None if the
    question cannot be seen (not reached yet, or it has no photo)."""
    from gamification.services.pixelate import SHARP

    if not 0 <= index < len(attempt.questions) or "photo_id" not in attempt.questions[index]:
        return None
    if attempt.kind in EYE_KINDS:  # the whole photo is the answer: `eye_photo_allowed`
        return None
    current = current_index(attempt)
    if index < current or attempt.kind not in TIMED:
        return SHARP if index <= current else None
    if index > current:
        return None
    return reveal_level(elapsed(attempt, index))


def _checked_option(question, option):
    """The chosen option index, or the list of them when matching (one per face asked
    about, in order); ValidationError if it does not fit the question."""
    count = len(question["options"])
    matching = isinstance(question["answer"], list)
    values = option if matching else [option]
    if question.get("choose"):  # pick N people, in any order (anecdotes)
        try:
            picked = sorted({int(value) for value in (option or [])})
        except (TypeError, ValueError):
            picked = []
        if len(picked) != question["choose"] or not all(0 <= v < count for v in picked):
            raise ValidationError(_("Elige %(count)d personas.") % {"count": question["choose"]})
        return picked
    if not isinstance(values, (list, tuple)):
        values = [values]
    try:
        values = [int(value) for value in values]
    except (TypeError, ValueError):
        values = []
    expected = len(question["answer"]) if matching else 1
    if len(values) != expected or not all(0 <= value < count for value in values):
        if question.get("pairs"):
            raise ValidationError(_("Elige una mirada de mayor para cada una de pequeño."))
        if matching:
            raise ValidationError(_("Elige una persona para cada emoji."))
        raise ValidationError(_("Elige una de las opciones."))
    return values if matching else values[0]


def speed_points(seconds):
    for limit, points in SPEED_POINTS:
        if seconds < limit:
            return points
    return 1


@transaction.atomic
def answer(attempt, option):
    """Record the answer to the current question; finishes the quiz after the last one.
    `option` is an option index, or a list of them for a matching question. Returns
    (attempt, question, chosen index or list, right?)."""
    attempt = QuizAttempt.objects.select_for_update().get(pk=attempt.pk)
    if attempt.is_finished:
        raise ValidationError(_("Este quiz ya ha terminado."))
    index = current_index(attempt)
    question = attempt.questions[index]
    option = _checked_option(question, option)
    right = option == question["answer"]
    shown = _shown_at(attempt, index)
    seconds = round(elapsed(attempt, index), 1) if shown else None
    timings = list(attempt.timings)
    timings.extend({} for _ in range(index + 1 - len(timings)))
    timings[index] = {**timings[index], "seconds": seconds}
    gained = _points(attempt, question, option, seconds)
    attempt.answers = [*attempt.answers, option]
    attempt.timings = timings
    attempt.correct += int(right)
    attempt.points += gained
    fields = ["answers", "timings", "correct", "points"]
    if len(attempt.answers) == len(attempt.questions):
        attempt.finished_at = timezone.now()
        fields.append("finished_at")
    attempt.save(update_fields=fields)
    if "anecdote_id" in question:
        _anecdote_answered(attempt.user, question["anecdote_id"], right)
    if attempt.is_finished:
        award(attempt)
    return attempt, question, option, right


def _anecdote_answered(user, anecdote_id, right):
    from catalog.models import Anecdote
    from catalog.services import anecdotes

    anecdote = Anecdote.objects.filter(pk=anecdote_id).select_related("author").first()
    if anecdote is not None:
        anecdotes.answered(user, anecdote, right)


def _points(attempt, question, option, seconds):
    """Points of an answer: 3/2/1 by speed in timed kinds, the question's own (2 for child
    eyes) in the others and, matching eyes, one per right pair even if others are wrong."""
    if question.get("pairs"):
        return sum(
            1 for chosen, right in zip(option, question["answer"], strict=True) if chosen == right
        )
    if option != question["answer"]:
        return 0
    if attempt.kind in TIMED:
        # A question never shown (no time recorded) counts as a slow answer.
        return speed_points(seconds if seconds is not None else 1e9)
    return question.get("points", 1)


def answer_feedback(attempt, index):
    """(points earned, seconds taken) by the answer to question `index`."""
    question = attempt.questions[index]
    seconds = (attempt.timings[index] if index < len(attempt.timings) else {}).get("seconds")
    return _points(attempt, question, attempt.answers[index], seconds), seconds


def eye_strip_allowed(attempt, index, number):
    """Whether strip `number` of question `index` may be seen: reached and existing."""
    if attempt.kind not in EYE_KINDS or not 0 <= index < len(attempt.questions):
        return False
    crops = attempt.questions[index].get("crops", [])
    return 0 <= number < len(crops) and (attempt.is_finished or index <= current_index(attempt))


def eye_photo_allowed(attempt, index):
    """The whole photo of an eye question, only once it has been answered."""
    if attempt.kind not in EYE_KINDS or not 0 <= index < len(attempt.questions):
        return False
    return "photo_id" in attempt.questions[index] and index < len(attempt.answers)


def award(attempt, notify=True):
    """Points of a finished, scored quiz: those of its answers and a bonus for 10/10."""
    if not (attempt.scored and attempt.is_finished):
        return
    when = attempt.finished_at
    if attempt.points:
        scoring.award(attempt.user, "quiz", attempt.points, attempt, when=when, notify=notify)
    if attempt.correct == len(attempt.questions):
        scoring.award(
            attempt.user,
            perfect_reason(attempt.kind),
            PERFECT_BONUS,
            attempt,
            when=when,
            notify=notify,
        )


def result(attempt):
    """Points earned by a finished quiz and the badges unlocked with it."""
    from gamification.services.achievements import BY_CODE

    ref_type = attempt._meta.label_lower
    points = sum(
        ScoreEvent.objects.filter(
            user=attempt.user, ref_type=ref_type, ref_id=str(attempt.pk)
        ).values_list("points", flat=True)
    )
    codes = Achievement.objects.filter(
        user=attempt.user, unlocked_at__gte=attempt.finished_at
    ).values_list("code", flat=True)
    return points, [BY_CODE[code] for code in codes if code in BY_CODE]
