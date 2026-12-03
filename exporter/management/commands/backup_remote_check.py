from django.core.management.base import BaseCommand, CommandError

from exporter.services import remote_backup


class Command(BaseCommand):
    help = (
        "Check the BACKUP_REMOTE configuration: write, read and delete a test file and count "
        "the copies there. Touches no copy."
    )

    def handle(self, *args, **options):
        ok, message = remote_backup.check_connection()
        if not ok:
            raise CommandError(message)
        self.stdout.write(message)
