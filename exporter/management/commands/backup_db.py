from django.core.management.base import BaseCommand, CommandError

from exporter.models import BackupRun
from exporter.services import remote_backup
from exporter.services.backup import backup_database


class Command(BaseCommand):
    help = (
        "Dump the PostgreSQL database to BACKUPS_DIR, prune old dumps and upload the new one "
        "to BACKUP_REMOTE (if set)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--remote-only",
            action="store_true",
            help="Upload the newest local dump to BACKUP_REMOTE without making a new one.",
        )

    def handle(self, *args, **options):
        if options["remote_only"]:
            if not remote_backup.enabled():
                raise CommandError(
                    "The off-site copy is off: set BACKUP_REMOTE and BACKUP_REMOTE_ENABLED=true."
                )
            run = remote_backup.upload_latest()
            if run is None:
                raise CommandError("There is no local dump to upload.")
        else:
            run = backup_database(BackupRun.Trigger.COMMAND)
        ok, message = remote_backup.run_summary(run)
        if run is not None:
            self.stdout.write(run.file_name)
        if not ok:
            raise CommandError(message)
        self.stdout.write(message)
