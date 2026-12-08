"""Copy the archive, the database dumps and the videos to the USB disks now
(docs/spec/drive-storage.md). The worker does it every night at LOCAL_COPY_HOUR."""

from django.core.management.base import BaseCommand, CommandError

from exporter.services import local_copy


class Command(BaseCommand):
    help = "Copy the archive, dumps and videos to HOST_LOCAL_COPY_DIR (rsync, in clear)."

    def handle(self, *args, **options):
        ok, message = local_copy.summary_text(local_copy.run())
        if not ok:
            raise CommandError(message)
        self.stdout.write(self.style.SUCCESS(message))
