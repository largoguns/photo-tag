"""Download random files and the newest dump straight from Drive (without the mount) and
compare them with the copy at home (docs/spec/drive-storage.md). The worker runs it once
a month; the result shows in Administration."""

from django.core.management.base import BaseCommand, CommandError

from exporter.services import storage_checks


class Command(BaseCommand):
    help = "Restore test: files and the newest dump from Drive compared with the copy at home."

    def add_arguments(self, parser):
        parser.add_argument("--sample", type=int, default=storage_checks.SAMPLE)

    def handle(self, *args, sample, **options):
        run = storage_checks.restore_test(sample=sample)
        for line in run.details:
            self.stdout.write(line)
        summary = f"Checked: {run.checked}. Differences: {run.differences}."
        if not run.ok:
            raise CommandError(f"Restore test failed. {summary} {run.error}".strip())
        self.stdout.write(self.style.SUCCESS(f"Restore test passed. {summary}"))
