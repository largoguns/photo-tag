"""Measure event matching before changing it (docs/spec/event-matching.md, 1.3).

Pairs of photos with the same accepted **specific** event (not a catch-all) are positive;
pairs whose specific events differ are negative. For a sample of photos, every other photo
with a specific event is scored by each signal and by combinations of them (a logistic
regression with 5-fold cross-validation by photo), and measured with:

- precision@5: the share of the 5 nearest that share an event with the photo;
- recall@20: the share of the photo's positives among its 20 nearest;
- average precision (area under the precision-recall curve) over every pair.

The report ends with the gate: go to phase 2 if the best combination improves precision@5
by at least 10 points over today's, or finds at least 30 % more correct candidates among
the 20 nearest at no less precision.
"""

import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from django.conf import settings

from catalog.models import Face, Photo, PhotoEvent, event_key
from catalog.services import photo_suggestions as ps

SIGNALS = ("visual", "print", "scan", "people", "scene2", "background", "clothing", "geo")
TODAY = ("visual", "print", "scan", "people")
COMBINATIONS = {
    "today_regression": TODAY,
    "today_scene2": (*TODAY, "scene2"),
    "today_scene2_background_clothing": (*TODAY, "scene2", "background", "clothing"),
    "all": SIGNALS,
}
NEIGHBOURS = 20
TOP = 5
FOLDS = 5
GEO_TOP = 20
GATE_POINTS = 0.10
GATE_MORE = 1.30
CASES_PATH = Path(settings.BASE_DIR) / "catalog" / "fixtures" / "event_match_cases.json"


def _vectors(blobs, dim):
    out = np.zeros((len(blobs), dim), dtype=np.float32)
    has = np.zeros(len(blobs), dtype=bool)
    for i, blob in enumerate(blobs):
        if blob:
            vector = np.frombuffer(bytes(blob), dtype=np.float16).astype(np.float32)
            if len(vector) == dim:
                out[i], has[i] = vector, True
    return out, has


@dataclass
class Data:
    """Every visible photo with what the signals need, in arrays."""

    pks: np.ndarray
    scans: np.ndarray
    visual: np.ndarray
    has_visual: np.ndarray
    scene2: np.ndarray
    has_scene2: np.ndarray
    background: np.ndarray
    has_background: np.ndarray
    prints: np.ndarray
    people: list
    clothes: list  # per photo: {person: [vectors]}
    events: list  # per photo: frozenset of specific event keys
    years: list
    file_names: list
    index: dict = field(default_factory=dict)
    decade_only: list = field(default_factory=list)  # the date is a decade: no known year


def load():
    rows = list(
        Photo.objects.visible()
        .order_by("pk")
        .values_list(
            "pk",
            "scan_id",
            "scene_embedding",
            "scene_v2",
            "background_v2",
            "print_features",
            "date_value",
            "file_name",
            "date_precision",
        )
    )
    pks = np.array([r[0] for r in rows], dtype=np.int64)
    index = {pk: i for i, pk in enumerate(pks.tolist())}
    visual, has_visual = _vectors([r[2] for r in rows], 1280)
    scene2, has_scene2 = _vectors([r[3] for r in rows], 384)
    background, has_background = _vectors([r[4] for r in rows], 384)
    prints = np.array([ps._print_row(r[5]) for r in rows], dtype=np.float32).reshape(
        len(rows), len(ps.PRINT_KEYS)
    )
    people = [set() for _ in rows]
    clothes = [{} for _ in rows]
    faces = Face.objects.filter(
        status=Face.Status.ACTIVE, person__isnull=False, photo_id__in=index
    ).values_list("photo_id", "person_id", "clothing_embedding")
    for photo_id, person_id, blob in faces:
        i = index[photo_id]
        people[i].add(person_id)
        if blob:
            clothes[i].setdefault(person_id, []).append(
                np.frombuffer(bytes(blob), dtype=np.float16).astype(np.float32)
            )
    events = [set() for _ in rows]
    specific = PhotoEvent.objects.filter(
        photo_id__in=index, event_type__is_catch_all=False
    ).values_list("photo_id", "event_type_id", "description")
    for photo_id, type_id, description in specific:
        events[index[photo_id]].add((type_id, event_key(description)))
    return Data(
        pks=pks,
        scans=np.array([r[1] for r in rows], dtype=np.int64),
        visual=visual,
        has_visual=has_visual,
        scene2=scene2,
        has_scene2=has_scene2,
        background=background,
        has_background=has_background,
        prints=prints,
        people=[frozenset(p) for p in people],
        clothes=clothes,
        events=[frozenset(e) for e in events],
        years=[r[6].year if r[6] else None for r in rows],
        decade_only=[bool(r[6]) and r[8] == Photo.DatePrecision.DECADE for r in rows],
        file_names=[r[7] for r in rows],
        index=index,
    )


# --- signals -----------------------------------------------------------------------------


def _clothing(data, i, js):
    """Best clothing cosine between faces of the same person in photo i and each of js."""
    out = np.zeros(len(js), dtype=np.float32)
    mine = data.clothes[i]
    if not mine:
        return out
    for k, j in enumerate(js):
        best = 0.0
        for person, vectors in data.clothes[j].items():
            for a in mine.get(person, ()):
                for b in vectors:
                    best = max(best, float(a @ b))
        out[k] = best
    return out


def signals(data, i, js, geo_for=None):
    """{signal: scores of photo i against the photos js} (raw values, 0–1)."""
    js = np.asarray(js, dtype=np.int64)
    out = {}
    visual = data.visual[js] @ data.visual[i] if data.has_visual[i] else np.zeros(len(js))
    out["visual"] = np.where(data.has_visual[js], visual, 0).astype(np.float32)
    diff = (data.prints[js] - data.prints[i]) / np.array(
        [ps.PRINT_SCALES[k] for k in ps.PRINT_KEYS], dtype=np.float32
    )
    squares = diff**2
    known = ~np.isnan(squares)
    sums = np.where(known, squares, 0).sum(axis=1)
    counts = known.sum(axis=1)
    mean = np.divide(sums, counts, out=np.full(len(js), np.inf), where=counts > 0)
    out["print"] = np.clip((np.exp(-np.sqrt(mean)) - ps.PRINT_FLOOR) / (1 - ps.PRINT_FLOOR), 0, 1)
    out["scan"] = (data.scans[js] == data.scans[i]).astype(np.float32)
    mine = data.people[i]
    out["people"] = np.array(
        [
            len(mine & data.people[j]) / len(mine | data.people[j])
            if mine and data.people[j]
            else 0
            for j in js
        ],
        dtype=np.float32,
    )
    for name, vectors, has in (
        ("scene2", data.scene2, data.has_scene2),
        ("background", data.background, data.has_background),
    ):
        value = vectors[js] @ vectors[i] if has[i] else np.zeros(len(js))
        out[name] = np.clip(np.where(has[js], value, 0), 0, 1).astype(np.float32)
    out["clothing"] = _clothing(data, i, js)
    out["geo"] = np.zeros(len(js), dtype=np.float32)
    if geo_for is not None:
        out["geo"] = geo_for(i, js, out)
    return out


def today(sig):
    """Today's event combination: the noisy-OR of photo_suggestions (scaled visual)."""
    visual = np.clip((sig["visual"] - ps.VISUAL_FLOOR) / (ps.VISUAL_FULL - ps.VISUAL_FLOOR), 0, 1)
    weights = ps.WEIGHTS[ps.EVENT]
    parts = [weights["visual"] * visual] + [
        weights[n] * sig[n] for n in ("print", "scan", "people")
    ]
    return 1 - np.prod(1 - np.vstack(parts), axis=0)


def geo_scorer(data):
    """geo for the GEO_TOP nearest (by scene2, else visual) of photo i; 0 for the rest."""
    from scanner.services import geo_match

    def score(i, js, sig):
        out = np.zeros(len(js), dtype=np.float32)
        ranking = sig["scene2"] if data.has_scene2[i] else sig["visual"]
        for k in np.argsort(-ranking)[:GEO_TOP]:
            out[k] = geo_match.match(_features(data, i), _features(data, int(js[k]))).score
        return out

    return score


@dataclass
class _Photo:
    file_name: str


# --- metrics -----------------------------------------------------------------------------


def metrics(scores, positives):
    """precision@5, recall@20, average precision, correct among the 20 nearest and their
    precision, for score and positive matrices (queries × candidates)."""
    p5, r20, correct20, top20 = [], [], 0, 0
    for row, pos in zip(scores, positives, strict=True):
        order = np.argsort(-row, kind="stable")
        p5.append(pos[order[:TOP]].mean() if len(order) else 0)
        hits = int(pos[order[:NEIGHBOURS]].sum())
        correct20 += hits
        top20 += min(NEIGHBOURS, len(order))
        if pos.any():
            r20.append(hits / pos.sum())
    flat, labels = scores.ravel(), positives.ravel()
    order = np.argsort(-flat, kind="stable")
    ranked = labels[order]
    ap = 0.0
    if ranked.any():
        precision = np.cumsum(ranked) / np.arange(1, len(ranked) + 1)
        ap = float(precision[ranked].mean())
    return {
        "precision_at_5": float(np.mean(p5)) if p5 else 0.0,
        "recall_at_20": float(np.mean(r20)) if r20 else 0.0,
        "average_precision": ap,
        "correct_20": correct20,
        "precision_20": correct20 / top20 if top20 else 0.0,
    }


# --- logistic regression (numpy, no new dependency) --------------------------------------


def fit_logistic(x, y, iterations=400, rate=0.5, l2=1e-3):
    """(weights, bias, mean, std) of a class-balanced logistic regression."""
    mean, std = x.mean(axis=0), x.std(axis=0)
    std[std == 0] = 1
    z = (x - mean) / std
    positives = max(1, int(y.sum()))
    negatives = max(1, len(y) - positives)
    sample = np.where(y, len(y) / (2 * positives), len(y) / (2 * negatives))
    weights, bias = np.zeros(z.shape[1]), 0.0
    for _ in range(iterations):
        p = 1 / (1 + np.exp(-(z @ weights + bias)))
        error = (p - y) * sample
        weights -= rate * (z.T @ error / len(y) + l2 * weights)
        bias -= rate * error.mean()
    return weights, bias, mean, std


def predict(model, x):
    weights, bias, mean, std = model
    return 1 / (1 + np.exp(-(((x - mean) / std) @ weights + bias)))


def cross_validated(features, positives, names):
    """Out-of-fold scores (queries × candidates) of a logistic regression on `names`, with
    folds by query, and the model fitted on everything."""
    q, c = positives.shape
    x = np.stack([features[n] for n in names], axis=-1).reshape(q * c, len(names))
    y = positives.reshape(-1).astype(np.float64)
    out = np.zeros(q * c)
    folds = np.arange(q) % FOLDS
    for fold in range(FOLDS):
        test = np.repeat(folds == fold, c)
        if not test.any() or test.all():
            continue
        model = fit_logistic(x[~test], y[~test])
        out[test] = predict(model, x[test])
    return out.reshape(q, c), fit_logistic(x, y)


# --- the evaluation ----------------------------------------------------------------------


@dataclass
class Result:
    queries: int = 0
    candidates: int = 0
    signals: dict = field(default_factory=dict)
    combinations: dict = field(default_factory=dict)
    weights: dict = field(default_factory=dict)
    cases: list = field(default_factory=list)
    gate: dict = field(default_factory=dict)


def gate(today_metrics, combinations):
    """The phase 2 decision: (go, best combination, reasons)."""
    best_name, best = max(combinations.items(), key=lambda item: item[1]["precision_at_5"])
    gain = best["precision_at_5"] - today_metrics["precision_at_5"]
    more = max(
        (
            (name, m["correct_20"] / today_metrics["correct_20"])
            for name, m in combinations.items()
            if today_metrics["correct_20"] and m["precision_20"] >= today_metrics["precision_20"]
        ),
        key=lambda item: item[1],
        default=(None, 0.0),
    )
    go = gain >= GATE_POINTS or more[1] >= GATE_MORE
    return {
        "go": go,
        "best": best_name,
        "gain_points": round(100 * gain, 1),
        "more_name": more[0],
        "more_ratio": round(more[1], 2),
    }


def evaluate(sample=400, seed=0, with_geo=True):
    data = load()
    pool = np.array([i for i, events in enumerate(data.events) if events], dtype=np.int64)
    result = Result()
    if len(pool) < 2:
        result.gate = {
            "go": False,
            "best": None,
            "gain_points": 0.0,
            "more_name": None,
            "more_ratio": 0.0,
            "empty": True,
        }
        return result, data
    _FEATURES.clear()
    rng = np.random.default_rng(seed)
    queries = rng.permutation(pool)[: min(sample, len(pool))]
    geo_for = geo_scorer(data) if with_geo else None
    features = {name: [] for name in SIGNALS}
    today_rows, positives = [], []
    for i in queries:
        js = pool[pool != i]
        sig = signals(data, int(i), js, geo_for)
        for name in SIGNALS:
            features[name].append(sig[name])
        today_rows.append(today(sig))
        positives.append(np.array([bool(data.events[i] & data.events[j]) for j in js]))
    features = {name: np.vstack(rows) for name, rows in features.items()}
    positives = np.vstack(positives)
    result.queries, result.candidates = len(queries), positives.shape[1]
    result.signals = {name: metrics(features[name], positives) for name in SIGNALS}
    today_metrics = metrics(np.vstack(today_rows), positives)
    result.combinations = {"today": today_metrics}
    trained = {}
    for name, names in COMBINATIONS.items():
        scores, model = cross_validated(features, positives, names)
        trained[name] = metrics(scores, positives)
        weights, bias, mean, std = model
        result.weights[name] = {
            "bias": round(float(bias), 3),
            **{n: round(float(w / s), 3) for n, w, s in zip(names, weights, std, strict=True)},
        }
    result.combinations.update(trained)
    result.gate = gate(today_metrics, trained)
    result.cases = cases(data, geo_for is not None)
    return result, data


# --- the cases of the fixture ------------------------------------------------------------


def load_cases(path=None):
    path = Path(path or CASES_PATH)
    return json.loads(path.read_text()) if path.is_file() else []


def case_photos(data, case):
    """Indices of the photos of a fixture case: its specific event (description, and type
    and year when given) plus the photo ids written in the case."""
    from catalog.models import EventType

    key = event_key(case.get("description", ""))
    types = None
    if case.get("event_type"):
        types = set(
            EventType.objects.filter(name__iexact=case["event_type"]).values_list("pk", flat=True)
        )
    found = []
    for i, events in enumerate(data.events):
        if any(k == key and (types is None or t in types) for t, k in events):
            if case.get("year") and data.years[i] not in (None, case["year"]):
                continue
            found.append(i)
    found += [data.index[pk] for pk in case.get("photo_ids", []) if pk in data.index]
    return list(dict.fromkeys(found))


def cases(data, with_geo, max_photos=8):
    out = []
    geo_for = None
    if with_geo:
        from scanner.services import geo_match

        def geo_for(i, js, _sig):
            return np.array(
                [geo_match.match(_features(data, i), _features(data, int(j))).score for j in js],
                dtype=np.float32,
            )

    for case in load_cases():
        photos = case_photos(data, case)[:max_photos]
        pairs = []
        for a in range(len(photos)):
            rest = photos[a + 1 :]
            if not rest:
                continue
            sig = signals(data, photos[a], rest, geo_for)
            for k, b in enumerate(rest):
                pairs.append(
                    {
                        "a": int(data.pks[photos[a]]),
                        "b": int(data.pks[b]),
                        **{name: round(float(sig[name][k]), 2) for name in SIGNALS},
                    }
                )
        out.append(
            {"name": case["name"], "photos": [int(data.pks[i]) for i in photos], "pairs": pairs}
        )
    return out


_FEATURES = {}


def _features(data, i):
    from scanner.services import geo_match

    if i not in _FEATURES:
        image = geo_match.photo_image(_Photo(data.file_names[i]))
        _FEATURES[i] = geo_match.features(image) if image is not None else (None, None)
    return _FEATURES[i]


# --- the report --------------------------------------------------------------------------


def _row(name, m):
    return (
        f"| {name} | {100 * m['precision_at_5']:.1f} | {100 * m['recall_at_20']:.1f} | "
        f"{m['average_precision']:.3f} | {m['correct_20']} |"
    )


HEADER = "| | precision@5 (%) | recall@20 (%) | AP | correct in top 20 |\n|---|---|---|---|---|"


def report(result):
    lines = ["# Event matching evaluation", ""]
    lines.append(
        f"{result.queries} photos sampled, each against {result.candidates} photos with a "
        "specific event. Positive: they share a specific event."
    )
    lines += ["", "## Signals", "", HEADER]
    lines += [_row(name, m) for name, m in result.signals.items()]
    lines += ["", "## Combinations", "", HEADER]
    lines += [_row(name, m) for name, m in result.combinations.items()]
    lines += [
        "",
        "`today` is the current noisy-OR; the others are logistic regressions "
        f"with {FOLDS}-fold cross-validation by photo.",
        "",
        "## Learnt weights",
        "",
    ]
    for name, weights in result.weights.items():
        parts = ", ".join(f"{k} {v:+.3f}" for k, v in weights.items())
        lines.append(f"- **{name}**: {parts}")
    lines += ["", "## Cases", ""]
    if not result.cases:
        lines.append("No cases in catalog/fixtures/event_match_cases.json.")
    for case in result.cases:
        lines += [
            f"### {case['name']}",
            "",
            f"Photos: {', '.join(map(str, case['photos'])) or '—'}",
            "",
        ]
        if case["pairs"]:
            lines.append("| pair | " + " | ".join(SIGNALS) + " |")
            lines.append("|---|" + "---|" * len(SIGNALS))
            for pair in case["pairs"]:
                values = " | ".join(f"{pair[name]:.2f}" for name in SIGNALS)
                lines.append(f"| {pair['a']}–{pair['b']} | {values} |")
        lines.append("")
    g = result.gate
    lines += ["## Gate", ""]
    if g.get("empty"):
        lines.append("Not enough photos with a specific event to measure anything.")
    lines.append(
        f"Best combination: **{g['best']}**, {g['gain_points']:+.1f} points of precision@5 "
        f"over today (needs +{100 * GATE_POINTS:.0f})."
    )
    if g["more_name"]:
        lines.append(
            f"Most correct candidates at no less precision: **{g['more_name']}**, "
            f"×{g['more_ratio']:.2f} (needs ×{GATE_MORE:.2f})."
        )
    lines += [
        "",
        "**Recommendation: go to phase 2.**"
        if g["go"]
        else "**Recommendation: stay with today's signals (phase 2 not justified).**",
        "",
    ]
    return "\n".join(lines)
