"""Restoring metrics of the photos (docs/spec/restore.md, «Detección automática»): a CSV to
tune the thresholds of scanner/services/restore.py, and --save to mark the photos analysed
before the detection existed."""

import csv

from django.core.management.base import BaseCommand, CommandError

from catalog.models import Photo
from scanner.services import color, restore

FIELDS = [
    "photo_id",
    "file_name",
    "color_mode",
    "cast",
    "chroma",
    "dust_per_mp",
    "needs_restore",
    "stored",
]


class Command(BaseCommand):
    help = (
        "Write a CSV with the colour cast, chroma and specks per megapixel of every photo, "
        "and whether it would be «Para restaurar». Photos without those metrics are measured; "
        "--save stores them (and the mark), otherwise nothing is saved."
    )

    def add_arguments(self, parser):
        parser.add_argument("csv", help="Where to write the report.")
        parser.add_argument(
            "--save", action="store_true", help="Store the metrics measured now and the mark."
        )

    def handle(self, *args, **options):
        try:
            handle = open(options["csv"], "w", newline="", encoding="utf-8")  # noqa: SIM115
        except OSError as exc:
            raise CommandError(f"Cannot write {options['csv']}: {exc}") from exc
        written = measured = marked = skipped = 0
        photos = Photo.objects.visible().order_by("pk")
        with handle:
            writer = csv.DictWriter(handle, fieldnames=FIELDS)
            writer.writeheader()
            for photo in photos.iterator():
                metrics = dict(photo.color_metrics or {})
                stored = bool(metrics.get("restore"))
                if not stored:
                    image = color.read(photo)
                    if image is None:
                        skipped += 1
                        continue
                    metrics["restore"] = restore.analyse(image)
                    measured += 1
                needs = color.needs_restore(photo.color_mode, metrics)
                if options["save"] and (not stored or needs != photo.needs_restore):
                    Photo.objects.filter(pk=photo.pk).update(
                        color_metrics=metrics, needs_restore=needs
                    )
                marked += needs
                writer.writerow(
                    {
                        "photo_id": photo.pk,
                        "file_name": photo.file_name,
                        "color_mode": photo.color_mode,
                        **{key: metrics["restore"].get(key) for key in FIELDS[3:6]},
                        "needs_restore": int(needs),
                        "stored": int(stored),
                    }
                )
                written += 1
        self.stdout.write(
            f"photos={written} measured={measured} to_restore={marked} skipped={skipped}"
            + (" saved" if options["save"] else "")
        )
