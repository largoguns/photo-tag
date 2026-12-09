"""Game questions for the anecdotes written before them (docs/spec/
anecdote-voice-and-question.md): they go to `pending` and the worker asks Google's AI for
them within the budget. --dry-run only says how many and about how much."""

from django.core.management.base import BaseCommand

from catalog.services import anecdote_question
from catalog.services.ai_edit_jobs import money


class Command(BaseCommand):
    help = "Queue a game question for the anecdotes without one (--dry-run: count and cost)."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Only count; spend nothing.")
        parser.add_argument("--limit", type=int, default=None, help="At most N anecdotes.")

    def handle(self, *args, **options):
        rows = anecdote_question.missing().order_by("pk").prefetch_related("protagonists")
        if options["limit"]:
            rows = rows[: options["limit"]]
        rows = list(rows)
        if options["dry_run"]:
            cost = anecdote_question.estimated_cost(rows)
            self.stdout.write(
                f"{len(rows)} anecdotes without a question; about {money(cost)} "
                f"({cost:.6f} USD) once each."
            )
            return
        count = anecdote_question.queue_missing(options["limit"])
        self.stdout.write(f"{count} anecdotes queued; the worker asks for their questions.")
