"""Every photo, scan, version, story and video of the database has its file and it can be
read (docs/spec/drive-storage.md). After the migration, a restore or as a diagnosis."""

from django.core.management.base import BaseCommand, CommandError

from exporter.services import storage_checks


class Command(BaseCommand):
    help = "Check that the files of the database exist and can be read (--deep: decoded)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--deep", action="store_true", help="Read whole files and decode the images."
        )

    def handle(self, *args, deep=False, **options):
        checked, problems = storage_checks.check_files(deep=deep, out=self.stdout.write)
        for line in problems:
            self.stdout.write(line)
        if problems:
            raise CommandError(f"{len(problems)} problems in {checked} files.")
        self.stdout.write(self.style.SUCCESS(f"{checked} files checked: all fine."))
