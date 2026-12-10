"""Queue «Rehacer el vídeo» in the current style for every anecdote whose video has another
one (docs/spec/anecdotes.md, story mode; anecdote-videos.md, 4).

    python manage.py anecdote_videos_restyle --dry-run   # which ones
    python manage.py anecdote_videos_restyle [--yes]

The new videos keep the format and the song and go as automatic jobs (behind the manual
ones); each current video stays until its new one is done. It asks for confirmation
unless --yes.
"""

from django.core.management.base import BaseCommand
from django.utils import translation

from videos.services import anecdote_jobs, anecdote_video, queue


class Command(BaseCommand):
    help = "Remake the anecdote videos made in another style than the current mode's."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Only list them.")
        parser.add_argument("--yes", action="store_true", help="Do not ask for confirmation.")

    def handle(self, *args, **options):
        from django.conf import settings

        with translation.override(settings.LANGUAGE_CODE):
            self._handle(options)

    def _handle(self, options):
        style = anecdote_video.default_style()
        found = anecdote_jobs.restyle_rows()
        for anecdote in found:
            video = anecdote.video
            self.stdout.write(
                f"anecdote {anecdote.pk} · job {video.pk} · "
                f"{anecdote_video.style_of(video.options)} → {style}"
            )
        if not found:
            self.stdout.write(f"Every anecdote video is already in the {style} style.")
            return
        if options["dry_run"]:
            return
        if not options["yes"]:
            answer = input(
                f"Se rehará el vídeo de {len(found)} anécdotas y se sustituirá el actual "
                "cuando el nuevo esté listo. ¿Seguir? [s/N] "
            )
            if answer.strip().lower() not in ("s", "si", "sí", "y", "yes"):
                self.stdout.write("Nothing changed.")
                return
        queued = 0
        for anecdote in found:
            try:
                job = anecdote_jobs.restyle(anecdote)
            except (queue.VideoQueueError, anecdote_jobs.AlreadyHasVideo) as exc:
                self.stderr.write(f"anecdote {anecdote.pk}: {exc}")
                continue
            queued += 1
            self.stdout.write(f"anecdote {anecdote.pk}: queued job {job.pk}")
        self.stdout.write(f"done: {queued} of {len(found)} videos queued")
