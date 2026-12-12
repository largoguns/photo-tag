"""Deduce the sex of the persons from the treatment and the first name (people.md, «Sexo»).

Without --apply it only reports. With --apply it saves what the local rule deduces and,
if PERSON_SEX_AI=gemini, asks Gemini about the first names still undecided: its answers
are saved as suggestions for Administración → Limpiar personas → «Sin sexo». A sex set by
hand is never touched. Run it once on the NAS after deploying (`docker compose exec
worker python manage.py person_sex_guess --apply`).
"""

from django.core.management.base import BaseCommand

from catalog.services import person_sex


class Command(BaseCommand):
    help = "Deduce the sex of the persons from the treatment and the first name."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Save (default: report).")

    def handle(self, *args, apply=False, **options):
        engine = person_sex.ai_engine()  # a wrong PERSON_SEX_AI stops here, before anything
        result = person_sex.run(apply=apply)
        sources, undecided = result["sources"], result["undecided"]
        verb = "Deduced" if apply else "Would deduce"
        self.stdout.write(
            f"{verb}: {sources['honorific']} by the treatment, {sources['names']} by the name."
        )
        self.stdout.write(f"Undecided: {len(undecided)}")
        for person in undecided:
            self.stdout.write(f"  {person.pk}\t{person.shown_name}")
        if engine is None:
            return
        if apply:
            saved = person_sex.ai_suggest(undecided)
            self.stdout.write(f"AI suggestions to review: {saved}")
        else:
            self.stdout.write("With --apply, Gemini is asked about the undecided first names.")
