"""Work out again which version each photo shows (docs/spec/display.md).

Not needed day to day: every service that changes a version keeps it. For repairs, e.g.
after restoring a backup or touching the versions by hand."""

from django.core.management.base import BaseCommand
from django.db.models import Q

from catalog.models import Photo
from catalog.services import display


class Command(BaseCommand):
    help = "Work out again the version (colour, restored, original) each photo shows."

    def add_arguments(self, parser):
        parser.add_argument(
            "--all",
            action="store_true",
            help="Every photo; by default only those with versions or marked as having one.",
        )

    def handle(self, *args, all=False, **options):
        photos = Photo.objects.order_by("pk")
        if not all:
            photos = photos.filter(
                Q(variants__isnull=False)
                | ~Q(display_kind=display.ORIGINAL)
                | Q(display_variant__isnull=False)
            ).distinct()
        changed = display.refresh_all(photos)
        self.stdout.write(self.style.SUCCESS(f"Photos changed: {changed}."))
