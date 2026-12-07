"""Count the photos and variants with a thumbnail missing; with --fix, make them again.

Run it in the worker: the web container mounts the photos read-only.
"""

from django.core.management.base import BaseCommand

from catalog.services import thumbnails


class Command(BaseCommand):
    help = "Count photos and variants without some thumbnail; --fix makes them again."

    def add_arguments(self, parser):
        parser.add_argument("--fix", action="store_true", help="Make the missing thumbnails.")

    def handle(self, *args, fix=False, **options):
        photos, variants = thumbnails.check(fix=fix)
        verb = "made again" if fix else "queued for the worker"
        self.stdout.write(
            self.style.SUCCESS(
                f"Photos without some thumbnail: {photos}. Variants: {variants} ({verb})."
            )
        )
