"""Identity suggestions from face embeddings (spec section 3.5).

Only suggestions: accepting an identity always goes through a proposal and votes.
"""

import logging
import warnings
from dataclasses import dataclass

import numpy as np
from django.conf import settings
from django.utils.translation import gettext as _

from catalog.models import Face, Person, Proposal

EMBEDDING_DIM = 128
logger = logging.getLogger(__name__)


@dataclass
class Suggestion:
    person: Person
    score: float
    # The face of that person most similar to this one (shown in the suggestion).
    face_id: int | None = None
    # «muy probable»: only the first suggestion, when it is strong and beats the next
    # person by the candidates' margin (fix-face-candidates-quality.md, 4).
    strong: bool = False

    @property
    def label(self):
        return _("muy probable") if self.strong else _("posible")


@dataclass
class Candidate:
    face: Face
    score: float


def _vector(data):
    return np.frombuffer(bytes(data), dtype=np.float32)


def _matrix(blobs):
    if not blobs:
        return np.zeros((0, EMBEDDING_DIM), dtype=np.float32)
    return np.vstack([_vector(b) for b in blobs])


def _identified_faces():
    """Accepted faces of people. Pets are left out (spec 5.16): the embedding model is for
    human faces, so a pet is never suggested and never gets candidate faces."""
    return Face.objects.filter(
        status=Face.Status.ACTIVE,
        person__isnull=False,
        person__is_pet=False,
        embedding__isnull=False,
        photo__discarded=False,
        photo__scan__reviewed=True,
    )


class IdentityIndex:
    """Embeddings of every accepted face, loaded once per request."""

    def __init__(self):
        rows = list(_identified_faces().values_list("person_id", "pk", "embedding"))
        self.person_ids = np.array([r[0] for r in rows], dtype=np.int64)
        self.face_ids = [r[1] for r in rows]
        self.matrix = _matrix([r[2] for r in rows])

    def best_by_person(self, vector):
        """{person_id: (best cosine similarity, pk of that face)} for one embedding."""
        if not len(self.person_ids):
            return {}
        scores = self.matrix @ vector
        best = {}
        for person_id, face_id, score in zip(
            self.person_ids.tolist(), self.face_ids, scores.tolist(), strict=True
        ):
            if score > best.get(person_id, (-1.0, None))[0]:
                best[person_id] = (score, face_id)
        return best

    def suggestions_for_face(self, face, limit=3):
        if face.embedding is None or face.person_id:
            return []
        excluded = set(
            face.photo.faces.filter(status=Face.Status.ACTIVE, person__isnull=False)
            .exclude(pk=face.pk)
            .values_list("person_id", flat=True)
        )
        excluded |= set(
            Proposal.objects.filter(
                face=face, kind=Proposal.Kind.FACE_IDENTITY, status=Proposal.Status.OPEN
            ).values_list("person_id", flat=True)
        )
        # «No es <persona>» (fix-face-candidates-quality.md, 6): never suggested again.
        from catalog.models import FaceCandidateSkip

        excluded |= set(
            FaceCandidateSkip.objects.filter(face=face).values_list("person_id", flat=True)
        )
        everyone = sorted(
            (
                (score, person_id, face_id)
                for person_id, (score, face_id) in self.best_by_person(
                    _vector(face.embedding)
                ).items()
                if person_id not in excluded
            ),
            key=lambda item: (item[0], item[1]),
            reverse=True,
        )
        ranked = [item for item in everyone if item[0] >= settings.FACE_MATCH_THRESHOLD][:limit]
        people = Person.objects.in_bulk([person_id for _, person_id, _f in ranked])
        second = everyone[1][0] if len(everyone) > 1 else -1.0
        return [
            Suggestion(
                person=people[person_id],
                score=round(score, 3),
                face_id=face_id,
                strong=index == 0
                and score >= settings.FACE_MATCH_STRONG
                and score - second >= settings.FACE_CANDIDATE_MARGIN,
            )
            for index, (score, person_id, face_id) in enumerate(ranked)
            if person_id in people
        ]

    def similar_faces(self, vector, person_id, limit=6):
        """Pks of the faces of `person_id`, the most similar to `vector` first."""
        if not len(self.person_ids):
            return []
        scores = self.matrix @ vector
        mine = [
            (score, face_id)
            for pid, face_id, score in zip(
                self.person_ids.tolist(), self.face_ids, scores.tolist(), strict=True
            )
            if pid == person_id
        ]
        mine.sort(key=lambda item: -item[0])
        return [face_id for _score, face_id in mine[:limit]]


def suggestions_for_face(face, limit=3):
    return IdentityIndex().suggestions_for_face(face, limit)


def _unknown_faces():
    """Faces nobody has named yet: active, not marked «Sin identificar» (or removed with
    «Limpiar caras»), with an embedding, in a photo everyone can see."""
    return Face.objects.filter(
        status=Face.Status.ACTIVE,
        person__isnull=True,
        ignored=False,
        embedding__isnull=False,
        photo__discarded=False,
        photo__scan__reviewed=True,
    )


# --- «Puede que aparezca en» (fix-face-candidates-quality.md) --------------------------------

CHUNK = 1000  # unknown faces compared at a time: bounds the memory of the similarity matrix


@dataclass
class Params:
    """The knobs of the candidates, from the settings unless given (the eval tries others)."""

    threshold: float = None
    margin: float = None
    top_k: int = None
    # The junk rule: a «face» above `junk_threshold` for `junk_people` people or more is
    # dropped (0 people: no junk rule).
    junk_threshold: float = None
    junk_people: int = None

    def __post_init__(self):
        if self.junk_threshold is None:
            self.junk_threshold = settings.FACE_MATCH_THRESHOLD
        if self.junk_people is None:
            self.junk_people = settings.FACE_CANDIDATE_JUNK_PEOPLE
        if self.threshold is None:
            self.threshold = settings.FACE_CANDIDATE_THRESHOLD
        if self.margin is None:
            self.margin = settings.FACE_CANDIDATE_MARGIN
        if self.top_k is None:
            self.top_k = settings.FACE_CANDIDATE_TOP_K


def person_scores(sims, ref_person_ids, top_k):
    """(person ids, scores, best reference) of each row of `sims` (faces × references):
    a person's score is the mean of the `top_k` most similar of their references (fewer if
    they have fewer; -inf entries, a face left out of its own references, do not count),
    and the best reference is the index of the most similar one."""
    ref_person_ids = np.asarray(ref_person_ids)
    people = sorted(set(ref_person_ids.tolist()))
    scores = np.full((sims.shape[0], len(people)), -np.inf, dtype=np.float32)
    best = np.zeros((sims.shape[0], len(people)), dtype=np.int64)
    for column, person_id in enumerate(people):
        index = np.flatnonzero(ref_person_ids == person_id)
        block = sims[:, index]
        best[:, column] = index[np.argmax(block, axis=1)]
        k = min(top_k, len(index))
        top = -np.sort(-block, axis=1)[:, :k] if k < len(index) else block
        top = np.where(np.isfinite(top), top, np.nan)
        with warnings.catch_warnings(), np.errstate(all="ignore"):
            warnings.simplefilter("ignore", RuntimeWarning)  # a row with no reference left
            mean = np.nanmean(top, axis=1)
        scores[:, column] = np.where(np.isnan(mean), -np.inf, mean)
    return people, scores, best


# Why a face goes, or does not go, to a person (the eval counts them).
OFFERED, JUNK, OTHER_PERSON, FEW_REFERENCES, THRESHOLD, MARGIN = (
    "offered",
    "junk",
    "other_person",
    "few_references",
    "threshold",
    "margin",
)


def verdict(row_scores, people, order, params, eligible, wanted=None):
    """(reason, person id, score) for one face: `wanted` the person to judge it for (the
    eval: its own person), else its best person."""
    if params.junk_people and (row_scores >= params.junk_threshold).sum() >= params.junk_people:
        return JUNK, None, None
    first = order[0]
    person_id = people[first]
    if wanted is not None and person_id != wanted:
        return OTHER_PERSON, person_id, float(row_scores[first])
    score = float(row_scores[first])
    second = float(row_scores[order[1]]) if len(people) > 1 else -np.inf
    if person_id not in eligible:
        return FEW_REFERENCES, person_id, score
    if score < params.threshold:
        return THRESHOLD, person_id, score
    if score - second < params.margin:
        return MARGIN, person_id, score
    return OFFERED, person_id, score


def assign(scores, people, params, eligible):
    """{row: (person id, score)}: each face to its best person, if that person is
    `eligible`, the score reaches the threshold and beats the second best by the margin;
    and the rows dropped as junk (`params.junk_*`)."""
    found, junk = {}, set()
    if not people:
        return found, junk
    order = np.argsort(-scores, axis=1)
    for row in range(scores.shape[0]):
        reason, person_id, score = verdict(scores[row], people, order[row], params, eligible)
        if reason == JUNK:
            junk.add(row)
        elif reason == OFFERED:
            found[row] = (person_id, score)
    return found, junk


def _usable_rows(queryset, sharpness, *fields):
    """Rows of `queryset` that pass the quality gate (the landmarks checked here)."""
    from catalog.services import face_quality

    rows = queryset.filter(face_quality.usable_q(sharpness)).values_list(
        *fields, "x", "y", "w", "h", "landmarks"
    )
    width = len(fields)
    return [row[:width] for row in rows if face_quality.frontal(*row[width:])]


def skipped_pairs(person_ids=None):
    """{(person id, face pk)} dismissed with «No es <persona>»."""
    from catalog.models import FaceCandidateSkip

    rows = FaceCandidateSkip.objects.all()
    if person_ids is not None:
        rows = rows.filter(person_id__in=person_ids)
    return set(rows.values_list("person_id", "face_id"))


def _candidates_by_person(person_ids, params=None):
    """{person_id: [(score, face_pk)]} of unidentified faces that look like each person.

    Only faces and references that pass the quality gate; each face goes to its best person
    alone, by a margin; a person needs two usable references. Skips faces with an open
    identity proposal (for anyone), in photos where the person already is, or dismissed
    for them.
    """
    from catalog.services import face_quality

    params = params or Params()
    sharpness = face_quality.min_sharpness()
    references = _usable_rows(_identified_faces(), sharpness, "person_id", "embedding")
    counts = {}
    for person_id, _embedding in references:
        counts[person_id] = counts.get(person_id, 0) + 1
    eligible = {pid for pid in person_ids if counts.get(pid, 0) >= 2}
    if not eligible:
        return {}
    # A face somebody already named (its proposal still waiting for votes) is not offered
    # for anyone else either.
    being_named = Proposal.objects.filter(
        kind=Proposal.Kind.FACE_IDENTITY, status=Proposal.Status.OPEN, face__isnull=False
    ).values("face_id")
    unknown = _usable_rows(
        _unknown_faces().exclude(pk__in=being_named), sharpness, "pk", "photo_id", "embedding"
    )
    if not unknown:
        return {}
    photos_with = {}
    for person_id, photo_id in (
        _identified_faces().filter(person_id__in=eligible).values_list("person_id", "photo_id")
    ):
        photos_with.setdefault(person_id, set()).add(photo_id)
    skipped = skipped_pairs(eligible)
    ref_matrix = _matrix([embedding for _pid, embedding in references])
    ref_pids = [pid for pid, _embedding in references]
    result, junk = {}, 0
    for start in range(0, len(unknown), CHUNK):
        chunk = unknown[start : start + CHUNK]
        sims = _matrix([row[2] for row in chunk]) @ ref_matrix.T
        people, scores, _best = person_scores(sims, ref_pids, params.top_k)
        found, dropped = assign(scores, people, params, eligible)
        junk += len(dropped)
        for row, (person_id, score) in found.items():
            face_pk, photo_id, _embedding = chunk[row]
            if photo_id in photos_with.get(person_id, ()) or (person_id, face_pk) in skipped:
                continue
            result.setdefault(person_id, []).append((score, face_pk))
    logger.info("event=face_candidates_junk n=%s", junk)
    return result


def candidate_faces_for_person(person, limit=12):
    """Unidentified faces that look most like `person`, best first."""
    ranked = sorted(
        _candidates_by_person([person.pk]).get(person.pk, []), key=lambda pair: -pair[0]
    )[:limit]
    faces = Face.objects.select_related("photo").in_bulk([face_pk for _, face_pk in ranked])
    return [Candidate(face=faces[face_pk], score=round(score, 3)) for score, face_pk in ranked]


def candidate_counts(person_ids):
    """{person_id: number of candidate faces} for the persons list (only people with some)."""
    return {
        person_id: len(pairs)
        for person_id, pairs in _candidates_by_person(person_ids).items()
        if pairs
    }
