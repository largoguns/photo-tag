from django.core.management.base import BaseCommand

from catalog.models import Face, Photo
from scanner.services import embeddings, scene


class Command(BaseCommand):
    help = (
        "Compute missing face embeddings (identity suggestions) and photo scene fingerprints "
        "(event, year and location suggestions)."
    )

    def add_arguments(self, parser):
        parser.add_argument("--all", action="store_true", help="Recompute every fingerprint.")

    def handle(self, *args, **options):
        if options["all"]:
            Face.objects.update(embedding=None, landmarks=None, sharpness=None)
            Photo.objects.update(scene_embedding=None, print_features=None)
        faces = photos = 0
        while done := embeddings.compute_missing():
            faces += done
        while done := scene.compute_missing():
            photos += done
        self.stdout.write(f"computed={faces} scenes={photos}")
