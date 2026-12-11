"""Fill again the corners of photos filled by an older detection
(docs/spec/rounded-corners.md): same crop, versions kept."""

from django.core.management.base import BaseCommand, CommandError

from scanner.services import corner_jobs, corners


class Command(BaseCommand):
    help = (
        "Fill again, with the current detection and LaMa, the rounded corners of photos "
        f"filled before version {corners.VERSION}. The crop does not change and versions "
        "(colorized, restored) are kept with their old corners."
    )

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Only count.")
        parser.add_argument("--photo", type=int, help="Only this photo.")
        parser.add_argument("--limit", type=int, help="At most this many photos.")

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        if not dry_run and not corners.lama_available():
            raise CommandError("LaMa is not available: nothing would be filled.")
        result = corner_jobs.refill_old(
            dry_run=dry_run, photo_id=options["photo"], limit=options["limit"]
        )
        self.stdout.write(f"Photos with older corners: {result.candidates}")
        if result.with_versions:
            ids = ", ".join(str(pk) for pk in result.with_versions)
            self.stdout.write(
                self.style.WARNING(
                    f"{len(result.with_versions)} have versions that keep their old corners "
                    f"(make them again to update them): {ids}"
                )
            )
        if dry_run:
            return
        self.stdout.write(self.style.SUCCESS(f"Filled again: {result.done}"))
        if result.skipped:
            ids = ", ".join(str(pk) for pk in result.skipped)
            self.stdout.write(
                self.style.WARNING(f"Not saved (failed, large or crop changed): {ids}")
            )
