"""Faces of one person over the years (docs/spec/videos.md, 4.1).

Uses only accepted data: faces whose accepted person is this one, in photos with an
accepted date. Landmarks and sharpness come from Face (computed by the worker).
"""

from collections import Counter
from dataclasses import dataclass, field

import numpy as np
from django.conf import settings
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from catalog.models import Face, Photo
from videos.services import canvas as canvases
from videos.services import engine, faces

MIN_YEARS = 3  # automatic videos; by hand, VIDEO_MANUAL_MIN_YEARS
SIZE_WEIGHT, FRONTALITY_WEIGHT, SHARPNESS_WEIGHT = 0.5, 0.3, 0.2

# Why a face of the person is not used, with the text shown in the form.
NO_DATE = "no_date"
DECADE = "decade"
OUT_OF_RANGE = "out_of_range"
SMALL = "small"
PENDING = "pending"
NO_LANDMARKS = "no_landmarks"
PROFILE = "profile"
REASONS = {
    NO_DATE: gettext_lazy("sin fecha aceptada"),
    DECADE: gettext_lazy("con fecha de década (puedes incluirlas)"),
    OUT_OF_RANGE: gettext_lazy("fuera del rango de años"),
    SMALL: gettext_lazy("demasiado pequeñas"),
    PENDING: gettext_lazy("aún en análisis"),
    NO_LANDMARKS: gettext_lazy("sin rasgos reconocibles"),
    PROFILE: gettext_lazy("de perfil o giradas"),
}


def decade_label(decade):
    """«años 80» (or «años 2000» from 2000 on)."""
    short = decade if decade >= 2000 else decade % 100
    return _("años %(decade)02d") % {"decade": short}


@dataclass
class Candidate:
    face: Face
    year: int
    label: str
    is_decade: bool
    asymmetry: float
    score: float = 0.0


@dataclass
class YearChoice:
    """The best face of a year, and every valid face of that year (best first)."""

    year: int
    candidates: list[Candidate]

    @property
    def best(self):
        return self.candidates[0]


@dataclass
class PersonSelection:
    person: object
    years: list[YearChoice]
    discarded: Counter = field(default_factory=Counter)
    total_years: int = 0  # years with valid faces before the VIDEO_MAX_FRAMES limit
    first_year: int | None = None  # bounds of every dated face, for the range inputs
    last_year: int | None = None
    manual: bool = False

    @property
    def min_years(self):
        return settings.VIDEO_MANUAL_MIN_YEARS if self.manual else MIN_YEARS

    @property
    def enough(self):
        return len(self.years) >= self.min_years

    @property
    def valid_faces(self):
        return sum(len(choice.candidates) for choice in self.years)

    @property
    def discarded_count(self):
        return sum(self.discarded.values())

    def discarded_reasons(self):
        """[(count, text)] for the form, most frequent first."""
        return [(count, REASONS[reason]) for reason, count in self.discarded.most_common()]

    def items(self, picks=None):
        """Items for the video. picks: {year: face pk or None (skip the year)}."""
        picks = picks or {}
        items = []
        for choice in self.years:
            chosen = choice.best
            if choice.year in picks:
                pick = picks[choice.year]
                if pick is None:
                    continue
                chosen = next((c for c in choice.candidates if c.face.pk == pick), chosen)
            # No translated text in the job: captions are made in the site language when
            # the video is rendered.
            decade = chosen.face.photo.decade if chosen.is_decade else None
            items.append(engine.Item(engine.FACE, chosen.face.pk, chosen.year, decade=decade))
        return items

    def selection(self, picks=None):
        items = self.items(picks)
        years = [item.year for item in items]
        return engine.Selection(
            title=self.person.shown_name,
            items=items,
            year_from=min(years, default=None),
            year_to=max(years, default=None),
        )

    def fingerprint(self, versions=True):
        """Every valid face with its year and the version of its photo: changes when the
        collection changes (9.3)."""
        return engine.fingerprint(
            [
                engine.with_stamp(
                    {"face": candidate.face.pk, "year": candidate.year},
                    candidate.face.photo,
                    versions,
                )
                for choice in self.years
                for candidate in choice.candidates
            ]
        )


def _dated(face, include_decades):
    """(year, label, is_decade) of the face's photo, or a discard reason."""
    photo = face.photo
    if not photo.date_value or not photo.date_precision:
        return NO_DATE
    if photo.date_precision == Photo.DatePrecision.DECADE:
        if not include_decades:
            return DECADE
        decade = photo.decade
        return decade + 5, decade_label(decade), True
    year = photo.date_value.year
    return year, str(year), False


def _check_pose(face, canvas):
    if face.landmarks is None:
        return PENDING
    if not face.landmarks:
        return NO_LANDMARKS
    try:
        asym = faces.asymmetry(face.landmarks)
        roll = faces.eye_roll(face.landmarks, canvas)
    except ValueError:
        return NO_LANDMARKS
    if asym > settings.VIDEO_MAX_YAW_RATIO or roll > faces.MAX_EYE_ROLL_DEGREES:
        return PROFILE
    return asym


def _score(candidates):
    max_height = max(c.face.h for c in candidates)
    max_sharpness = max((c.face.sharpness or 0.0) for c in candidates) or 1.0
    limit = settings.VIDEO_MAX_YAW_RATIO or 1.0
    for c in candidates:
        size = c.face.h / max_height
        frontality = max(0.0, 1.0 - c.asymmetry / limit)
        sharpness = (c.face.sharpness or 0.0) / max_sharpness
        c.score = SIZE_WEIGHT * size + FRONTALITY_WEIGHT * frontality + SHARPNESS_WEIGHT * sharpness


def spread(years, limit):
    """At most `limit` of the sorted `years`, evenly spread over the whole range."""
    if len(years) <= limit:
        return years
    available, chosen = list(years), []
    for target in np.linspace(years[0], years[-1], limit):
        nearest = min(available, key=lambda year: (abs(year - target), year))
        available.remove(nearest)
        chosen.append(nearest)
    return sorted(chosen)


def select(person, options=None, manual=False):
    """Valid faces of `person` grouped by year (best first), with discard reasons.

    options: year_from, year_to (ints, optional) and include_decade_dates (bool).
    manual: a video made by hand, which needs fewer years (VIDEO_MANUAL_MIN_YEARS).
    """
    options = options or {}
    include_decades = bool(options.get("include_decade_dates"))
    year_from, year_to = options.get("year_from"), options.get("year_to")
    canvas = canvases.for_format(options.get("format", canvases.SQUARE))

    rows = (
        Face.objects.filter(
            person=person,
            status=Face.Status.ACTIVE,
            photo__discarded=False,
            photo__scan__reviewed=True,
        )
        .select_related("photo")
        .order_by("photo__date_value", "photo_id", "id")
    )
    discarded = Counter()
    candidates, all_years = [], []
    for face in rows:
        dated = _dated(face, include_decades)
        if isinstance(dated, str):
            discarded[dated] += 1
            continue
        year, label, is_decade = dated
        all_years.append(year)
        if (year_from and year < year_from) or (year_to and year > year_to):
            discarded[OUT_OF_RANGE] += 1
            continue
        if face.h < settings.VIDEO_MIN_FACE_PX:
            discarded[SMALL] += 1
            continue
        pose = _check_pose(face, canvas)
        if isinstance(pose, str):
            discarded[pose] += 1
            continue
        candidates.append(Candidate(face, year, label, is_decade, pose))

    by_year = {}
    if candidates:
        _score(candidates)
        for candidate in candidates:
            by_year.setdefault(candidate.year, []).append(candidate)
    years = sorted(by_year)
    kept = spread(years, settings.VIDEO_MAX_FRAMES)
    choices = [
        YearChoice(year, sorted(by_year[year], key=lambda c: (-c.score, c.face.pk)))
        for year in kept
    ]
    return PersonSelection(
        person=person,
        years=choices,
        discarded=discarded,
        total_years=len(years),
        first_year=min(all_years, default=None),
        last_year=max(all_years, default=None),
        manual=manual,
    )


class PersonSource:
    def select(self, person, options=None, manual=False):
        return select(person, options, manual).selection()


engine.register_source("person", PersonSource())
