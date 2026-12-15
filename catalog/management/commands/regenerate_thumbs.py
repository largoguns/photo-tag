"""Make the thumbnails and the scan previews again from the originals.

They live on the local SSD (THUMBS_DIR, PREVIEWS_DIR; docs/spec/drive-storage.md): after
moving them, after a migration or after restoring, `--missing` makes only what is not
there (copying first what is still in the old place inside the photos folder). Run it in
the worker: the web container cannot write them.

`--size 800` backfills only that size, made from the 1600 thumbnail (the original is read
only when the 1600 is missing): `regenerate_thumbs --missing --size 800` after adding it.
"""

from django.conf import settings
from django.core.management.base import BaseCommand

from catalog.services import thumbnails


class Command(BaseCommand):
    help = "Make thumbnails and scan previews again (--missing: only those missing)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--missing", action="store_true", help="Only the missing ones (copy the old first)."
        )
        parser.add_argument(
            "--size",
            type=int,
            choices=[s for s in settings.THUMBNAIL_SIZES if s != max(settings.THUMBNAIL_SIZES)],
            help="Only this size, made from the largest thumbnail (no previews).",
        )

    def handle(self, *args, missing=False, size=None, **options):
        if size:
            counts = thumbnails.add_size(size, missing_only=missing, out=self.stdout.write)
            self.stdout.write(
                self.style.SUCCESS(
                    "Made from the {size} thumbnail: {made}. From the original: "
                    "{from_original}. Already there: {skipped}. Without source: {no_source}. "
                    "Failed: {failed}.".format(size=max(settings.THUMBNAIL_SIZES), **counts)
                )
            )
            return
        counts = thumbnails.regenerate(missing_only=missing, out=self.stdout.write)
        self.stdout.write(
            self.style.SUCCESS(
                "Copied from the old place: {copied}. Thumbnails made: {thumbs}. "
                "Previews made: {previews}. Without original: {no_original}. "
                "Failed: {failed}.".format(**counts)
            )
        )
