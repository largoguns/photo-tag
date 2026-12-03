"""Classify the colour mode of existing photos, or write a calibration report."""

import csv
from collections import Counter

from django.core.management.base import BaseCommand, CommandError

from catalog.models import Photo
from scanner.services import color

REPORT_FIELDS = [
    "photo_id",
    "file_name",
    "color_mode",
    "stored_mode",
    "manual",
    "chroma_p90",
    "hue_spread",
    "hue_mean",
    "valid_ratio",
]


class Command(BaseCommand):
    help = (
        "Classify photos as colour, sepia, tinted or black and white. By default only the "
        "photos never classified; --report writes a CSV to calibrate the thresholds and "
        "saves nothing."
    )

    def add_arguments(self, parser):
        which = parser.add_mutually_exclusive_group()
        which.add_argument("--all", action="store_true", help="Reclassify every photo.")
        which.add_argument(
            "--only-unknown", action="store_true", help="Only photos classified as unknown."
        )
        parser.add_argument("--report", metavar="CSV", help="Write a report instead of saving.")

    def handle(self, *args, **options):
        photos = Photo.objects.visible().order_by("pk")
        if options["only_unknown"]:
            photos = photos.filter(color_mode=Photo.ColorMode.UNKNOWN)
        elif not (options["all"] or options["report"]):
            photos = photos.filter(color_metrics__isnull=True)
        photos = photos.only("pk", "file_name", "color_mode", "color_mode_manual")
        if options["report"]:
            self._report(photos, options["report"])
        else:
            self._classify(photos)

    def _classify(self, photos):
        modes, skipped = Counter(), 0
        for photo in photos.iterator():
            image = color.read(photo)
            if image is None:
                skipped += 1
                continue
            color.apply(photo, image)
            modes[photo.color_mode] += 1
        self._summary(modes, skipped)

    def _report(self, photos, path):
        modes, skipped = Counter(), 0
        try:
            handle = open(path, "w", newline="", encoding="utf-8")  # noqa: SIM115
        except OSError as exc:
            raise CommandError(f"Cannot write {path}: {exc}") from exc
        with handle:
            writer = csv.DictWriter(handle, fieldnames=REPORT_FIELDS)
            writer.writeheader()
            for photo in photos.iterator():
                image = color.read(photo)
                if image is None:
                    skipped += 1
                    continue
                result = color.classify(image)
                modes[result.mode] += 1
                writer.writerow(
                    {
                        "photo_id": photo.pk,
                        "file_name": photo.file_name,
                        "color_mode": result.mode,
                        "stored_mode": photo.color_mode,
                        "manual": int(photo.color_mode_manual),
                        **{key: result.metrics.get(key) for key in REPORT_FIELDS[5:]},
                    }
                )
        self._summary(modes, skipped)

    def _summary(self, modes, skipped):
        counts = " ".join(f"{mode}={count}" for mode, count in sorted(modes.items()))
        self.stdout.write(f"classified={sum(modes.values())} skipped={skipped} {counts}".rstrip())
