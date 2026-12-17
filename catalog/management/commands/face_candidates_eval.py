"""How good «Puede que aparezca en» is with the data already in the database, to choose
its settings and keep them honest (fix-face-candidates-quality.md, 7).

Ground truth:
- positives: every accepted face, left out of its own person's references (leave-one-out),
  should be offered to that person;
- negatives: faces marked «No es una cara» (rejected) or «Sin identificar» (ignored),
  offered to anyone, and faces dismissed with «No es <persona>», offered to that person.

For each setting of a grid (threshold, margin, detector score, top-k) and for the
algorithm before the fix (baseline) it prints the precision of the first 12 candidates
per person (people with at least 5 faces), the recall and the share of junk among the
offers. The suggested defaults are the best precision that keeps 70 % of the baseline's
recall.
"""

from itertools import product

import numpy as np
from django.conf import settings
from django.core.management.base import BaseCommand
from django.db.models import Q

from catalog.models import CatalogSettings, Face, FaceCandidateSkip
from catalog.services import face_quality
from catalog.services.similarity import (
    CHUNK,
    Params,
    _identified_faces,
    _matrix,
    assign,
    person_scores,
)

THRESHOLDS = (0.40, 0.45, 0.50)
MARGINS = (0.0, 0.03, 0.05, 0.08)
MIN_SCORES = (0.75, 0.85, 0.90)
TOP_KS = (1, 3, 5)
PER_PERSON = 12
MIN_FACES = 5
RECALL_KEPT = 0.7
FIELDS = ("pk", "person_id", "embedding", "score", "x", "y", "w", "h", "sharpness", "landmarks")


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
        negatives = self.negative_rows()
        skips = set(FaceCandidateSkip.objects.values_list("face_id", "person_id"))
        skip_faces = list(
            Face.objects.filter(pk__in={face for face, _person in skips}, embedding__isnull=False)
            .exclude(pk__in={row[0] for row in negatives})
            .values_list(*FIELDS)
        )
        if not accepted:
            self.stdout.write("No accepted faces with an embedding: nothing to evaluate.")
            return
        evaluation = Evaluation(accepted, negatives, skip_faces, skips)
        baseline = evaluation.baseline()
        self.stdout.write(
            f"{len(accepted)} accepted faces, {len(negatives)} rejected or ignored, "
            f"{len(skips)} dismissed pairs; sharpness limit: {face_quality.min_sharpness()}"
        )
        header = f"{'threshold':>9} {'margin':>6} {'min score':>9} {'top-k':>5} "
        header += f"{'prec@12':>8} {'recall':>7} {'junk':>6}"
        self.stdout.write(header)
        self.stdout.write(self.row("baseline", baseline))
        rows = []
        for min_score, top_k in product(MIN_SCORES, TOP_KS):
            for threshold, margin in product(THRESHOLDS, MARGINS):
                params = Params(threshold=threshold, margin=margin, top_k=top_k)
                result = evaluation.run(params, min_score)
                rows.append(((threshold, margin, min_score, top_k), result))
                self.stdout.write(self.row((threshold, margin, min_score, top_k), result))
        floor = baseline["recall"] * RECALL_KEPT
        kept = [row for row in rows if row[1]["recall"] >= floor]
        if kept:
            best = max(kept, key=lambda row: (row[1]["precision"], row[1]["recall"]))
            threshold, margin, min_score, top_k = best[0]
            self.stdout.write(
                f"Suggested: FACE_CANDIDATE_THRESHOLD={threshold} FACE_CANDIDATE_MARGIN={margin} "
                f"FACE_CANDIDATE_MIN_SCORE={min_score} FACE_CANDIDATE_TOP_K={top_k}"
            )
        else:
            self.stdout.write("No setting keeps 70 % of the baseline's recall.")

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
    def row(label, result):
        if isinstance(label, tuple):
            threshold, margin, min_score, top_k = label
            label = f"{threshold:>9.2f} {margin:>6.2f} {min_score:>9.2f} {top_k:>5}"
        else:
            label = f"{label:>33}"
        return (
            f"{label} {result['precision']:>8.1%} {result['recall']:>7.1%} {result['junk']:>6.1%}"
        )


class Evaluation:
    """The faces of the evaluation and their similarities, scored with the same functions
    as the page (similarity.person_scores and similarity.assign)."""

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
        counts = {}
        for pid in self.ref_pids.tolist():
            counts[pid] = counts.get(pid, 0) + 1
        self.people = {pid for pid, count in counts.items() if count >= MIN_FACES}

    def similarities(self, start, stop, refs):
        """Rows start..stop against the references `refs` (indexes of accepted faces); a
        face is never its own reference (-inf)."""
        sims = self.matrix[start:stop] @ self.ref_matrix[refs].T
        for row in range(start, min(stop, len(self.accepted))):
            hit = np.flatnonzero(refs == row)
            if len(hit):
                sims[row - start, hit] = -np.inf
        return sims

    def usable(self, min_score):
        limit = face_quality.min_sharpness()
        usable = []
        for _pk, _person, _embedding, score, x, y, w, h, sharpness, landmarks in self.rows:
            usable.append(
                (score is None or score >= min_score)
                and min(w, h) >= settings.FACE_CANDIDATE_MIN_PX
                and not (limit and sharpness is not None and sharpness < limit)
                and face_quality.frontal(x, y, w, h, landmarks)
            )
        return np.array(usable)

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
            sims = self.similarities(start, start + CHUNK, refs)
            people, scores, _best = person_scores(sims, self.ref_pids[refs], 1)
            rows, columns = np.nonzero(scores >= settings.FACE_MATCH_THRESHOLD)
            for row, column in zip(rows.tolist(), columns.tolist(), strict=True):
                offers.append((start + row, people[column], float(scores[row, column])))
        return self.offers_to_metrics(offers)

    def run(self, params, min_score):
        usable = self.usable(min_score)
        refs = np.flatnonzero(usable[: len(self.accepted)])
        if not len(refs):
            return {"precision": 0.0, "recall": 0.0, "junk": 0.0}
        counts = {}
        for pid in self.ref_pids[refs].tolist():
            counts[pid] = counts.get(pid, 0) + 1
        offers = []
        for start in range(0, len(self.rows), CHUNK):
            stop = min(start + CHUNK, len(self.rows))
            sims = self.similarities(start, stop, refs)
            people, scores, _best = person_scores(sims, self.ref_pids[refs], params.top_k)
            eligible = {pid for pid, count in counts.items() if count >= 2}
            found, _junk = assign(scores, people, params, eligible)
            for row, (person, score) in found.items():
                index = start + row
                if not usable[index]:
                    continue
                # Left out of its own references, its person needs two others.
                own = self.own[index] == person and index < len(self.accepted)
                if own and usable[index] and counts.get(person, 0) - 1 < 2:
                    continue
                offers.append((index, person, score))
        return self.offers_to_metrics(offers)
