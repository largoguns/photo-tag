"""Recompute the audio (beeps and music) of the anecdote videos that exist and put it in
their MP4 without encoding the image again (docs/spec/anecdote-videos.md, 4).

    python manage.py anecdote_video_remix --dry-run      # what would change
    python manage.py anecdote_video_remix [--anecdote ID] [--yes]

It replaces the current video file, so it asks for confirmation unless --yes.
"""

import tempfile

from django.core.management.base import BaseCommand, CommandError
from django.utils import translation

from videos.services import anecdote_remix


class Command(BaseCommand):
    help = "Recompute the beeps and music of existing anecdote videos, keeping the image."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Only list what changes.")
        parser.add_argument("--anecdote", type=int, help="Only this anecdote.")
        parser.add_argument("--yes", action="store_true", help="Do not ask for confirmation.")

    def handle(self, *args, **options):
        from django.conf import settings

        with translation.override(settings.LANGUAGE_CODE):
            self._handle(options)

    def _handle(self, options):
        found = anecdote_remix.candidates(options["anecdote"])
        if not found:
            raise CommandError("No anecdote video to remix.")
        for anecdote in found:
            row = anecdote_remix.describe(anecdote)
            self.stdout.write(
                f"anecdote {anecdote.pk} · job {row.job.pk} · beeps {row.before:.1f} s → "
                f"{row.after:.1f} s · song: {row.song or '(none: an automatic one is tried)'}"
            )
        if options["dry_run"]:
            return
        if not options["yes"]:
            answer = input(f"Se sustituirá el audio de {len(found)} vídeos. ¿Seguir? [s/N] ")
            if answer.strip().lower() not in ("s", "si", "sí", "y", "yes"):
                self.stdout.write("Nothing changed.")
                return
        done = 0
        for anecdote in found:
            try:
                with tempfile.TemporaryDirectory(prefix="phototag-remix-") as workdir:
                    job = anecdote_remix.remix(anecdote, workdir)
            except Exception as exc:  # one bad video must not stop the rest
                self.stderr.write(f"anecdote {anecdote.pk}: {exc}")
                continue
            done += 1
            notice = f" ({job.notice})" if job.notice else ""
            self.stdout.write(f"anecdote {anecdote.pk}: remixed{notice}")
        self.stdout.write(f"done: {done} of {len(found)} videos remixed")
