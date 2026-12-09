"""Compare before launching a batch (docs/spec/ai-editing-gemini.md): a few photos sent to
each configured model of Google's AI, at the normal price and within the budget. A
restoration keeps the result of each mode («Fiel», «Reconstruir») from the same answer.
The results go to Administration → «IA de pago» → «Pruebas», not to versions."""

from django.core.management.base import BaseCommand, CommandError

from catalog.services import ai_edit_jobs
from catalog.services.colorize_jobs import ColorizeError
from scanner.services.ai_edit import base


class Command(BaseCommand):
    help = "Send up to 10 photos to each configured model of Google's AI to compare."

    def add_arguments(self, parser):
        parser.add_argument("--photos", required=True, help="Photo numbers: 12,34,56")
        parser.add_argument("--operation", default="restore", choices=base.OPERATIONS)
        parser.add_argument("--model", action="append", help="Only this model (repeatable)")
        parser.add_argument(
            "--detail",
            default="both",
            choices=("both", *base.DETAILS),
            help="Restore modes kept from each answer (no extra cost): faithful, rebuild or both",
        )

    def handle(self, *args, **options):
        try:
            ids = [int(part) for part in options["photos"].split(",") if part.strip()]
        except ValueError:
            raise CommandError("--photos takes numbers separated by commas") from None
        try:
            trials = ai_edit_jobs.run_trial(
                ids, options["operation"], options["model"], options["detail"]
            )
        except ColorizeError as exc:
            raise CommandError(str(exc)) from None
        for trial in trials:
            if trial.error:
                outcome = trial.error
            elif trial.cost is not None:
                outcome = f"{trial.cost:.3f} USD"
            else:
                outcome = "ok"
            mode = (trial.options or {}).get("mode_detail")
            label = f" · {mode}" if mode else ""
            self.stdout.write(f"photo {trial.photo_id} · {trial.model}{label} · {outcome}")
        self.stdout.write(f"{len(trials)} trials: Administración → IA de pago → Pruebas")
