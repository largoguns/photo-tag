"""«Puede que también sean de este evento» (docs/spec/event-matching.md, 3.2): photos
without this event that look like the whole event, on its page.

Each candidate is scored against every photo of the event with today's combination of
signals (the phase 2 one when there is one): the mean of its 3 best scores. It needs the
threshold, at least 2 photos of the event above «posible» (or 1 in «mismo sitio») and no
other specific event already accepted. A specific event only takes photos of its own years
(`EVENT_CANDIDATE_YEAR_MARGIN` more on each side) or without a date. At most 12, best first.
Computed from the loaded fingerprints and cached for 10 minutes per event (the key changes
with the event's photos, its years and its skips).
"""

import hashlib
from dataclasses import dataclass, field

import numpy as np
from django.conf import settings
from django.core.cache import cache
from django.utils.translation import gettext as _

from catalog.models import EventCandidateSkip, Face, Photo, event_key, short_decade
from catalog.services import event_match_eval as signals_source
from catalog.services import photo_events

MAX_CANDIDATES = 12
BEST_OF = 3
MIN_SUPPORT = 2
GEO_SAME_PLACE = 0.5
GEO_CHECKS = 20  # candidates with a single supporting photo checked for «mismo sitio»
CACHE_SECONDS = 600
REASON_FLOOR = 0.15  # a signal weighing less than this is no reason


@dataclass
class Candidate:
    photo_id: int
    score: float
    reference_id: int  # the event's most similar photo, for the comparison
    reasons: list = field(default_factory=list)
    year: int | None = None
    decade_only: bool = False
    undated: bool = False  # without a date, for an event with years: «sin fecha»


def _reason_labels():
    return {
        "geo": _("mismo sitio"),
        "visual": _("mismo fondo"),
        "print": _("mismo revelado"),
        "scan": _("mismo escaneo"),
        "people": _("mismas personas"),
    }


def year_window(event_type, description, event_photo_ids):
    """(first, last) year a candidate may have, or None when any will do: the event is not
    specific or none of its photos has a date."""
    if not photo_events.is_specific(event_type, description):
        return None
    span = photo_events.year_span(
        Photo.objects.filter(pk__in=event_photo_ids, date_value__isnull=False).values_list(
            "date_precision", "date_value"
        )
    )
    if span is None:
        return None
    margin = settings.EVENT_CANDIDATE_YEAR_MARGIN
    return span[0] - margin, span[1] + margin


def _in_window(window, year, decade_only):
    if window is None or year is None:
        return True
    first, last = window
    if decade_only:
        decade = year // 10 * 10
        return decade <= last and decade + 9 >= first
    return first <= year <= last


def _cache_key(event_type, description, photo_ids, skipped, window):
    """Changes with the event's photos, years and skips; only safe characters (any cache)."""
    digest = hashlib.sha1(
        f"{event_key(description)}|{sorted(photo_ids)}|{sorted(skipped)}|{window}".encode(),
        usedforsecurity=False,
    ).hexdigest()[:20]
    return f"event_candidates:{event_type.pk}:{digest}"


def skipped_ids(event_type, description):
    return set(
        EventCandidateSkip.objects.filter(
            event_type=event_type, description_key=event_key(description)
        ).values_list("photo_id", flat=True)
    )


def find(event_type, description, event_photo_ids, user):
    """The candidates of the event `event_type` + `description`, whose photos are
    `event_photo_ids`, for `user` (without photos where someone they vetoed appears)."""
    from catalog.services import vetoes

    skipped = skipped_ids(event_type, description)
    window = year_window(event_type, description, event_photo_ids)
    key = _cache_key(event_type, description, event_photo_ids, skipped, window)
    found = cache.get(key)
    if found is None:
        found = compute(event_type, description, event_photo_ids, skipped, window)
        cache.set(key, found, CACHE_SECONDS)
    hidden = set()
    vetoed = vetoes.vetoed_ids(user)
    if vetoed:
        hidden = set(
            Face.objects.filter(
                photo_id__in=[c.photo_id for c in found],
                person_id__in=vetoed,
                status=Face.Status.ACTIVE,
            ).values_list("photo_id", flat=True)
        )
    return [c for c in found if c.photo_id not in hidden][:MAX_CANDIDATES]


_LOADED = {"at": 0.0, "data": None}


def _data():
    """Every photo's fingerprints, loaded once per process every CACHE_SECONDS: one load
    serves every event page meanwhile."""
    import time

    now = time.monotonic()
    if _LOADED["data"] is None or now - _LOADED["at"] > CACHE_SECONDS:
        _LOADED["data"], _LOADED["at"] = signals_source.load(), now
    return _LOADED["data"]


def forget():
    """Drop the loaded fingerprints (tests, or after a big change)."""
    _LOADED["data"] = None


def compute(event_type, description, event_photo_ids, skipped, window=None):
    data = _data()
    own = (event_type.pk, event_key(description))
    members = [data.index[pk] for pk in event_photo_ids if pk in data.index]
    if not members:
        return []
    member_set = set(members)
    pool = np.array(
        [
            i
            for i, events in enumerate(data.events)
            if i not in member_set
            and int(data.pks[i]) not in skipped
            and not (events - {own})  # no other specific event accepted
            and own not in events
            and _in_window(window, data.years[i], data.decade_only[i])
        ],
        dtype=np.int64,
    )
    if not len(pool):
        return []
    threshold = settings.SCENE_MATCH_THRESHOLD
    scores = np.zeros((len(members), len(pool)), dtype=np.float32)
    contributions = {}
    weights = signals_source.ps.WEIGHTS[signals_source.ps.EVENT]
    for row, i in enumerate(members):
        sig = signals_source.signals(data, i, pool)
        scores[row] = signals_source.today(sig)
        visual = np.clip(
            (sig["visual"] - signals_source.ps.VISUAL_FLOOR)
            / (signals_source.ps.VISUAL_FULL - signals_source.ps.VISUAL_FLOOR),
            0,
            1,
        )
        contributions[row] = {
            "visual": weights["visual"] * visual,
            "print": weights["print"] * sig["print"],
            "scan": weights["scan"] * sig["scan"],
            "people": weights["people"] * sig["people"],
        }
    best = np.sort(scores, axis=0)[::-1][: min(BEST_OF, len(members))]
    mean = best.mean(axis=0)
    support = (scores >= threshold).sum(axis=0)
    reference_rows = scores.argmax(axis=0)
    order = [k for k in np.argsort(-mean) if mean[k] >= threshold]
    # A single supporting photo is enough in «mismo sitio» (ORB + RANSAC), checked only
    # for the best few.
    geo = {}
    singles = [k for k in order if support[k] < MIN_SUPPORT and support[k] >= 1][:GEO_CHECKS]
    if singles:
        geo = _geo(data, members, pool, reference_rows, singles)
    result = []
    for k in order:
        if support[k] < MIN_SUPPORT and geo.get(k, 0.0) < GEO_SAME_PLACE:
            continue
        row = int(reference_rows[k])
        parts = {name: float(values[k]) for name, values in contributions[row].items()}
        if k in geo:
            parts["geo"] = geo[k]
        reasons = [
            name
            for name, value in sorted(parts.items(), key=lambda item: -item[1])
            if value >= REASON_FLOOR
        ][:2]
        result.append(
            Candidate(
                photo_id=int(data.pks[pool[k]]),
                score=round(float(mean[k]), 3),
                reference_id=int(data.pks[members[row]]),
                reasons=reasons,
                year=data.years[pool[k]],
                decade_only=data.decade_only[pool[k]],
                undated=window is not None and data.years[pool[k]] is None,
            )
        )
        if len(result) >= MAX_CANDIDATES * 2:  # room for the vetoes of each viewer
            break
    return result


def _geo(data, members, pool, reference_rows, ks):
    from scanner.services import geo_match

    out = {}
    for k in ks:
        reference = members[int(reference_rows[k])]
        candidate = int(pool[k])
        out[k] = geo_match.match(
            signals_source._features(data, reference), signals_source._features(data, candidate)
        ).score
    signals_source._FEATURES.clear()  # not kept in the web process
    return out


def decorate(candidates):
    """The candidates with their photo and the labels of their reasons, for the page."""
    labels = _reason_labels()
    photos = Photo.objects.in_bulk([c.photo_id for c in candidates])
    shown = []
    for candidate in candidates:
        photo = photos.get(candidate.photo_id)
        if photo is None:
            continue
        chips = [labels[name] for name in candidate.reasons if name in labels]
        if candidate.year and candidate.decade_only:
            chips.append(short_decade(candidate.year // 10 * 10))
        elif candidate.year:
            chips.append(str(candidate.year))
        elif candidate.undated:
            chips.append(_("sin fecha"))
        shown.append({"candidate": candidate, "photo": photo, "chips": chips})
    return shown


def skip(user, event_type, description, photo_ids):
    """«No son de este evento»: never suggested to this event again."""
    key = event_key(description)
    for pk in Photo.objects.filter(pk__in=photo_ids).values_list("pk", flat=True):
        EventCandidateSkip.objects.get_or_create(
            event_type=event_type, description_key=key, photo_id=pk, defaults={"skipped_by": user}
        )
