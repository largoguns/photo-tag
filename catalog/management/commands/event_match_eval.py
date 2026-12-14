"""Evaluate the event matching signals (docs/spec/event-matching.md, 1.3) and write the
report with the phase 2 gate. Run in the worker, where the photos are."""

from pathlib import Path

from django.core.management.base import BaseCommand

from catalog.services import event_match_eval


class Command(BaseCommand):
    help = "Measure each event matching signal and their combinations; ends with the gate."

    def add_arguments(self, parser):
        parser.add_argument("--sample", type=int, default=400, help="Photos sampled.")
        parser.add_argument("--report", help="Write the Markdown report here.")
        parser.add_argument("--no-geo", action="store_true", help="Skip ORB + RANSAC (faster).")

    def handle(self, *args, **options):
        result, _data = event_match_eval.evaluate(
            sample=options["sample"], with_geo=not options["no_geo"]
        )
        text = event_match_eval.report(result)
        if options["report"]:
            Path(options["report"]).write_text(text, encoding="utf-8")
            self.stdout.write(self.style.SUCCESS(f"Report written to {options['report']}"))
        else:
            self.stdout.write(text)
        verdict = "go to phase 2" if result.gate.get("go") else "stay with today's signals"
        self.stdout.write(f"Gate: {verdict}")
