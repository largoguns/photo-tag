"""Copy the archive back from Drive or from the copy on the disks, never deleting nor
overwriting (docs/spec/drive-storage.md, «Restaurar»), then check the files."""

from django.core.management.base import BaseCommand, CommandError

from exporter.services import remote_backup, storage_migrate


class Command(BaseCommand):
    help = "Restore what is missing from drive or local (rclone copy --ignore-existing)."

    def add_arguments(self, parser):
        parser.add_argument("--from", dest="source", required=True, choices=["drive", "local"])
        parser.add_argument(
            "--only", default="", help="Comma separated: photos,scans,backups,videos."
        )
        parser.add_argument("--dry-run", action="store_true", help="Show what would be copied.")

    def handle(self, *args, source, only, dry_run, **options):
        parts = [part.strip() for part in only.split(",") if part.strip()] or None
        try:
            _pairs, checked, problems = storage_migrate.restore(
                source, only=parts, dry_run=dry_run, out=self.stdout.write
            )
        except (storage_migrate.MigrationError, remote_backup.RcloneError) as exc:
            raise CommandError(str(exc)) from exc
        if dry_run:
            self.stdout.write(self.style.SUCCESS("Dry run: nothing was copied."))
            return
        for line in problems:
            self.stdout.write(line)
        if problems:
            raise CommandError(f"Restored, but {len(problems)} of {checked} files have problems.")
        self.stdout.write(self.style.SUCCESS(f"Restored. {checked} files checked: all fine."))
