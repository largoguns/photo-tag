"""Diagnosis sheet of a photo's rounded corners (docs/spec/rounded-corners.md)."""

from django.core.management.base import BaseCommand, CommandError

from catalog.models import Photo
from scanner.services import corner_debug, recrop


class Command(BaseCommand):
    help = (
        "Write a sheet with each corner of a photo: the crop without filling, the mask with "
        "the fitted arc, and the result of filling it now. By default in the local volume, "
        "where Administración → Recuperar bordes shows it."
    )

    def add_arguments(self, parser):
        parser.add_argument("photo_id", type=int)
        parser.add_argument("path", nargs="?", help="Where to write the JPEG.")

    def handle(self, *args, **options):
        photo = Photo.objects.filter(pk=options["photo_id"]).select_related("scan").first()
        if photo is None:
            raise CommandError("No such photo.")
        if not photo.crop_rect or not recrop.corners_apply(photo):
            raise CommandError("The corners are only looked for in rectangular crops of scans.")
        path, summary = corner_debug.write(photo, options["path"])
        self.stdout.write(f"filled_with: {summary['filled_with'] or '-'}")
        for corner, fit in summary["corners"].items():
            if fit["radius"]:
                self.stdout.write(f"{corner}: r={fit['radius']:.0f} score={fit['score']:.1f}")
            else:
                self.stdout.write(f"{corner}: no arc")
        self.stdout.write(self.style.SUCCESS(f"Written {path}"))
