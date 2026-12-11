"""Eye strips of the eye games (docs/spec/quiz-eyes.md, 1): cut those missing (as the
worker does each night). --all cuts every strip again; --limit: at most N faces."""

from django.core.management.base import BaseCommand

from scanner.services import eye_crops


class Command(BaseCommand):
    help = "Cut the eye strips of the identified faces for the eye games."

    def add_arguments(self, parser):
        parser.add_argument("--all", action="store_true", help="Cut every strip again.")
        parser.add_argument("--limit", type=int, default=None, help="At most N faces.")

    def handle(self, *args, **options):
        looked, usable = eye_crops.run(limit=options["limit"], redo_all=options["all"])
        self.stdout.write(f"{looked} faces looked at; {usable} usable eye strips.")
