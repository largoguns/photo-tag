"""DINOv2 fingerprints for event matching (docs/spec/event-matching.md, 1.1): scene,
background without people and clothes. The worker computes them for new photos and at
night; this command does it by hand and says how long each photo takes."""

from django.core.management.base import BaseCommand, CommandError

from catalog.models import Photo
from scanner.services import scene_v2


class Command(BaseCommand):
    help = "Compute the DINOv2 scene, background and clothing fingerprints."

    def add_arguments(self, parser):
        parser.add_argument("--missing", action="store_true", help="Photos without them.")
        parser.add_argument("--photo", type=int, help="Only this photo (computed again).")
        parser.add_argument("--limit", type=int, default=2000, help="At most this many.")

    def handle(self, *args, **options):
        if not scene_v2.available():
            raise CommandError(f"Missing model {scene_v2.settings.DINO_MODEL_PATH}")
        if options["photo"]:
            photo = Photo.objects.filter(pk=options["photo"]).first()
            if photo is None:
                raise CommandError("No such photo")
            done = scene_v2.fingerprint(photo)
            self.stdout.write(f"Photo {photo.pk}: {'done' if done else 'failed'}")
            return
        if not options["missing"]:
            raise CommandError("Use --missing or --photo ID")
        waiting = scene_v2.missing().count()
        done, per_photo = scene_v2.compute_missing(limit=options["limit"])
        self.stdout.write(f"Without fingerprints: {waiting}")
        self.stdout.write(
            self.style.SUCCESS(f"Computed: {done} ({per_photo:.2f} s per photo, faces included)")
        )
