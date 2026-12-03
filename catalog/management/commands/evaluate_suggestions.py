"""Leave-one-out check of the event, year and location suggestions (spec 5.18).

Each photo with accepted values is treated as if it had none and compared with the rest:
how often the right value is the first suggestion (top-1) or among the first three (top-3),
with all the signals and with each one alone. Use it to tune the weights and thresholds.
"""

from django.core.management.base import BaseCommand

from catalog.models import Photo
from catalog.services import photo_suggestions as ps


def _truth(photo, entry):
    return {
        ps.EVENT: entry.events or None,
        ps.LOCATION: entry.location_id,
        ps.DATE: entry.date,
    }


def _hit(field_name, suggestion, truth):
    if field_name == ps.DATE:
        precision, year = truth
        if suggestion.precision == Photo.DatePrecision.DECADE:
            return year // 10 * 10 == suggestion.year
        return precision != Photo.DatePrecision.DECADE and year == suggestion.year
    if field_name == ps.EVENT:
        return suggestion.key in truth  # any of the photo's events
    return suggestion.key == truth


def evaluate(index, weights=None, limit=None):
    """{field: (photos with a value, with some suggestion, top-1 hits, top-3 hits)}."""
    stats = {f: [0, 0, 0, 0] for f in ps.FIELDS}
    references = index.references[:limit] if limit else index.references
    photos = Photo.objects.in_bulk([e.pk for e in references])
    for entry in references:
        photo = photos[entry.pk]
        found = ps.suggestions_for_photo(photo, index, hide_accepted=True, weights=weights)
        for field_name, truth in _truth(photo, entry).items():
            if truth is None:
                continue
            row = stats[field_name]
            row[0] += 1
            suggestions = found[field_name]
            if suggestions:
                row[1] += 1
            hits = [_hit(field_name, s, truth) for s in suggestions[:3]]
            row[2] += bool(hits[:1] and hits[0])
            row[3] += any(hits)
    return stats


class Command(BaseCommand):
    help = "Measure how often the event, year and location suggestions are right."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, help="Only the first N catalogued photos.")
        parser.add_argument(
            "--signals", action="store_true", help="Also measure each signal on its own."
        )

    def report(self, title, stats):
        self.stdout.write(title)
        for field_name, (total, covered, top1, top3) in stats.items():
            if not total:
                self.stdout.write(f"  {field_name:<9} no photos")
                continue
            self.stdout.write(
                f"  {field_name:<9} photos={total} suggested={covered / total:.0%} "
                f"top1={top1 / total:.0%} top3={top3 / total:.0%}"
            )

    def handle(self, *args, **options):
        index = ps.SceneIndex()
        self.report("all signals", evaluate(index, limit=options["limit"]))
        if options["signals"]:
            for signal in ps.SIGNALS:
                weights = {
                    f: {s: (w if s == signal else 0.0) for s, w in ws.items()}
                    for f, ws in ps.WEIGHTS.items()
                }
                self.report(f"only {signal}", evaluate(index, weights, options["limit"]))
