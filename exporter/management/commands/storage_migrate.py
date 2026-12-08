"""Upload the archive to Google Drive, check it and create the marker of the mount
(docs/spec/drive-storage.md, «Migración»). Run it in the worker with STORAGE_ENABLED still
off; it can be repeated."""

from django.core.management.base import BaseCommand, CommandError

from exporter.services import remote_backup, storage_migrate


class Command(BaseCommand):
    help = "Upload photos and scans to the encrypted archive, cryptcheck, create the marker."

    def handle(self, *args, **options):
        try:
            storage_migrate.migrate(out=self.stdout.write)
        except (storage_migrate.MigrationError, remote_backup.RcloneError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            self.style.SUCCESS(
                "Migration done. Next: STORAGE_ENABLED=true and redeploy (docs/deployment.md, 9.2)."
            )
        )
