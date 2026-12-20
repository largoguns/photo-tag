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
GRID_WEIGHTS = (0.25, 0.5, 1.0, 2.0)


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


def run(found, settings_, sources):
    return [(date_estimate.combine(inputs, settings_, sources), real) for _p, real, inputs in found]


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
        self.stdout.write(f"\nGrid over {len(found)} photos (W_LOOK = 1, the others relative)")
        results = []
        for top_k, age, scan, printed, first in itertools.product(
            GRID_TOP_K, GRID_WEIGHTS, GRID_WEIGHTS, GRID_WEIGHTS, GRID_WEIGHTS
        ):
            settings_ = date_estimate.params(
                top_k=top_k, look=1.0, age=age, scan=scan, print=printed, first_seen=first
            )
            row = score(run(found, settings_, date_estimate.SOURCES))
            key = (row["hit2"] * row["covered"], -(row["mae"] or 99))
            results.append((key, settings_, row))
        results.sort(key=lambda r: r[0], reverse=True)
        self.stdout.write(
            f"{'TOP_K':>5} {'AGE':>5} {'SCAN':>5} {'PRINT':>5} {'FIRST':>5} "
            f"{'with':>6} {'MAE':>6} {'±1':>6} {'±2':>6} {'range':>6}"
        )
        for _key, s, row in results[:10]:
            mae = f"{row['mae']:.2f}" if row["mae"] is not None else "—"
            self.stdout.write(
                f"{s['top_k']:>5} {s['age']:>5} {s['scan']:>5} {s['print']:>5} "
                f"{s['first_seen']:>5} {row['covered']:>6.0%} {mae:>6} {row['hit1']:>6.0%} "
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
