"""Delete the automatic videos made again and again from the same source with nothing new
(docs/spec/videos.md, 9): in each group with the same fingerprint, the most recent stays.

    python manage.py video_auto_dedupe --dry-run   # the groups and the space freed
    python manage.py video_auto_dedupe [--yes]

Manual and anecdote videos are never touched. The files go through FileCleanup (the
worker removes them), as when an automatic video is replaced. Asks unless --yes.
"""

from django.core.management.base import BaseCommand
from django.template.defaultfilters import filesizeformat

from videos.models import VideoJob
from videos.services import auto


class Command(BaseCommand):
    help = "Delete repeated automatic videos (same source, same fingerprint)."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Only list them.")
        parser.add_argument("--yes", action="store_true", help="Do not ask for confirmation.")

    def handle(self, *args, **options):
        groups = auto.duplicates()
        repeated = [job for _kept, jobs in groups for job in jobs]
        size = sum(job.video_size or 0 for job in repeated)
        for kept, jobs in groups:
            self.stdout.write(
                f"{kept.title} · keeps job {kept.pk} · deletes "
                + ", ".join(str(job.pk) for job in jobs)
            )
        if not repeated:
            self.stdout.write("No repeated automatic videos.")
            return
        summary = f"{len(repeated)} repeated automatic videos ({filesizeformat(size)})"
        if options["dry_run"]:
            self.stdout.write(f"{summary} would be deleted.")
            return
        if not options["yes"]:
            answer = input(
                f"Se borrarán {len(repeated)} vídeos automáticos repetidos "
                f"({filesizeformat(size)}). ¿Seguir? [s/N] "
            )
            if answer.strip().lower() not in ("s", "si", "sí", "y", "yes"):
                self.stdout.write("Nothing deleted.")
                return
        deleted = VideoJob.objects.filter(pk__in=[job.pk for job in repeated]).delete()[0]
        self.stdout.write(f"{summary} deleted ({deleted} rows).")
