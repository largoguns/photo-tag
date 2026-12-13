"""Make again the videos left without music because the song could not be downloaded
(docs/spec/videos.md, 10.5).

    python manage.py video_music_redo --dry-run                 # what would be redone
    python manage.py video_music_redo [--ids 52 53] [--since 2026-12-10]

Automatic and manual videos are queued again with the same options and photos and
replace their file; an anecdote's video only gets its audio remixed.
"""

import datetime

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import translation

from videos.services import music_redo


def _date(value):
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        raise CommandError(f"Invalid date: {value} (YYYY-MM-DD)") from None


class Command(BaseCommand):
    help = "Queue again the done videos left without music by a failed song download."

    def add_arguments(self, parser):
        parser.add_argument("--ids", type=int, nargs="+", help="Only these video jobs.")
        parser.add_argument("--since", type=_date, help="Only videos finished from this day.")
        parser.add_argument("--dry-run", action="store_true", help="Only list what is redone.")

    def handle(self, *args, **options):
        with translation.override(settings.LANGUAGE_CODE):
            self._handle(options)

    def _handle(self, options):
        found = music_redo.candidates(options["ids"], options["since"])
        if not found:
            self.stdout.write("No video without music to redo.")
            return
        for job in found:
            how = "remix audio" if music_redo.remixable(job) else "queue again"
            if options["dry_run"]:
                self.stdout.write(f"job {job.pk} · {job.origin} · {job.title}: would {how}")
                continue
            try:
                result = music_redo.redo(job)
            except Exception as exc:  # one bad video must not stop the rest
                self.stderr.write(f"job {job.pk} · {job.title}: {exc}")
                continue
            self.stdout.write(f"job {job.pk} · {job.origin} · {job.title}: {result}")
