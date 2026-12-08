"""Make the thumbnails and the scan previews again from the originals.

They live on the local SSD (THUMBS_DIR, PREVIEWS_DIR; docs/spec/drive-storage.md): after
moving them, after a migration or after restoring, `--missing` makes only what is not
there (copying first what is still in the old place inside the photos folder). Run it in
the worker: the web container cannot write them.
"""

from django.core.management.base import BaseCommand

from catalog.services import thumbnails


class Command(BaseCommand):
    help = "Make thumbnails and scan previews again (--missing: only those missing)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--missing", action="store_true", help="Only the missing ones (copy the old first)."
        )

    def handle(self, *args, missing=False, **options):
        counts = thumbnails.regenerate(missing_only=missing, out=self.stdout.write)
        self.stdout.write(
            self.style.SUCCESS(
                "Copied from the old place: {copied}. Thumbnails made: {thumbs}. "
                "Previews made: {previews}. Without original: {no_original}. "
                "Failed: {failed}.".format(**counts)
            )
        )
