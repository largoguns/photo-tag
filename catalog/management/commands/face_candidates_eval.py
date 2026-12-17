"""How good «Puede que aparezca en» is with the data already in the database, to choose
its settings and keep them honest (fix-face-candidates-quality.md, 7).

Ground truth:
- positives: every accepted face, left out of its own person's references (leave-one-out),
  should be offered to that person;
- negatives: faces marked «No es una cara» (rejected) or «Sin identificar» (ignored),
  offered to anyone, and faces dismissed with «No es <persona>», offered to that person.

It prints:
- where the known faces are lost with the current settings (the quality gate, the junk
  rule, another person scoring higher, the threshold, the margin, too few references);
- for a grid of settings (sharpness limit, junk rule, top-k, threshold, margin) and for the
  algorithm before the fix (baseline): the precision of the first 12 candidates per person
  (people with at least 5 faces), the recall and the share of junk among the offers;
- the settings with the best recall among those at least 95 % precise.
"""

from collections import Counter
from itertools import product

import numpy as np
from django.conf import settings
from django.core.management.base import BaseCommand
from django.db.models import Q

from catalog.models import CatalogSettings, Face, FaceCandidateSkip
from catalog.services import face_quality, similarity
from catalog.services.similarity import CHUNK, Params, _identified_faces, _matrix

THRESHOLDS = (0.35, 0.40, 0.45)
MARGINS = (0.0, 0.05)
TOP_KS = (3, 5)
# (junk threshold, people): None is the match threshold; 0 people is no junk rule.
JUNK_RULES = ((None, 0), (None, 3), (0.45, 3), (0.50, 3), (0.45, 5))
SHARPNESS_PERCENTILES = (None, 10, 20)  # None: no sharpness limit
PER_PERSON = 12
MIN_FACES = 5
PRECISE = 0.95  # the suggestions: the best recall among settings at least this precise
FIELDS = ("pk", "person_id", "embedding", "score", "x", "y", "w", "h", "sharpness", "landmarks")
GATE = "quality_gate"
REASONS = (
    similarity.OFFERED,
    GATE,
    similarity.JUNK,
    similarity.OTHER_PERSON,
    similarity.FEW_REFERENCES,
    similarity.THRESHOLD,
    similarity.MARGIN,
)
EXPLAIN = {
    similarity.OFFERED: "offered to its person",
    GATE: "failed the quality gate (score, size, sharpness, eyes)",
    similarity.JUNK: "dropped by the junk rule (like several people)",
    similarity.OTHER_PERSON: "another person scored higher",
    similarity.FEW_REFERENCES: "its person has fewer than 2 other usable faces",
    similarity.THRESHOLD: "below the threshold",
    similarity.MARGIN: "not enough margin over the second person",
}


class Command(BaseCommand):
    help = "Evaluate «Puede que aparezca en» on the database and suggest its settings."

    def add_arguments(self, parser):
        parser.add_argument(
            "--write-sharpness",
            action="store_true",
            help="Store the 20th percentile of accepted faces' sharpness as the minimum.",
        )

    def handle(self, *args, **options):
        if options["write_sharpness"]:
            self.write_sharpness()
        accepted = list(_identified_faces().values_list(*FIELDS))
        if not accepted:
            self.stdout.write("No accepted faces with an embedding: nothing to evaluate.")
            return
        negatives = self.negative_rows()
        skips = set(FaceCandidateSkip.objects.values_list("face_id", "person_id"))
        skip_faces = list(
            Face.objects.filter(pk__in={face for face, _person in skips}, embedding__isnull=False)
            .exclude(pk__in={row[0] for row in negatives})
            .values_list(*FIELDS)
        )
        evaluation = Evaluation(accepted, negatives, skip_faces, skips)
        current = face_quality.min_sharpness()
        self.stdout.write(
            f"{len(accepted)} accepted faces, {len(negatives)} rejected or ignored, "
            f"{len(skips)} dismissed pairs; sharpness limit now: {current}"
        )

        # Where the known faces are lost with the current settings.
        params = Params()
        decisions = evaluation.decide(params, settings.FACE_CANDIDATE_MIN_SCORE, current)
        lost = evaluation.breakdown(decisions)
        self.stdout.write(
            f"\nKnown faces, current settings (threshold {params.threshold}, margin "
            f"{params.margin}, top-k {params.top_k}, junk ≥{params.junk_threshold} for "
            f"{params.junk_people} people, min score {settings.FACE_CANDIDATE_MIN_SCORE}):"
        )
        for reason in REASONS:
            count = lost.get(reason, 0)
            self.stdout.write(f"  {count:>6} {count / len(accepted):>6.1%}  {EXPLAIN[reason]}")

        # The grid.
        limits = evaluation.sharpness_limits()
        self.stdout.write(
            "\nsharpness: " + ", ".join(f"{label}={value}" for label, value in limits.items())
        )
        header = f"{'sharp':>5} {'junk':>9} {'top-k':>5} {'threshold':>9} {'margin':>6} "
        header += f"{'prec@12':>8} {'recall':>7} {'junk%':>6}"
        self.stdout.write(header)
        self.stdout.write(self.row("baseline", evaluation.baseline()))
        rows = []
        for (label, limit), (junk_at, junk_people), top_k in product(
            limits.items(), JUNK_RULES, TOP_KS
        ):
            for threshold, margin in product(THRESHOLDS, MARGINS):
                params = Params(
                    threshold=threshold,
                    margin=margin,
                    top_k=top_k,
                    junk_threshold=junk_at,
                    junk_people=junk_people,
                )
                result = evaluation.metrics(
                    evaluation.decide(params, settings.FACE_CANDIDATE_MIN_SCORE, limit)
                )
                key = (label, self.junk_label(params), top_k, threshold, margin)
                rows.append((key, result))
                self.stdout.write(self.row(key, result))
        precise = [row for row in rows if row[1]["precision"] >= PRECISE]
        self.stdout.write(f"\nBest recall at ≥{PRECISE:.0%} precision:")
        for key, result in sorted(precise, key=lambda row: -row[1]["recall"])[:10]:
            self.stdout.write(self.row(key, result))
        if not precise:
            self.stdout.write("  none")

    def negative_rows(self):
        """Faces marked «No es una cara» or «Sin identificar»: never a right candidate."""
        rows = Face.objects.filter(embedding__isnull=False, person__isnull=True).filter(
            Q(status=Face.Status.REJECTED) | Q(ignored=True)
        )
        return list(rows.values_list(*FIELDS))

    def write_sharpness(self):
        values = [
            value
            for value in _identified_faces().values_list("sharpness", flat=True)
            if value is not None
        ]
        if not values:
            self.stdout.write("No accepted face has a sharpness yet: nothing written.")
            return
        limit = round(float(np.percentile(values, 20)), 2)
        current = CatalogSettings.load()
        current.face_candidate_min_sharpness = limit
        current.save(update_fields=["face_candidate_min_sharpness"])
        self.stdout.write(f"FACE_CANDIDATE_MIN_SHARPNESS (measured): {limit}")

    @staticmethod
    def junk_label(params):
        if not params.junk_people:
            return "off"
        return f"{params.junk_threshold:.2f}×{params.junk_people}"

    @staticmethod
    def row(key, result):
        if isinstance(key, tuple):
            label, junk, top_k, threshold, margin = key
            text = f"{label:>5} {junk:>9} {top_k:>5} {threshold:>9.2f} {margin:>6.2f}"
        else:
            text = f"{key:>38}"
        return f"{text} {result['precision']:>8.1%} {result['recall']:>7.1%} {result['junk']:>6.1%}"


class Evaluation:
    """The faces of the evaluation and their similarities, scored with the same functions
    as the page (similarity.person_scores and similarity.verdict)."""

    def __init__(self, accepted, negatives, skip_faces, skips):
        self.accepted = accepted
        self.rows = accepted + negatives + skip_faces  # the faces that may be offered
        self.kind = ["accepted"] * len(accepted) + ["junk"] * len(negatives)
        self.kind += ["skip"] * len(skip_faces)
        self.skips = skips
        self.own = [row[1] for row in self.rows]  # person of an accepted face, else None
        self.matrix = _matrix([row[2] for row in self.rows])
        self.ref_pids = np.array([row[1] for row in accepted])
        self.ref_matrix = self.matrix[: len(accepted)]
        counts = Counter(self.ref_pids.tolist())
        self.people = {pid for pid, count in counts.items() if count >= MIN_FACES}
        self._scores = {}

    def sharpness_limits(self):
        """{label: limit} of the grid: none and percentiles of accepted faces."""
        values = [row[8] for row in self.accepted if row[8] is not None]
        limits = {}
        for percentile in SHARPNESS_PERCENTILES:
            if percentile is None:
                limits["none"] = None
            elif values:
                limits[f"p{percentile}"] = round(float(np.percentile(values, percentile)), 2)
        return limits

    def usable(self, min_score, sharpness):
        usable = []
        for _pk, _person, _embedding, score, x, y, w, h, sharp, landmarks in self.rows:
            usable.append(
                (score is None or score >= min_score)
                and min(w, h) >= settings.FACE_CANDIDATE_MIN_PX
                and not (sharpness and sharp is not None and sharp < sharpness)
                and face_quality.frontal(x, y, w, h, landmarks)
            )
        return np.array(usable)

    def scores(self, usable, top_k, key):
        """(people, scores of every row × person, usable reference counts), computed once
        per gate and top-k. A face is never its own reference."""
        if key in self._scores:
            return self._scores[key]
        refs = np.flatnonzero(usable[: len(self.accepted)])
        people = sorted(set(self.ref_pids[refs].tolist()))
        scores = np.full((len(self.rows), len(people)), -np.inf, dtype=np.float32)
        for start in range(0, len(self.rows), CHUNK):
            stop = min(start + CHUNK, len(self.rows))
            sims = self.matrix[start:stop] @ self.ref_matrix[refs].T
            for row in range(start, min(stop, len(self.accepted))):
                hit = np.flatnonzero(refs == row)
                if len(hit):
                    sims[row - start, hit] = -np.inf
            if len(refs):
                chunk_people, chunk, _best = similarity.person_scores(
                    sims, self.ref_pids[refs], top_k
                )
                scores[start:stop] = chunk
                people = chunk_people
        counts = Counter(self.ref_pids[refs].tolist())
        self._scores[key] = (people, scores, counts)
        return self._scores[key]

    def decide(self, params, min_score, sharpness):
        """[(row, offered to, score, why)] for every face: whom the page would offer it to
        (None: nobody) and, for a known face, why it is or is not offered to its own person."""
        usable = self.usable(min_score, sharpness)
        key = (min_score, sharpness, params.top_k)
        people, scores, counts = self.scores(usable, params.top_k, key)
        eligible = {pid for pid, count in counts.items() if count >= 2}
        order = np.argsort(-scores, axis=1) if people else None
        decisions = []
        for index in range(len(self.rows)):
            if not usable[index] or not people:
                decisions.append((index, None, None, GATE))
                continue
            own = self.own[index] if index < len(self.accepted) else None
            allowed = eligible
            if own is not None and counts.get(own, 0) - 1 < 2:
                allowed = eligible - {own}  # left out of its own references
            reason, person, score = similarity.verdict(
                scores[index], people, order[index], params, allowed
            )
            offered = person if reason == similarity.OFFERED else None
            why = None
            if own is not None:
                why = similarity.verdict(
                    scores[index], people, order[index], params, allowed, wanted=own
                )[0]
            decisions.append((index, offered, score, why))
        return decisions

    def breakdown(self, decisions):
        """Counter of why the known faces are (or are not) offered to their own person."""
        return Counter(
            why for index, _offered, _score, why in decisions if index < len(self.accepted)
        )

    def metrics(self, decisions):
        """precision@12, recall and junk share of what the page would offer."""
        return self.offers_to_metrics(
            [(index, offered, score) for index, offered, score, _why in decisions if offered]
        )

    def offers_to_metrics(self, offers):
        """offers: [(row, person, score)] → precision@12, recall, junk share."""
        by_person, correct, labelled, junk = {}, 0, 0, 0
        for row, person, score in offers:
            label = self.label(row, person)
            if label is None:
                continue
            labelled += 1
            correct += label
            junk += self.kind[row] != "accepted"
            by_person.setdefault(person, []).append((score, label))
        precisions = []
        for person in self.people:
            top = sorted(by_person.get(person, []), key=lambda item: -item[0])[:PER_PERSON]
            if top:
                precisions.append(sum(label for _score, label in top) / len(top))
        return {
            "precision": float(np.mean(precisions)) if precisions else 0.0,
            "recall": correct / len(self.accepted),
            "junk": junk / labelled if labelled else 0.0,
        }

    def label(self, row, person):
        """1 right, 0 wrong, None unknown (a dismissed face offered to someone else)."""
        kind = self.kind[row]
        if kind == "accepted":
            return int(self.own[row] == person)
        if kind == "junk":
            return 0
        return 0 if (self.rows[row][0], person) in self.skips else None

    def baseline(self):
        """The algorithm before the fix: the max over every reference, offered to every
        person above FACE_MATCH_THRESHOLD, no gate, no competition."""
        refs = np.arange(len(self.accepted))
        offers = []
        for start in range(0, len(self.rows), CHUNK):
            stop = min(start + CHUNK, len(self.rows))
            sims = self.matrix[start:stop] @ self.ref_matrix.T
            for row in range(start, min(stop, len(self.accepted))):
                sims[row - start, row] = -np.inf
            people, scores, _best = similarity.person_scores(sims, self.ref_pids[refs], 1)
            rows, columns = np.nonzero(scores >= settings.FACE_MATCH_THRESHOLD)
            for row, column in zip(rows.tolist(), columns.tolist(), strict=True):
                offers.append((start + row, people[column], float(scores[row, column])))
        return self.offers_to_metrics(offers)
