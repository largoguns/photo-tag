"""«¿De cuándo es esta foto?» (photo-date-estimate.md): estimate a photo's year from the
people in it, compared with the same people's dated photos, plus a few soft clues.

Two steps, so the evaluation can try settings without touching the database again:

- `gather(photo, user)` reads everything once: each person's dated reference faces with
  their «look» similarity (face_look), their apparent age (apparent_age), the birth and
  death limits (life_dates), the nearest dated photo of the same scan and the closest
  prints (photo_suggestions' print features).
- `combine(inputs, params)` turns that into an `Estimate`: one weighted bump per source over
  the years, clipped to the hard limits; the mode, the narrowest range with 70 % of the
  mass and a confidence.

Everything respects vetoes and only uses photos the user can see (Photo.objects.visible()).
"""

from dataclasses import dataclass, field

import numpy as np
from django.conf import settings
from django.core.cache import cache
from django.db.models import Min
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from catalog.models import CatalogSettings, Face, Photo
from catalog.services import face_look, face_quality, life_dates, photo_suggestions, vetoes

SOURCES = ("look", "age", "scan", "print", "first_seen")
LOOK_FLOOR = 0.3  # similarity that says nothing; weight = max(sim - floor, 0)²
DECADE_WEIGHT = 0.3  # a decade-only reference counts this much, at mid-decade
SCAN_HOPS = 3  # the same-scan neighbour: at most this many photos away
PRINT_REFS = 10  # closest prints used, and the fewest dated prints to use them
SHOWN = 3  # «Más parecidas» per person
MASS = 0.7  # the range holds this share of the mixture
TAIL, TAIL_YEARS = 0.02, 4  # each bump's thin tail outside its range
MIN_HALF_WIDTH = 2  # every bump spans at least ±2 years: a narrow one must not win by width
GATE = 0.7  # alta's ±1-year hit rate in the eval for «Proponer <año>» to be primary
COLOURS = 6  # person colours of the sheet (CSS: .date-c0 … .date-c5)
CACHE_SECONDS = 600
GENERATION = "date-estimate-generation"
HIGH, MEDIUM, LOW = "alta", "media", "baja"


def params(**overrides):
    """The settings of the estimate (DATE_EST_*), with `overrides` for the evaluation."""
    found = {
        "top_k": settings.DATE_EST_TOP_K,
        "look": settings.DATE_EST_W_LOOK,
        "age": settings.DATE_EST_W_AGE,
        "scan": settings.DATE_EST_W_SCAN,
        "print": settings.DATE_EST_W_PRINT,
        "first_seen": settings.DATE_EST_W_FIRST_SEEN,
    }
    found.update(overrides)
    return found


# ---------------------------------------------------------------------------
# What is gathered
# ---------------------------------------------------------------------------


@dataclass
class Reference:
    """A dated face of the person on another photo (one per photo)."""

    face_id: int
    photo_id: int
    year: int
    weak: bool  # decade-only date: year at mid-decade, weight × DECADE_WEIGHT
    box: tuple  # (x, y, w, h) in photo pixels
    similarity: float | None = None  # cosine of the looks, None without both


@dataclass
class PersonInput:
    person: object
    face: Face  # the person's face in the photo
    colour: int
    references: list = field(default_factory=list)
    age: tuple | None = None  # (first year, last year, confidence) from the apparent age
    first_seen: int | None = None  # earliest dated photo, for people without a birth date


@dataclass
class Clue:
    kind: str  # "scan", "limit", "first_seen", "print"
    label: str
    text: str


@dataclass
class Inputs:
    photo: Photo
    people: list
    limits: tuple  # (first year or None, last year or None)
    limit_clues: list
    scan: dict | None = None  # {"year", "low", "high", "strong", "photo_id"}
    prints: dict | None = None  # {"low", "high", "peak", "spread"}


def _year_of(precision, value):
    """(year, weak) of a dated photo: decade-only dates at mid-decade."""
    if precision == Photo.DatePrecision.DECADE:
        return value.year // 10 * 10 + 5, True
    return value.year, False


def _hidden_photos(user):
    """Photos showing a person `user` vetoed: never used as references."""
    ids = vetoes.vetoed_ids(user)
    if not ids:
        return None
    return Face.objects.filter(person_id__in=ids).values("photo_id")


def _visible(queryset, user, field="pk"):
    hidden = _hidden_photos(user)
    return queryset.exclude(**{f"{field}__in": hidden}) if hidden is not None else queryset


def own_faces(photo, user):
    """One face per identified person (not a pet, not vetoed) in `photo`, the largest."""
    faces = vetoes.hide(
        Face.objects.filter(
            photo=photo, status=Face.Status.ACTIVE, person__isnull=False, person__is_pet=False
        ).select_related("person", "photo", "apparent_age"),
        user,
        "person_id",
    )
    best = {}
    for face in faces:
        current = best.get(face.person_id)
        if current is None or face.w * face.h > current.w * current.h:
            best[face.person_id] = face
    return sorted(best.values(), key=lambda face: (face.x, face.pk))


def _references(photo, people, user):
    """{person pk: [Reference]}: usable active faces of those people on other visible dated
    photos, one per photo (the most alike, else the largest)."""
    rows = _visible(
        Face.objects.filter(
            person_id__in=[p.person.pk for p in people],
            status=Face.Status.ACTIVE,
            photo__discarded=False,
            photo__scan__reviewed=True,
            photo__date_value__isnull=False,
        )
        .exclude(photo_id=photo.pk)
        .filter(face_quality.usable_q()),
        user,
        "photo_id",
    ).values_list(
        "pk",
        "person_id",
        "photo_id",
        "photo__date_precision",
        "photo__date_value",
        "look_embedding",
        "x",
        "y",
        "w",
        "h",
        "landmarks",
    )
    own = {p.person.pk: p.face for p in people}
    found = {pk: {} for pk in own}
    for pk, person_id, photo_id, precision, value, look, x, y, w, h, landmarks in rows:
        if not face_quality.frontal(x, y, w, h, landmarks):
            continue
        year, weak = _year_of(precision, value)
        mine = own[person_id].look_embedding
        similarity = None
        if look is not None and mine is not None:
            a, b = face_look.from_bytes(mine), face_look.from_bytes(look)
            if len(a) == len(b):
                similarity = float(a @ b)
        ref = Reference(pk, photo_id, year, weak, (x, y, w, h), similarity)
        current = found[person_id].get(photo_id)
        if current is None or _better(ref, current):
            found[person_id][photo_id] = ref
    return {pk: list(refs.values()) for pk, refs in found.items()}


def _better(ref, other):
    if (ref.similarity is None) != (other.similarity is None):
        return ref.similarity is not None
    if ref.similarity is not None and ref.similarity != other.similarity:
        return ref.similarity > other.similarity
    return ref.box[2] * ref.box[3] > other.box[2] * other.box[3]


def _age(face):
    """(first year, last year, confidence) from the face's apparent age and the birth."""
    age = getattr(face, "apparent_age", None)
    birth = life_dates.birth_period(face.person)
    if age is None or birth is None:
        return None
    return birth[0].year + age.low, birth[1].year + age.high, float(age.confidence)


def _first_seen(photo, people, user):
    """{person pk: year of their earliest dated visible photo} for people without a birth."""
    ids = [p.person.pk for p in people if life_dates.birth_period(p.person) is None]
    if not ids:
        return {}
    rows = (
        _visible(
            Face.objects.filter(
                person_id__in=ids,
                status=Face.Status.ACTIVE,
                photo__discarded=False,
                photo__scan__reviewed=True,
                photo__date_value__isnull=False,
            ).exclude(photo_id=photo.pk),
            user,
            "photo_id",
        )
        .values("person_id")
        .annotate(first=Min("photo__date_value"))
    )
    return {row["person_id"]: row["first"].year for row in rows}


def _limits(persons, today):
    """((first year, last year), [Clue]): not before anyone's birth, not after anyone's
    death (nor after today)."""
    found = life_dates.possible_range(None, persons) if persons else None
    first = last = None
    clues = []
    label = _("Límites de las personas")
    if found and found["start"]:
        first = found["start"].year
        person = found["born"]
        clues.append(
            Clue(
                "limit",
                label,
                _("%(name)s nació en %(date)s")
                % {
                    "name": person.shown_name,
                    "date": life_dates.date_label(person.birth_date, person.birth_precision),
                },
            )
        )
    if found and found["end"]:
        last = found["end"].year
        person = found["died"]
        clues.append(
            Clue(
                "limit",
                label,
                _("%(name)s falleció en %(date)s")
                % {
                    "name": person.shown_name,
                    "date": life_dates.date_label(person.death_date, person.death_precision),
                },
            )
        )
    last = min(last, today.year) if last is not None else today.year
    return (first, last), clues


def _scan_neighbour(photo, user):
    """The nearest dated photo of the same scan (±SCAN_HOPS by index), or None. Strong when
    it looks like the same moment (same scan and alike scene, as photo_suggestions)."""
    rows = list(
        _visible(
            Photo.objects.visible().filter(
                scan_id=photo.scan_id,
                index__gte=photo.index - SCAN_HOPS,
                index__lte=photo.index + SCAN_HOPS,
                date_value__isnull=False,
            ),
            user,
        )
        .exclude(pk=photo.pk)
        .values_list("pk", "index", "date_precision", "date_value", "scene_embedding")
    )
    if not rows:
        return None
    pk, _index, precision, value, scene = min(rows, key=lambda r: (abs(r[1] - photo.index), r[1]))
    own = Photo.objects.filter(pk=photo.pk).values_list("scene_embedding", flat=True).first()
    strong = False
    if own is not None and scene is not None:
        a = np.frombuffer(bytes(own), dtype=np.float16).astype(np.float32)
        b = np.frombuffer(bytes(scene), dtype=np.float16).astype(np.float32)
        if len(a) == len(b):
            strong = float(a @ b) >= photo_suggestions.MOMENT_SAME_SCAN
    if precision == Photo.DatePrecision.DECADE:
        low, high = value.year // 10 * 10, value.year // 10 * 10 + 9
        year = low + 5
    else:
        year = value.year
        low, high = (year, year) if strong else (year - 1, year + 1)
    return {"year": year, "low": low, "high": high, "strong": strong, "photo_id": pk}


def _prints(photo, user):
    """{"low", "high", "peak", "spread"} from the PRINT_REFS dated photos with the closest
    print features, or None (no features, or fewer than PRINT_REFS dated prints)."""
    own = Photo.objects.filter(pk=photo.pk).values_list("print_features", flat=True).first()
    if not own:
        return None
    rows = list(
        _visible(
            Photo.objects.visible().filter(date_value__isnull=False, print_features__isnull=False),
            user,
        )
        .exclude(pk=photo.pk)
        .values_list("date_precision", "date_value", "print_features")
    )
    rows = [row for row in rows if row[2]]
    if len(rows) < PRINT_REFS:
        return None
    prints = np.array([photo_suggestions._print_row(r[2]) for r in rows], dtype=np.float32)
    scales = np.array(
        [photo_suggestions.PRINT_SCALES[k] for k in photo_suggestions.PRINT_KEYS], np.float32
    )
    squares = ((prints - np.array(photo_suggestions._print_row(own))) / scales) ** 2
    known = ~np.isnan(squares)
    counts = known.sum(axis=1)
    if not counts.any():
        return None
    sums = np.where(known, squares, 0).sum(axis=1)
    distance = np.divide(sums, counts, out=np.full(len(rows), np.inf), where=counts > 0)
    order = np.argsort(distance)[:PRINT_REFS]
    years = sorted(_year_of(rows[i][0], rows[i][1])[0] for i in order if np.isfinite(distance[i]))
    if len(years) < PRINT_REFS:
        return None
    low, high = int(np.percentile(years, 20)), int(np.percentile(years, 80))
    return {
        "low": low,
        "high": high,
        "peak": int(np.median(years)),
        "spread": high - low,
    }


def gather(photo, user, today=None, compute_looks=True):
    """Everything the estimate needs, read once. `compute_looks`: the photo's own faces
    without a look get it now (the evaluation leaves them as they are)."""
    today = today or timezone.localdate()
    faces = own_faces(photo, user)
    if compute_looks:
        faces = face_look.ensure(faces)
    people = [
        PersonInput(person=face.person, face=face, colour=i % COLOURS, age=_age(face))
        for i, face in enumerate(faces)
    ]
    if people:
        refs = _references(photo, people, user)
        first = _first_seen(photo, people, user)
        for item in people:
            item.references = refs.get(item.person.pk, [])
            item.first_seen = first.get(item.person.pk)
    limits, limit_clues = _limits([p.person for p in people], today)
    return Inputs(
        photo=photo,
        people=people,
        limits=limits,
        limit_clues=limit_clues,
        scan=_scan_neighbour(photo, user),
        prints=_prints(photo, user),
    )


# ---------------------------------------------------------------------------
# The estimate
# ---------------------------------------------------------------------------


@dataclass
class Source:
    kind: str  # "person", "scan", "print"
    low: int
    high: int
    peak: int
    weight: float
    person: object = None


@dataclass
class PersonResult:
    person: object
    face: Face
    colour: int
    references: list  # every dated reference (the timeline's dots)
    top: list  # the SHOWN most alike references
    year: int | None = None
    low: int | None = None
    high: int | None = None
    confidence: float = 0.0
    disparate: bool = False  # look and apparent age disagree
    sources: tuple = ()  # ("look",), ("age",) or ("look", "age")
    first_seen: int | None = None

    @property
    def label(self):
        """«≈ 1978», «≈ 1977–80»."""
        if self.year is None:
            return ""
        if self.low == self.high:
            return f"≈ {self.low}"
        end = str(self.high)[2:] if self.low // 100 == self.high // 100 else str(self.high)
        return f"≈ {self.low}–{end}"


@dataclass
class Estimate:
    photo: Photo
    people: list
    clues: list
    year: int | None = None
    low: int | None = None
    high: int | None = None
    confidence: str = ""
    agreement: float = 0.0
    summary: str = ""
    sources: list = field(default_factory=list)
    limits: tuple = (None, None)

    @property
    def found(self):
        return self.year is not None


def weighted_quantile(values, weights, q):
    order = np.argsort(values, kind="stable")
    values = np.asarray(values, dtype=np.float64)[order]
    cumulative = np.cumsum(np.asarray(weights, dtype=np.float64)[order])
    return float(values[min(np.searchsorted(cumulative, q * cumulative[-1]), len(values) - 1)])


def look_estimate(refs, top_k):
    """(year, low, high, confidence) from the top-K most alike references, or None."""
    alike = sorted((r for r in refs if r.similarity is not None), key=lambda r: -r.similarity)[
        :top_k
    ]
    weights = [
        max(r.similarity - LOOK_FLOOR, 0) ** 2 * (DECADE_WEIGHT if r.weak else 1) for r in alike
    ]
    if not alike or sum(weights) <= 0:
        return None
    years = [r.year for r in alike]
    year = round(weighted_quantile(years, weights, 0.5))
    low = min(round(weighted_quantile(years, weights, 0.2)), year - 1)
    high = max(round(weighted_quantile(years, weights, 0.8)), year + 1)
    used = sum(1 for w in weights if w > 0)
    closeness = float(np.clip((alike[0].similarity - LOOK_FLOOR) / 0.5, 0, 1))
    confidence = min(1.0, used / max(1, top_k)) * closeness
    return year, low, high, confidence


def _look(item, top_k):
    """look_estimate of a person, kept per TOP_K: the evaluation's grid tries many weights
    with the same inputs."""
    cached = item.__dict__.setdefault("_looks", {})
    if top_k not in cached:
        cached[top_k] = look_estimate(item.references, top_k)
    return cached[top_k]


def _person(item, settings_, sources):
    """The person's PersonResult and their Source for the mixture (or None)."""
    alike = sorted(
        (r for r in item.references if r.similarity is not None), key=lambda r: -r.similarity
    )
    result = PersonResult(
        person=item.person,
        face=item.face,
        colour=item.colour,
        references=sorted(item.references, key=lambda r: r.year),
        top=alike[:SHOWN],
        first_seen=item.first_seen,
    )
    look = _look(item, settings_["top_k"]) if "look" in sources else None
    age = item.age if "age" in sources else None
    weight = 0.0
    if look and age:
        low, high = max(look[1], age[0]), min(look[2], age[1])
        if low <= high:
            year = min(max(look[0], low), high)
            confidence = 1 - (1 - look[3]) * (1 - age[2])
            weight = look[3] * settings_["look"] + age[2] * settings_["age"]
            result.sources = ("look", "age")
        else:
            year, low, high, confidence = look
            weight = look[3] * settings_["look"]
            result.disparate = True
            result.sources = ("look",)
    elif look:
        year, low, high, confidence = look
        weight = look[3] * settings_["look"]
        result.sources = ("look",)
    elif age:
        low, high, confidence = age
        year = round((low + high) / 2)
        weight = confidence * settings_["age"]
        result.sources = ("age",)
    else:
        return result, None
    result.year, result.low, result.high, result.confidence = year, low, high, confidence
    if weight <= 0:
        return result, None
    return result, Source("person", low, high, year, weight, item.person)


def _bump(years, low, high, peak):
    """A triangular bump over [low, high] (at least ±MIN_HALF_WIDTH around `peak`) with
    its top at `peak`, of mass 1, plus a thin tail outside it: when the hard limits cut the
    whole range off, the years next to the limit are still the most likely. The minimum
    width keeps a one-year source from piling all its mass on one year and winning the
    mode with a small weight."""
    low, high = min(low, peak - MIN_HALF_WIDTH), max(high, peak + MIN_HALF_WIDTH)
    left, right = peak - low + 1, high - peak + 1
    values = np.where(years <= peak, 1 - (peak - years) / left, 1 - (years - peak) / right)
    values = np.clip(values, 0, None)
    outside = np.maximum(low - years, years - high).clip(min=0)
    values = values + TAIL * np.exp(-outside / TAIL_YEARS) * (outside > 0)
    total = values.sum()
    return values / total if total else values


def narrowest(mass, share=MASS):
    """(i, j) of the narrowest run of `mass` holding `share` of it (the first one)."""
    total = mass.sum()
    cumulative = np.concatenate([[0.0], np.cumsum(mass)])
    best = (0, len(mass) - 1)
    for i in range(len(mass)):
        j = int(np.searchsorted(cumulative, cumulative[i] + share * total - 1e-9)) - 1
        if j >= len(mass):
            break
        j = max(j, i)
        if j - i < best[1] - best[0]:
            best = (i, j)
    return best


def _level(width, agreement, sources=2):
    """alta / media / baja from the range's width and the share of sources that agree;
    a single source has nothing to agree with, so it is never alta."""
    level = 0 if width <= 2 else 1 if width <= 5 else 2
    if agreement < 0.5:
        level = min(2, level + 1)
    if sources < 2:
        level = max(level, 1)
    return (HIGH, MEDIUM, LOW)[level]


def combine(inputs, settings_=None, sources=SOURCES, texts=True):
    """The Estimate from `inputs` with these weights, using only `sources`. `texts`: the
    clues and the summary (the evaluation's grid leaves them out, for speed)."""
    settings_ = settings_ or params()
    people, mixture = [], []
    for item in inputs.people:
        result, source = _person(item, settings_, sources)
        people.append(result)
        if source:
            mixture.append(source)
    clues = []
    scan = inputs.scan if "scan" in sources else None
    # Photos next to each other in an album are often from other moments (the eval: 43 %
    # within ±1 year): the neighbour only weighs in when it looks like the same moment;
    # otherwise it is just a clue.
    if scan and scan["strong"]:
        mixture.append(Source("scan", scan["low"], scan["high"], scan["year"], settings_["scan"]))
    if scan and texts:
        text = (
            _("La foto de al lado es de %(year)s y comparte carrete")
            if scan["strong"]
            else _("La foto de al lado en el escaneo es de %(year)s")
        )
        clues.append(Clue("scan", _("Mismo escaneo"), text % {"year": scan["year"]}))
    clues += inputs.limit_clues
    seen = []
    if "first_seen" in sources:
        for item in people:
            if item.first_seen is not None:
                seen.append(item.first_seen)
            if item.first_seen is not None and texts:
                clues.append(
                    Clue(
                        "first_seen",
                        _("Primera foto"),
                        _("%(name)s no sale en fotos antes de %(year)s")
                        % {"name": item.person.shown_name, "year": item.first_seen},
                    )
                )
    prints = inputs.prints if "print" in sources else None
    if prints:
        confidence = 1 / (1 + prints["spread"] / 5)
        mixture.append(
            Source(
                "print",
                prints["low"],
                prints["high"],
                prints["peak"],
                confidence * settings_["print"],
            )
        )
    if prints and texts:
        clues.append(
            Clue(
                "print",
                _("Papel y revelado"),
                _("Borde y tono como las copias de %(a)s–%(b)s")
                % {"a": prints["low"], "b": prints["high"]},
            )
        )
    estimate = Estimate(
        photo=inputs.photo, people=people, clues=clues, sources=mixture, limits=inputs.limits
    )
    mixture = [s for s in mixture if s.weight > 0]
    if not mixture:
        return estimate
    first, last = inputs.limits
    start = min(s.low for s in mixture) - 2
    end = max(s.high for s in mixture) + 2
    if first is not None and first > end:
        end = first + 2
    if last is not None and last < start:
        start = last - 2
    years = np.arange(start, end + 1)
    mass = np.zeros(len(years))
    for source in mixture:
        mass += source.weight * _bump(years, source.low, source.high, source.peak)
    penalty = min(0.9, settings_["first_seen"])
    for year in seen:
        mass[years < year] *= 1 - penalty
    if first is not None:
        mass[years < first] = 0
    if last is not None:
        mass[years > last] = 0
    if mass.sum() <= 0:
        return estimate
    i, j = narrowest(mass)
    estimate.year = int(years[int(np.argmax(mass))])
    estimate.low, estimate.high = int(years[i]), int(years[j])
    estimate.low = min(estimate.low, estimate.year)
    estimate.high = max(estimate.high, estimate.year)
    agreeing = [s for s in mixture if s.low <= estimate.year <= s.high]
    estimate.agreement = len(agreeing) / len(mixture)
    estimate.confidence = _level(estimate.high - estimate.low, estimate.agreement, len(mixture))
    estimate.summary = _summary(agreeing, mixture) if texts else ""
    return estimate


def _summary(agreeing, mixture):
    """The strongest 1–2 reasons: «Coinciden las 3 personas y la foto de al lado en el
    escaneo», «Por el parecido de Mamá», «Por el papel y el revelado»."""
    persons = [s for s in agreeing if s.kind == "person"]
    total = sum(1 for s in mixture if s.kind == "person")
    scan = any(s.kind == "scan" for s in agreeing)
    printed = any(s.kind == "print" for s in agreeing)
    if len(persons) > 1 and len(persons) == total:
        first = _("Coinciden las %(n)s personas") % {"n": len(persons)}
    elif len(persons) > 1:
        first = _("Coinciden %(n)s de las %(total)s personas") % {
            "n": len(persons),
            "total": total,
        }
    elif persons:
        first = _("Por el parecido de %(name)s") % {"name": persons[0].person.shown_name}
    elif scan:
        return _("Por la foto de al lado en el escaneo")
    elif printed:
        return _("Por el papel y el revelado")
    else:
        return ""
    if scan:
        return _("%(first)s y la foto de al lado en el escaneo") % {"first": first}
    return first


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------


def generation():
    return cache.get(GENERATION, 0)


def bump():
    """An accepted date or face identity changed: every cached estimate is stale."""
    try:
        cache.incr(GENERATION)
    except ValueError:
        cache.set(GENERATION, 1, None)


def _cache_key(photo, user):
    version = getattr(user, "veto_version", 0) if user is not None else 0
    owner = getattr(user, "pk", 0) if version else 0
    date = f"{photo.date_precision}{photo.date_value}" if photo.date_value else "-"
    return f"date-estimate:{photo.pk}:{owner}:{version}:{date}:{generation()}"


def estimate(photo, user, today=None):
    """The photo's Estimate for `user` (cached 10 minutes), or None when nobody in it can
    be compared and there are no clues."""
    key = _cache_key(photo, user)
    found = cache.get(key)
    if found is None:
        inputs = gather(photo, user, today)
        found = combine(inputs) if inputs.people or inputs.scan or inputs.prints else False
        cache.set(key, found, CACHE_SECONDS)
    return found or None


def available(photo, user):
    """Whether the sheet has something to compare: an identified person (not a pet) with at
    least 2 usable dated reference faces, or a dated photo next to it in the scan."""
    faces = own_faces(photo, user)
    if faces:
        counts = (
            _visible(
                Face.objects.filter(
                    person_id__in=[f.person_id for f in faces],
                    status=Face.Status.ACTIVE,
                    photo__discarded=False,
                    photo__scan__reviewed=True,
                    photo__date_value__isnull=False,
                )
                .exclude(photo_id=photo.pk)
                .filter(face_quality.usable_q()),
                user,
                "photo_id",
            )
            .values_list("person_id", "photo_id")
            .distinct()
        )
        per_person = {}
        for person_id, _photo_id in counts:
            per_person[person_id] = per_person.get(person_id, 0) + 1
            if per_person[person_id] >= 2:
                return True
    return (
        _visible(
            Photo.objects.visible().filter(
                scan_id=photo.scan_id,
                index__gte=photo.index - SCAN_HOPS,
                index__lte=photo.index + SCAN_HOPS,
                date_value__isnull=False,
            ),
            user,
        )
        .exclude(pk=photo.pk)
        .exists()
    )


def year_is_primary(found):
    """The gate (4): «Proponer <año>» is the primary button only at confidence alta and
    when alta's ±1-year hit rate in the eval reached GATE."""
    if found is None or found.confidence != HIGH:
        return False
    hits = CatalogSettings.load().date_estimate_high_hits
    return hits is not None and hits >= GATE


def confidence_text(level):
    return {
        HIGH: _("confianza alta"),
        MEDIUM: _("confianza media"),
        LOW: _("confianza baja"),
    }.get(level, "")


def birth_text(person, dated):
    """«nació en 1952 · 46 fechadas», «sin fecha de nacimiento · 22 fechadas»."""
    count = ngettext("%(n)s fechada", "%(n)s fechadas", dated) % {"n": dated}
    birth = life_dates.birth_period(person)
    if birth is None:
        return f"{_('sin fecha de nacimiento')} · {count}"
    date = life_dates.date_label(person.birth_date, person.birth_precision)
    return f"{_('nació en %(date)s') % {'date': date}} · {count}"


def age_then(person, photo):
    """«Mamá tenía 26 años» in `photo` (babies in months), or ""."""
    when = life_dates.photo_period(photo)
    text = life_dates.age_text(
        life_dates.age_range(person, when), months=life_dates.month_range(person, when)
    )
    if not text:
        return ""
    return _("%(name)s tenía %(age)s") % {"name": person.shown_name, "age": text}


# ---------------------------------------------------------------------------
# The sheet (5)
# ---------------------------------------------------------------------------


def _pct(value):
    """A CSS percentage, never localised («12.5%», not «12,5%»)."""
    return f"{value:.3f}%"


def _box(box, photo):
    x, y, w, h = box
    width, height = max(1, photo.width), max(1, photo.height)
    return {
        "left": _pct(100 * x / width),
        "top": _pct(100 * y / height),
        "width": _pct(100 * w / width),
        "height": _pct(100 * h / height),
    }


def _ratio(photo):
    return f"{max(1, photo.width) / max(1, photo.height):.4f}"


def sheet(photo, user, found=None):
    """What `_date_estimate_sheet.html` shows: the people's rows with their timelines, the
    pager of «Más parecidas», the clues and the footer."""
    from catalog.services import photo_events

    found = found if found is not None else estimate(photo, user)
    if found is None:
        return {
            "found": None,
            "rows": [],
            "items": [],
            "boxes": [],
            "ratio": _ratio(photo),
            "has_references": False,
        }
    # The pager: every person's most alike, ordered by similarity.
    pairs = [(row_index, ref) for row_index, row in enumerate(found.people) for ref in row.top]
    pairs.sort(key=lambda pair: -pair[1].similarity)
    photos = Photo.objects.select_related("location").in_bulk([ref.photo_id for _i, ref in pairs])
    items, index_of = [], {}
    for row_index, ref in pairs:
        other = photos.get(ref.photo_id)
        if other is None:
            continue
        row = found.people[row_index]
        events = [photo_events.label(event) for event in photo_events.events_of(other)]
        index_of[ref.face_id] = len(items)
        items.append(
            {
                "index": len(items),
                "row": row_index,
                "colour": row.colour,
                "person": row.person,
                "photo": other,
                "ratio": _ratio(other),
                "box": _box(ref.box, other),
                "date": other.date_label(),
                "year": ref.year,
                "age": age_then(row.person, other),
                "event": events[0] if events else "",
            }
        )
    # The timeline's axis: every reference, range and limit, ±2 years.
    years = [ref.year for row in found.people for ref in row.references]
    years += [y for row in found.people for y in (row.low, row.high) if y is not None]
    years += [y for y in (found.low, found.high) if y is not None]
    first, last = found.limits
    if first is not None:
        years.append(first)
    if last is not None and last < timezone.localdate().year:
        years.append(last)
    start = (min(years) if years else (found.year or 1970)) - 2
    end = (max(years) if years else (found.year or 1970)) + 2
    span = max(1, end - start)

    def at(year):
        return _pct(100 * (year - start) / span)

    ticks = [{"year": year, "left": at(year)} for year in range((start + 4) // 5 * 5, end + 1, 5)]
    rows = []
    for row_index, row in enumerate(found.people):
        top_ids = {ref.face_id for ref in row.top}
        dots = [
            {
                "left": at(ref.year),
                "year": ref.year,
                "item": index_of.get(ref.face_id) if ref.face_id in top_ids else None,
            }
            for ref in row.references
        ]
        band = None
        if row.low is not None:
            band = {
                "left": at(row.low - 0.5),
                "width": _pct(100 * (row.high - row.low + 1) / span),
            }
        faces = [
            {"face_id": ref.face_id, "year": ref.year, "item": index_of[ref.face_id]}
            for ref in row.top
            if ref.face_id in index_of
        ]
        rows.append(
            {
                "index": row_index,
                "result": row,
                "meta": birth_text(row.person, len(row.references)),
                "dots": sorted(dots, key=lambda dot: dot["item"] is not None),
                "band": band,
                "faces": faces,
            }
        )
    boxes = [
        {"row": i, "colour": row.colour, "box": _box(_face_box(row.face), photo)}
        for i, row in enumerate(found.people)
    ]
    current = items[0]["row"] if items else None
    decade = found.year // 10 * 10 if found.year is not None else None
    has_year = (
        photo.date_value is not None
        and photo.date_precision in (Photo.DatePrecision.YEAR, Photo.DatePrecision.EXACT)
        and photo.date_value.year == found.year
    )
    has_decade = (
        photo.date_value is not None
        and photo.date_precision == Photo.DatePrecision.DECADE
        and photo.date_value.year // 10 * 10 == decade
    )
    return {
        "found": found,
        "rows": rows,
        "items": items,
        "boxes": boxes,
        "current_row": current,
        "ticks": ticks,
        "ratio": _ratio(photo),
        "clues": found.clues[:3],
        "decade": decade,
        "has_year": has_year,
        "has_decade": has_decade,
        "year_primary": year_is_primary(found),
        "confidence_text": confidence_text(found.confidence),
        "has_references": any(row.references for row in found.people),
    }


def _face_box(face):
    return face.x, face.y, face.w, face.h
