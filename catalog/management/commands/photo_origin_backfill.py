"""Fix each scan's origin from its file (fix-photo-origin-detection.md, 2): rules 1–5,
never over an origin set by hand. Run it first with --dry-run."""

import time

from django.core.management.base import BaseCommand

from catalog.services import photo_origin


class Command(BaseCommand):
    help = "Work out again how each scan came in (scan, mobile, single), from its file's EXIF."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Only report.")

    def handle(self, *args, **options):
        dry = options["dry_run"]
        started = time.monotonic()

        def progress(looked):
            elapsed = time.monotonic() - started
            self.stdout.write(f"… {looked} scans looked at ({elapsed:.0f} s)")
            self.stdout.flush()

        result = photo_origin.backfill(dry_run=dry, progress=progress)
        verb = "would change" if dry else "changed"
        self.stdout.write(f"Scans looked at: {result['looked']}")
        self.stdout.write(f"Scans that {verb}: {result['changed']}")
        self.stdout.write(f"From scan to single: {result['to_single']}")
        if result["missing"]:
            self.stdout.write(f"Originals not found (other rules only): {result['missing']}")
        if result["unreadable"]:
            self.stdout.write(
                f"Originals that could not be read (left as they were): {result['unreadable']}"
            )
        for name, count in result["cameras"]:
            self.stdout.write(f"  {name}: {count}")
        self.stdout.write(self.style.SUCCESS("Dry run: nothing saved." if dry else "Done."))
