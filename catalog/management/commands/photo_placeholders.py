"""Make the colour and tiny preview shown while each photo loads (docs/spec/ui.md).

Run it in the worker, which reads the thumbnails: `photo_placeholders --missing --limit 500`
also runs every night.
"""

from django.core.management.base import BaseCommand

from catalog.services import placeholders


class Command(BaseCommand):
    help = "Compute the placeholder colour and preview of the photos."

    def add_arguments(self, parser):
        parser.add_argument(
            "--missing", action="store_true", help="Only photos without a placeholder."
        )
        parser.add_argument("--limit", type=int, default=None, help="At most this many photos.")

    def handle(self, *args, missing=False, limit=None, **options):
        made = placeholders.backfill(missing=missing, limit=limit)
        self.stdout.write(self.style.SUCCESS(f"Placeholders made: {made}."))
