"""Evaluate «¿De cuándo es esta foto?» (photo-date-estimate.md, 4) by leave-one-out.

Every dated photo (exact or year) with an identified person is estimated as if it had no
date: its own faces are never references and nothing reads its date. Prints the mean
absolute error, the share within ±1 and ±2 years, how often the real year falls in the
shown range and the share of photos with an estimate, overall, per source and per
confidence. `--grid` tries the weights and TOP_K; `--write` stores alta's ±1-year hit rate,
the gate for «Proponer <año>» as the primary button.
"""

import itertools
import time

from django.core.management.base import BaseCommand
from django.db.models import Q

from catalog.models import CatalogSettings, Face, Photo
from catalog.services import date_estimate

ONLY = {
    "look": ("look",),
    "age": ("age",),
    "scan": ("scan",),
    "print": ("print",),
    "all": date_estimate.SOURCES,
}
GRID_TOP_K = (3, 5, 8)
# Relative to W_LOOK = 1. AGE and FIRST_SEEN are only tried when some photo has them
# (otherwise they change nothing and only multiply the time); FIRST_SEEN caps at 0.9.
GRID = {
    "scan": (0.0, 0.25, 0.5, 1.0),
    "print": (1.0, 2.0, 3.0, 4.0),
    "age": (0.25, 0.5, 1.0),
    "first_seen": (0.25, 0.5, 0.9),
}
PROGRESS_STEPS = 10  # a line every 10 %


def cases(limit=None):
    """[(photo, real year, inputs)] of every dated photo with an identified person."""
    with_people = Face.objects.filter(
        status=Face.Status.ACTIVE, person__isnull=False, person__is_pet=False
    ).values("photo_id")
    photos = (
        Photo.objects.visible()
        .filter(
            Q(date_precision=Photo.DatePrecision.EXACT)
            | Q(date_precision=Photo.DatePrecision.YEAR),
            date_value__isnull=False,
            pk__in=with_people,
        )
        .select_related("scan")
        .order_by("pk")
    )
    if limit:
        photos = photos[:limit]
    found = []
    for photo in photos:
        inputs = date_estimate.gather(photo, None, compute_looks=False)
        found.append((photo, photo.date_value.year, inputs))
    return found


def score(rows):
    """{"n", "covered", "mae", "hit1", "hit2", "inside"} of [(estimate, real year)]."""
    total = len(rows)
    done = [(e, real) for e, real in rows if e.found]
    if not done:
        return {"n": total, "covered": 0.0, "mae": None, "hit1": 0.0, "hit2": 0.0, "inside": 0.0}
    errors = [abs(e.year - real) for e, real in done]
    return {
        "n": total,
        "covered": len(done) / total if total else 0.0,
        "mae": sum(errors) / len(errors),
        "hit1": sum(1 for x in errors if x <= 1) / len(done),
        "hit2": sum(1 for x in errors if x <= 2) / len(done),
        "inside": sum(1 for e, real in done if e.low <= real <= e.high) / len(done),
    }


def run(found, settings_, sources, texts=True):
    return [
        (date_estimate.combine(inputs, settings_, sources, texts=texts), real)
        for _p, real, inputs in found
    ]


def grid_axes(found):
    """{weight: values to try}: AGE and FIRST_SEEN only when some photo has them."""
    people = [item for _p, _real, inputs in found for item in inputs.people]
    axes = {"scan": GRID["scan"], "print": GRID["print"]}
    if any(item.age for item in people):
        axes["age"] = GRID["age"]
    if any(item.first_seen is not None for item in people):
        axes["first_seen"] = GRID["first_seen"]
    return axes


def _mae(row):
    return f"{row['mae']:.2f}" if row["mae"] is not None else "—"


class Command(BaseCommand):
    help = "Leave-one-out evaluation of the photo date estimate (photo-date-estimate.md, 4)."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=0, help="Photos at most (0: all).")
        parser.add_argument("--grid", action="store_true", help="Try weights and TOP_K.")
        parser.add_argument(
            "--sample", type=int, default=400, help="Photos used by --grid (default 400)."
        )
        parser.add_argument(
            "--write", action="store_true", help="Store alta's ±1-year hit rate (the gate)."
        )

    def handle(self, *args, **options):
        started = time.monotonic()
        found = cases(options["limit"] or None)
        if not found:
            self.stdout.write("No dated photos with identified people: nothing to evaluate.")
            return
        self.stdout.write(f"{len(found)} photos ({time.monotonic() - started:.1f} s to read).")
        settings_ = date_estimate.params()
        self.table(
            "Per source",
            [(name, score(run(found, settings_, only))) for name, only in ONLY.items()],
        )
        rows = run(found, settings_, date_estimate.SOURCES)
        levels = [
            (level, score([(e, real) for e, real in rows if e.confidence == level]))
            for level in (date_estimate.HIGH, date_estimate.MEDIUM, date_estimate.LOW)
        ]
        self.table("Per confidence (all sources)", levels)
        high = dict(levels)[date_estimate.HIGH]
        gate = high["n"] and high["hit1"] >= date_estimate.GATE
        self.stdout.write(
            f"Gate: alta ±1 = {high['hit1']:.0%} over {high['n']} photos → "
            + ("«Proponer <año>» primary at alta." if gate else "«Proponer década» primary.")
        )
        if options["write"]:
            current = CatalogSettings.load()
            current.date_estimate_high_hits = round(high["hit1"], 3) if high["n"] else None
            current.save(update_fields=["date_estimate_high_hits"])
            self.stdout.write(self.style.SUCCESS("Gate written."))
        if options["grid"]:
            self.grid(found[: options["sample"]])

    def table(self, title, rows):
        self.stdout.write(f"\n{title}")
        self.stdout.write(
            f"{'':<8} {'n':>5} {'with':>6} {'MAE':>6} {'±1':>6} {'±2':>6} {'range':>6}"
        )
        for name, row in rows:
            mae = f"{row['mae']:.2f}" if row["mae"] is not None else "—"
            self.stdout.write(
                f"{name:<8} {row['n']:>5} {row['covered']:>6.0%} {mae:>6} "
                f"{row['hit1']:>6.0%} {row['hit2']:>6.0%} {row['inside']:>6.0%}"
            )

    def grid(self, found):
        axes = grid_axes(found)
        fixed = sorted({"age", "first_seen"} - set(axes))
        combos = [
            (top_k, dict(zip(axes, values, strict=True)))
            for top_k in GRID_TOP_K
            for values in itertools.product(*axes.values())
        ]
        self.stdout.write(
            f"\nGrid over {len(found)} photos, {len(combos)} settings (W_LOOK = 1, the others "
            "relative" + (f"; not tried, no data: {', '.join(fixed)}" if fixed else "") + ")"
        )
        started = time.monotonic()
        results = []
        step = max(1, len(combos) // PROGRESS_STEPS)
        for done, (top_k, weights) in enumerate(combos, start=1):
            settings_ = date_estimate.params(top_k=top_k, look=1.0, **weights)
            row = score(run(found, settings_, date_estimate.SOURCES, texts=False))
            key = (row["hit2"] * row["covered"], -(row["mae"] or 99))
            results.append((key, settings_, row))
            if done % step == 0 or done == len(combos):
                elapsed = time.monotonic() - started
                left = elapsed / done * (len(combos) - done)
                best = max(results, key=lambda r: r[0])[2]
                self.stdout.write(
                    f"  {done * 100 // len(combos):>3}%  {elapsed:.0f} s, ~{left:.0f} s left · "
                    f"best so far ±2 {best['hit2']:.0%}, MAE {_mae(best)}"
                )
                self.stdout.flush()
        results.sort(key=lambda r: r[0], reverse=True)
        self.stdout.write(
            f"\n{'TOP_K':>5} {'AGE':>5} {'SCAN':>5} {'PRINT':>5} {'FIRST':>5} "
            f"{'with':>6} {'MAE':>6} {'±1':>6} {'±2':>6} {'range':>6}"
        )
        for _key, s, row in results[:10]:
            self.stdout.write(
                f"{s['top_k']:>5} {s['age']:>5} {s['scan']:>5} {s['print']:>5} "
                f"{s['first_seen']:>5} {row['covered']:>6.0%} {_mae(row):>6} {row['hit1']:>6.0%} "
                f"{row['hit2']:>6.0%} {row['inside']:>6.0%}"
            )
        best = results[0][1]
        self.stdout.write(
            "\nBest: "
            + " ".join(
                f"DATE_EST_{name.upper()}={best[key]}"
                for name, key in (
                    ("top_k", "top_k"),
                    ("w_look", "look"),
                    ("w_age", "age"),
                    ("w_scan", "scan"),
                    ("w_print", "print"),
                    ("w_first_seen", "first_seen"),
                )
            )
        )
