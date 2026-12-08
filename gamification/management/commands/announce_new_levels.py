"""One-off notice of the levels up to 21 (docs/spec/gamification.md): whoever is above the
7th with the new thresholds gets one push and one celebration with their level. It also runs
in a data migration; a second run sends nothing."""

from django.core.management.base import BaseCommand

from gamification.services import celebrations


class Command(BaseCommand):
    help = "Tell collaborators above level 7 which of the new levels they are at (once)."

    def handle(self, *args, **options):
        count = celebrations.announce_new_levels()
        self.stdout.write(f"{count} collaborators told about the new levels")
