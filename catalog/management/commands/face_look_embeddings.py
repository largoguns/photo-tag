"""Compute the faces' «look» fingerprints that are missing (photo-date-estimate.md, 2): the
backfill of what already exists. Needs the DINOv2 model (DINO_MODEL_PATH)."""

from django.core.management.base import BaseCommand, CommandError

from catalog.services import face_look


class Command(BaseCommand):
    help = "Compute missing face look embeddings (date estimate); needs DINO_MODEL_PATH."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=500, help="Faces at most (default 500).")

    def handle(self, *args, **options):
        if not face_look.available():
            raise CommandError(f"Missing model {face_look.settings.DINO_MODEL_PATH}")
        waiting = face_look.candidates().count()
        done = face_look.compute_missing(limit=options["limit"])
        self.stdout.write(self.style.SUCCESS(f"Done: {done} faces ({waiting} were waiting)."))
