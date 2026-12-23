"""Event, year and location suggestions from similar photos (spec section 5.18).

A photo is compared with every photo that already has an accepted event, date or location,
combining four signals:

- ``visual``: cosine of the MobileNetV2 scene fingerprints (same room, decoration, scenery);
- ``print``: how alike the paper prints are (colour or black and white, tone, size, border);
- ``scan``: both come from the same scan (same album page);
- ``people``: Jaccard overlap of the people accepted in each photo.

They are combined per field with a noisy-OR, ``1 - prod(1 - w_i * s_i)``: one strong signal is
enough and several weaker ones reinforce each other. Only suggestions: a value is always
accepted through a proposal and its votes.
"""

from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np
from django.conf import settings
from django.db.models import Q
from django.utils.translation import gettext as _

from catalog.models import EventType, Face, Location, Photo, PhotoEvent, Proposal, event_key
from catalog.services import photo_events

EVENT, DATE, LOCATION = "event", "date", "location"
FIELDS = (EVENT, DATE, LOCATION)
SIGNALS = ("visual", "print", "scan", "people")

# How much each signal says about each field (tuned with `manage.py evaluate_suggestions`).
WEIGHTS = {
    EVENT: {"visual": 0.85, "print": 0.25, "scan": 0.6, "people": 0.55},
    # A print alone stays below the threshold: many photos share the same kind of print.
    DATE: {"visual": 0.5, "print": 0.45, "scan": 0.6, "people": 0.3},
    LOCATION: {"visual": 0.9, "print": 0.1, "scan": 0.5, "people": 0.3},
}
# Scene cosine below the floor says nothing (unrelated photos score 0.3-0.55); at FULL and
# above it is the same scene.
VISUAL_FLOOR, VISUAL_FULL = 0.55, 0.85
# Differences between prints are divided by these scales before averaging.
PRINT_SCALES = {
    "colorfulness": 15.0,
    "a": 5.0,
    "b": 5.0,
    "lightness": 35.0,
    "contrast": 30.0,
    "aspect": 0.08,
    "border": 0.5,
    "size_cm": 1.5,
}
PRINT_KEYS = tuple(PRINT_SCALES)
PRINT_FLOOR = 0.3
# Year estimate: nearest dated photos, their accepted spread and decade-only photos' weight.
DATE_NEIGHBOURS = 7
DATE_AGREE_YEARS = 2
DATE_SPREAD_YEARS = 3
DECADE_ONLY_WEIGHT = 0.5


@dataclass
class Suggestion:
    field: str
    score: float
    reason: str
    reference_id: int | None = None
    event_type: EventType | None = None
    description: str = ""
    location: Location | None = None
    precision: str = ""
    year: int | None = None
    # Batch tagging: how many of the selected photos already have this value.
    have: int = 0
    reference: Photo | None = None

    @property
    def strong(self):
        return self.score >= settings.SCENE_MATCH_STRONG

    @property
    def label(self):
        return _("muy probable") if self.strong else _("posible")

    @property
    def reason_label(self):
        if self.reason == "selected":
            return _("Ya la tienen %(count)s de las seleccionadas") % {"count": self.have}
        return {
            "visual": _("Se parece"),
            "print": _("Copia parecida"),
            "scan": _("Mismo escaneo"),
            "people": _("Mismas personas"),
        }.get(self.reason, "")

    @property
    def text(self):
        if self.field == EVENT:
            name = self.event_type.localized_name
            return f"{name} · {self.description}" if self.description else name
        if self.field == LOCATION:
            return self.location.name
        if self.precision == Photo.DatePrecision.DECADE:
            return _("Década de %(decade)s") % {"decade": self.year}
        return str(self.year)

    @property
    def compare_query(self):
        """Its value as the query of the comparison (suggestions-faces-withdraw-compare.md)."""
        from urllib.parse import urlencode

        if self.field == EVENT:
            return urlencode({"event_type": self.event_type.pk, "description": self.description})
        if self.field == LOCATION:
            return urlencode({"location": self.location.pk})
        return urlencode({"precision": self.precision, "year": self.year})

    @property
    def key(self):
        if self.field == EVENT:
            return (self.event_type.pk, self.description)
        if self.field == LOCATION:
            return self.location.pk
        return (self.precision, self.year)


@dataclass
class Entry:
    """What the index knows about one photo."""

    pk: int
    scan_id: int
    vector: np.ndarray | None
    features: dict | None
    people: frozenset = field(default_factory=frozenset)
    # Accepted events: (type id, description) each (docs/spec/multiple-events.md).
    events: frozenset = field(default_factory=frozenset)
    location_id: int | None = None
    date: tuple | None = None


_COLUMNS = (
    "pk",
    "scan_id",
    "scene_embedding",
    "print_features",
    "date_precision",
    "date_value",
    "location_id",
)


def _entries(queryset):
    rows = list(queryset.values_list(*_COLUMNS))
    people = defaultdict(set)
    faces = Face.objects.filter(
        status=Face.Status.ACTIVE, person__isnull=False, photo_id__in=[r[0] for r in rows]
    )
    for photo_id, person_id in faces.values_list("photo_id", "person_id"):
        people[photo_id].add(person_id)
    events = defaultdict(set)
    accepted = PhotoEvent.objects.filter(photo_id__in=[r[0] for r in rows])
    for photo_id, type_id, description in accepted.values_list(
        "photo_id", "event_type_id", "description"
    ):
        events[photo_id].add((type_id, description))
    entries = []
    for pk, scan_id, blob, features, precision, day, location_id in rows:
        entries.append(
            Entry(
                pk=pk,
                scan_id=scan_id,
                vector=np.frombuffer(bytes(blob), dtype=np.float16).astype(np.float32)
                if blob
                else None,
                features=features or None,
                people=frozenset(people[pk]),
                events=frozenset(events[pk]),
                location_id=location_id,
                date=(precision, day.year) if day else None,
            )
        )
    return entries


def _print_row(features):
    return [
        np.nan if not features or features.get(k) is None else float(features[k])
        for k in PRINT_KEYS
    ]


class SceneIndex:
    """Every photo with an accepted event, date or location, loaded once per request."""

    def __init__(self):
        catalogued = Photo.objects.visible().filter(
            Q(pk__in=PhotoEvent.objects.values("photo_id"))
            | Q(date_value__isnull=False)
            | Q(location__isnull=False)
        )
        self.references = _entries(catalogued)
        self.by_pk = {e.pk: i for i, e in enumerate(self.references)}
        dim = next((len(e.vector) for e in self.references if e.vector is not None), 0)
        self.vectors = np.zeros((len(self.references), dim), dtype=np.float32)
        for i, entry in enumerate(self.references):
            if entry.vector is not None:
                self.vectors[i] = entry.vector
        self.prints = np.array(
            [_print_row(e.features) for e in self.references], dtype=np.float32
        ).reshape(len(self.references), len(PRINT_KEYS))
        self.scales = np.array([PRINT_SCALES[k] for k in PRINT_KEYS], dtype=np.float32)
        self.event_types = EventType.objects.filter(active=True, is_provisional=False).in_bulk()
        self.locations = Location.objects.enabled().in_bulk()

    # --- similarity ----------------------------------------------------------------------

    def entry_for(self, photo):
        """The index entry of a photo (a reference or not)."""
        if photo.pk in self.by_pk:
            return self.references[self.by_pk[photo.pk]]
        found = _entries(Photo.objects.filter(pk=photo.pk))
        return found[0] if found else None

    def signals(self, target):
        """Each signal (0-1) between `target` and every reference."""
        count = len(self.references)
        visual = np.zeros(count, dtype=np.float32)
        if target.vector is not None and self.vectors.shape[1] == len(target.vector):
            cosine = self.vectors @ target.vector
            visual = np.clip((cosine - VISUAL_FLOOR) / (VISUAL_FULL - VISUAL_FLOOR), 0, 1)

        printed = np.zeros(count, dtype=np.float32)
        if target.features and count:
            diff = (self.prints - np.array(_print_row(target.features))) / self.scales
            squares = diff**2
            known = ~np.isnan(squares)
            sums = np.where(known, squares, 0).sum(axis=1)
            counts = known.sum(axis=1)
            mean = np.divide(sums, counts, out=np.full(count, np.inf), where=counts > 0)
            distance = np.sqrt(mean)
            printed = np.clip((np.exp(-distance) - PRINT_FLOOR) / (1 - PRINT_FLOOR), 0, 1)

        scan = np.array([e.scan_id == target.scan_id for e in self.references], dtype=np.float32)
        people = np.zeros(count, dtype=np.float32)
        if target.people:
            for i, entry in enumerate(self.references):
                if entry.people:
                    union = len(entry.people | target.people)
                    people[i] = len(entry.people & target.people) / union
        own = self.by_pk.get(target.pk)
        if own is not None:  # a photo never suggests to itself
            visual[own] = printed[own] = scan[own] = people[own] = 0
        return {"visual": visual, "print": printed, "scan": scan, "people": people}

    @staticmethod
    def combine(signals, weights):
        """Noisy-OR of the weighted signals, plus the signal that weighs most per reference."""
        stacked = np.vstack([weights[name] * signals[name] for name in SIGNALS])
        score = 1 - np.prod(1 - stacked, axis=0)
        reasons = [SIGNALS[i] for i in stacked.argmax(axis=0)] if stacked.size else []
        return score, reasons

    # --- per field -----------------------------------------------------------------------

    def _best_by_value(self, scores, reasons, values_of):
        best = {}
        for i, entry in enumerate(self.references):
            if scores[i] <= 0:
                continue
            for value in values_of(entry):
                if value not in best or scores[i] > best[value][0]:
                    best[value] = (float(scores[i]), reasons[i], entry.pk)
        return best

    def _event_values(self, entry):
        """A photo brings every one of its events (several per photo)."""
        return [event for event in entry.events if event[0] in self.event_types]

    def _location_values(self, entry):
        location = self.locations.get(entry.location_id)
        return [location.pk] if location else []

    def event_scores(self, target, weights=None):
        scores, reasons = self.combine(self.signals(target), (weights or WEIGHTS)[EVENT])
        return self._best_by_value(scores, reasons, self._event_values)

    def location_scores(self, target, weights=None):
        scores, reasons = self.combine(self.signals(target), (weights or WEIGHTS)[LOCATION])
        return self._best_by_value(scores, reasons, self._location_values)

    def date_neighbours(self, target, weights=None):
        """The most similar dated photos: [(score, reason, reference pk, (precision, year))]."""
        scores, reasons = self.combine(self.signals(target), (weights or WEIGHTS)[DATE])
        dated = [
            (float(scores[i]), reasons[i], e.pk, e.date)
            for i, e in enumerate(self.references)
            if e.date and scores[i] >= settings.SCENE_MATCH_THRESHOLD
        ]
        dated.sort(key=lambda item: -item[0])
        return dated[:DATE_NEIGHBOURS]

    # --- same moment ---------------------------------------------------------------------

    def moment_pool(self):
        """(pks, scan ids, fingerprints) of every visible photo with one, loaded once."""
        if getattr(self, "_moment_pool", None) is None:
            rows = list(
                Photo.objects.visible()
                .exclude(scene_embedding=None)
                .values_list("pk", "scan_id", "scene_embedding")
            )
            dim = self.vectors.shape[1] or (
                len(np.frombuffer(bytes(rows[0][2]), dtype=np.float16)) if rows else 0
            )
            vectors = np.zeros((len(rows), dim), dtype=np.float32)
            for i, (_pk, _scan, blob) in enumerate(rows):
                vector = np.frombuffer(bytes(blob), dtype=np.float16)
                if len(vector) == dim:
                    vectors[i] = vector
            self._moment_pool = (
                np.array([r[0] for r in rows], dtype=np.int64),
                np.array([r[1] for r in rows], dtype=np.int64),
                vectors,
            )
        return self._moment_pool


def _weighted_median(values, weights):
    order = np.argsort(values)
    cumulative = np.cumsum(np.asarray(weights)[order])
    return int(np.asarray(values)[order][np.searchsorted(cumulative, cumulative[-1] / 2)])


def estimate_dates(neighbours):
    """Year (or decade, when the neighbours disagree) suggested by dated neighbours.

    Each neighbour is (score, reason, reference pk, (precision, year)). Returns a list of
    (precision, year, score, reason, reference pk): the best guess first.
    """
    if not neighbours:
        return []
    years, weights = [], []
    for score, _reason, _pk, (precision, year) in neighbours:
        if precision == Photo.DatePrecision.DECADE:
            years.append(year // 10 * 10 + 5)
            weights.append(score * DECADE_ONLY_WEIGHT)
        else:
            years.append(year)
            weights.append(score)
    total = sum(weights)
    median = _weighted_median(years, weights)
    spread = sum(w * abs(y - median) for y, w in zip(years, weights, strict=True)) / total
    decade_share = (
        sum(
            w
            for w, n in zip(weights, neighbours, strict=True)
            if n[3][0] == Photo.DatePrecision.DECADE
        )
        / total
    )
    decade = median // 10 * 10

    def agreeing(test):
        chosen = [
            (n, w) for n, w, y in zip(neighbours, weights, years, strict=True) if test(n[3][0], y)
        ]
        if not chosen:
            return None
        best = max(chosen, key=lambda item: item[0][0])[0]
        share = sum(w for _n, w in chosen) / total
        return best[0] * share, best[1], best[2]

    results = []
    in_decade = agreeing(lambda _precision, y: y // 10 * 10 == decade)
    if spread <= DATE_SPREAD_YEARS and decade_share <= 0.5:
        near = agreeing(
            lambda precision, y: (
                precision != Photo.DatePrecision.DECADE and abs(y - median) <= DATE_AGREE_YEARS
            )
        )
        if near:
            results.append((Photo.DatePrecision.YEAR, median, *near))
    if in_decade:
        results.append((Photo.DatePrecision.DECADE, decade, *in_decade))
    return results


# Same moment (photo-suggestions.md, «Mismo momento»): the same scene, or the same scan and
# quite alike; grown by single link, at most MOMENT_HOPS steps and MOMENT_MAX photos.
MOMENT_SAME_SCAN = 0.7
MOMENT_STRONG = 0.9
MOMENT_HOPS = 2
MOMENT_MAX = 30
# The clothing of the same person this alike (event-matching.md): «misma ropa».
MOMENT_CLOTHING = 0.85
MOMENT_REASON_NAMES = 3
# Lowest cosine to the photo that a photo two steps away can have (each step at least
# MOMENT_SAME_SCAN apart): only those rows are compared again in the second step.
_TWO_HOPS_FLOOR = float(np.cos(2 * np.arccos(MOMENT_SAME_SCAN)))


@dataclass
class Candidate:
    """A photo that looks like it is from the same moment as another one."""

    photo_id: int
    score: float  # cosine of the scene fingerprints with the photo
    strong: bool
    same_scan: bool = False
    hop: int = 1
    # (type, description) of each accepted event, and the accepted date and place.
    events: list = field(default_factory=list)
    date: tuple | None = None
    location: Location | None = None
    photo: Photo | None = None

    @property
    def event_label(self):
        """Its current event, in small text: «Misceláneo», «—»."""
        if not self.events:
            return "—"
        return ", ".join(
            f"{t.localized_name} · {d}" if d else t.localized_name for t, d in self.events
        )


def moment_reason(same_scan, same_scene, people=(), same_clothes=False):
    """Why a photo looks like the same moment, in a short line: «Mismo carrete», «Misma
    escena · Mamá, Sonia», «Mismas personas y misma ropa». `people`: names of the persons
    both photos show; `same_clothes`: one of them wears alike clothes in both."""
    people = list(people)
    if people and same_clothes:
        return _("Mismas personas y misma ropa")
    if same_scan and same_scene:
        text = _("Mismo carrete y misma escena")
    elif same_scan:
        text = _("Mismo carrete")
    else:
        text = _("Misma escena")
    if people:
        names = people[:MOMENT_REASON_NAMES]
        text = f"{text} · {', '.join(names)}{'…' if len(people) > len(names) else ''}"
    return text


def _linked(scores, scans, scan_id):
    """Rows of the pool linked to one photo: the same scene, or the same scan and alike."""
    return (scores >= VISUAL_FULL) | ((scans == scan_id) & (scores >= MOMENT_SAME_SCAN))


def _moment_events(pks):
    """{photo pk: [(event type, description)]} of the accepted events."""
    found = defaultdict(list)
    rows = PhotoEvent.objects.filter(photo_id__in=list(pks)).select_related("event_type")
    for event in rows:
        found[event.photo_id].append((event.event_type, event.description))
    return found


def same_moment(photo, index, user=None, other_events=False):
    """Other photos that look like they are from the same moment as `photo`.

    A candidate has the same scene (cosine >= VISUAL_FULL) or comes from the same scan with
    cosine >= MOMENT_SAME_SCAN; their candidates join too (single link, MOMENT_HOPS steps),
    up to MOMENT_MAX photos with `photo`. Only visible photos (not discarded, reviewed scan),
    and never one with a specific event `photo` does not have (unless `other_events`, to know
    which events its moment already has). The pool is compared with the
    photo once; the second step only compares the rows that can still be two steps away.
    """
    pks, scans, vectors = index.moment_pool()
    own = np.flatnonzero(pks == photo.pk)
    if not len(pks) or not len(own) or not vectors.shape[1]:
        return []
    seed = own[0]
    seed_scores = vectors @ vectors[seed]
    own_events = _moment_events([photo.pk])[photo.pk]
    own_keys = {(t.pk, event_key(d)) for t, d in own_events}
    seen = {int(seed)}
    allowed_events = {}

    def admit(rows):
        """The rows that may join: not seen yet, and without another specific event."""
        rows = [int(r) for r in rows if int(r) not in seen]
        events = _moment_events(int(pks[r]) for r in rows)
        kept = []
        for r in rows:
            seen.add(r)
            found = events.get(int(pks[r]), [])
            if not other_events and any(
                photo_events.is_specific(t, d) and (t.pk, event_key(d)) not in own_keys
                for t, d in found
            ):
                continue
            allowed_events[r] = found
            kept.append(r)
        return kept

    room = MOMENT_MAX - 1
    first = np.flatnonzero(_linked(seed_scores, scans, scans[seed]))
    first = sorted(admit(first), key=lambda r: -seed_scores[r])[:room]
    group = [(r, 1) for r in first]
    if MOMENT_HOPS > 1 and first and len(group) < room:
        near = np.flatnonzero(seed_scores >= _TWO_HOPS_FLOOR)
        near = np.union1d(near, np.flatnonzero(np.isin(scans, scans[first])))
        near = np.array([r for r in near if int(r) not in seen], dtype=np.int64)
        if len(near):
            scores = vectors[first] @ vectors[near].T  # frontier x shortlist, one product
            same_scan = scans[first][:, None] == scans[near][None, :]
            linked = (scores >= VISUAL_FULL) | (same_scan & (scores >= MOMENT_SAME_SCAN))
            reached = near[linked.any(axis=0)]
            second = sorted(admit(reached), key=lambda r: -seed_scores[r])
            group += [(r, 2) for r in second[: room - len(group)]]

    photos = Photo.objects.select_related("location").in_bulk([int(pks[r]) for r, _h in group])
    candidates = []
    for r, hop in group:
        found = photos.get(int(pks[r]))
        if found is None:
            continue
        score = float(seed_scores[r])
        same_scan = bool(scans[r] == scans[seed])
        candidates.append(
            Candidate(
                photo_id=found.pk,
                score=round(score, 3),
                strong=score >= MOMENT_STRONG or (same_scan and score >= MOMENT_SAME_SCAN),
                same_scan=same_scan,
                hop=hop,
                events=allowed_events[r],
                date=(found.date_precision, found.date_value.year) if found.date_value else None,
                location=found.location,
                photo=found,
            )
        )
    candidates.sort(key=lambda c: (not c.strong, -c.score))
    return candidates


def _open_values(photo):
    """Values already proposed (and open) for this photo, per field."""
    taken = {EVENT: set(), DATE: set(), LOCATION: set()}
    open_proposals = Proposal.objects.filter(
        photo=photo,
        status=Proposal.Status.OPEN,
        kind__in=[Proposal.Kind.EVENT, Proposal.Kind.DATE, Proposal.Kind.LOCATION],
    )
    for proposal in open_proposals:
        if proposal.kind == Proposal.Kind.EVENT:
            taken[EVENT].add((proposal.event_type_id, proposal.value.get("description", "")))
        elif proposal.kind == Proposal.Kind.LOCATION:
            taken[LOCATION].add(proposal.location_id)
        elif proposal.value.get("precision") in (
            Photo.DatePrecision.YEAR,
            Photo.DatePrecision.DECADE,
        ):
            taken[DATE].add((proposal.value["precision"], proposal.value["year"]))
    return taken


def _to_suggestions(index, field_name, best, limit):
    threshold = settings.SCENE_MATCH_THRESHOLD
    ranked = sorted(best.items(), key=lambda item: -item[1][0])
    suggestions = []
    for value, (score, reason, reference_id, *rest) in ranked:
        if score < threshold or len(suggestions) >= limit:
            continue
        have = rest[0] if rest else 0
        suggestion = Suggestion(
            field=field_name,
            score=round(score, 3),
            reason="selected" if have else reason,
            reference_id=reference_id,
            have=have,
        )
        if field_name == EVENT:
            suggestion.event_type, suggestion.description = index.event_types[value[0]], value[1]
        elif field_name == LOCATION:
            suggestion.location = index.locations[value]
        else:
            suggestion.precision, suggestion.year = value
        suggestions.append(suggestion)
    return suggestions


def _date_best(estimates):
    return {
        (precision, year): (score, reason, pk) for precision, year, score, reason, pk in estimates
    }


def suggestions_for_photo(photo, index, limit=3, hide_accepted=False, weights=None):
    """Up to `limit` suggestions per field still without an accepted value.

    `hide_accepted` pretends the photo had nothing accepted (evaluation, leave-one-out).
    """
    result = {EVENT: [], DATE: [], LOCATION: []}
    target = index.entry_for(photo)
    if target is None or not index.references:
        return result
    taken = _open_values(photo) if not hide_accepted else {f: set() for f in FIELDS}

    if hide_accepted or len(target.events) < settings.PHOTO_MAX_EVENTS:
        # While the photo has room: never an event it has, nor a type without protagonists
        # it has (that would change its event, not add one).
        own = set() if hide_accepted else target.events
        own_keys = {(type_id, event_key(description)) for type_id, description in own}
        own_types = {type_id for type_id, _d in own}
        best = {
            k: v
            for k, v in index.event_scores(target, weights).items()
            if k not in taken[EVENT]
            and (k[0], event_key(k[1])) not in own_keys
            and (k[0] not in own_types or index.event_types[k[0]].subjects)
        }
        result[EVENT] = _to_suggestions(index, EVENT, best, limit)
    if hide_accepted or not photo.location_id:
        best = {
            k: v
            for k, v in index.location_scores(target, weights).items()
            if k not in taken[LOCATION]
        }
        result[LOCATION] = _to_suggestions(index, LOCATION, best, limit)
    if hide_accepted or not photo.date_value:
        estimates = estimate_dates(index.date_neighbours(target, weights))
        best = {k: v for k, v in _date_best(estimates).items() if k not in taken[DATE]}
        result[DATE] = _to_suggestions(index, DATE, best, limit)
    return result


def suggestions_for_selection(photos, index, limit=3):
    """Values that fit a whole selection (batch tagging): the mean over the photos of how well
    each value fits each one. A photo that already has a value fits it fully."""
    photos = list(photos)
    result = {EVENT: [], DATE: [], LOCATION: []}
    if not photos or not index.references:
        return result
    per_field = {EVENT: defaultdict(list), LOCATION: defaultdict(list)}
    have = {EVENT: defaultdict(int), LOCATION: defaultdict(int)}
    neighbours = []
    for photo in photos:
        target = index.entry_for(photo)
        if target is None:
            continue
        own = {
            EVENT: index._event_values(target),
            LOCATION: index._location_values(target),
        }
        for field_name, scores in (
            (EVENT, index.event_scores(target)),
            (LOCATION, index.location_scores(target)),
        ):
            for value in own[field_name]:
                scores = {**scores, value: (1.0, "selected", photo.pk)}
                have[field_name][value] += 1
            for value, entry in scores.items():
                per_field[field_name][value].append(entry)
        if target.date:
            neighbours.append((1.0, "selected", photo.pk, target.date))
        else:
            neighbours.extend(index.date_neighbours(target))

    for field_name, values in per_field.items():
        best = {}
        for value, entries in values.items():
            top = max(entries, key=lambda item: item[0])
            mean = sum(item[0] for item in entries) / len(photos)
            best[value] = (mean, top[1], top[2], have[field_name][value])
        result[field_name] = _to_suggestions(index, field_name, best, limit)

    own_dates = [n[3] for n in neighbours if n[1] == "selected"]
    estimates = estimate_dates(neighbours)
    result[DATE] = _to_suggestions(index, DATE, _date_best(estimates), limit)
    for suggestion in result[DATE]:
        suggestion.have = sum(1 for date in own_dates if _date_matches(date, suggestion))
        if suggestion.reason == "selected" and not suggestion.have:
            suggestion.reason = ""
        elif suggestion.have:
            suggestion.reason = "selected"
    return result


def _date_matches(date, suggestion):
    precision, year = date
    if suggestion.precision == Photo.DatePrecision.DECADE:
        return year // 10 * 10 == suggestion.year
    return precision != Photo.DatePrecision.DECADE and year == suggestion.year


def attach_references(*groups):
    """Load the reference photo of every suggestion (for its thumbnail) in one query."""
    suggestions = [s for group in groups for items in group.values() for s in items]
    photos = Photo.objects.in_bulk({s.reference_id for s in suggestions if s.reference_id})
    for suggestion in suggestions:
        suggestion.reference = photos.get(suggestion.reference_id)
    return groups
