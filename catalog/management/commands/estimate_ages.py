"""Estimate the apparent age of the faces with an accepted person whose birth is known
(docs/spec/life-dates.md), for what already exists. Needs the age model."""

from django.core.management.base import BaseCommand

from catalog.services import apparent_age


class Command(BaseCommand):
    help = "Estimate apparent ages of faces (life dates); needs AGE_MODEL_PATH."

    def handle(self, *args, **options):
        if apparent_age.model() is None:
            self.stdout.write("No age model (AGE_MODEL_PATH) or LIFE_DATES_AGE_MODEL=false.")
            return
        total = 0
        while done := apparent_age.estimate_faces(limit=200):
            total += done
            self.stdout.write(f"{total} faces estimated…")
        self.stdout.write(self.style.SUCCESS(f"Done: {total} faces."))
