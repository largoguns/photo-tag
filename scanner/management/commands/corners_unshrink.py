"""Give back the whole box to photos shrunk by the old «Recortar»
(fix-recrop-corner-shrink.md, 5): queued again in «Dejar» mode with their full rectangle."""

import datetime

from django.core.management.base import BaseCommand, CommandError

from scanner.services import corner_jobs


class Command(BaseCommand):
    help = (
        "Queue again, with the rectangle they had before shrinking and the corners left as "
        "they are, the photos whose crop «Recortar» made smaller."
    )

    def add_arguments(self, parser):
        parser.add_argument("--since", help="Only photos changed from this date (YYYY-MM-DD).")
        parser.add_argument("--dry-run", action="store_true", help="Only list them.")

    def handle(self, *args, **options):
        since = None
        if options["since"]:
            try:
                since = datetime.date.fromisoformat(options["since"])
            except ValueError as error:
                raise CommandError("--since must be YYYY-MM-DD") from error
        done = corner_jobs.unshrink(since=since, dry_run=options["dry_run"])
        verb = "would be queued" if options["dry_run"] else "queued"
        for pk, rect in done:
            self.stdout.write(f"photo {pk}: {verb} with {rect['w']:.0f}×{rect['h']:.0f} px")
        self.stdout.write(self.style.SUCCESS(f"Photos {verb}: {len(done)}"))
