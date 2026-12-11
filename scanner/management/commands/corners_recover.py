"""Photos cropped inwards whose whole print can be recovered from their scan, with the
corners filled (docs/spec/rounded-corners.md, 5). Run in the worker, which has the scans
and LaMa. --scan looks at the scans with the lid and leaves a proposal (with a preview)
for each photo whose whole print is larger and has rounded corners; they are applied or
discarded in Administración → Imagen e IA → «Recuperar bordes». --limit: at most N scans.
"""

from django.core.management.base import BaseCommand, CommandError

from scanner.services import corner_jobs


class Command(BaseCommand):
    help = "Propose recovering the borders of photos cropped inwards (rounded corners)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--scan", action="store_true", help="Look at the scans and leave proposals."
        )
        parser.add_argument("--limit", type=int, default=None, help="At most N scans.")

    def handle(self, *args, **options):
        if not options["scan"]:
            raise CommandError("Use --scan to look for photos to recover.")
        looked, made = corner_jobs.find_candidates(options["limit"])
        self.stdout.write(
            f"{looked} scans looked at; {made} proposals in Administración → «Recuperar bordes»."
        )
