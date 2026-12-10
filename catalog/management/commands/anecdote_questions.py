"""Game questions for the anecdotes (docs/spec/anecdote-voice-and-question.md): the ones
without a question go to `pending` and the worker asks the text engine for them.
--redo-ai does the same with the AI's questions made with older instructions (never the
author's). --titles does it for the titles (story mode, docs/spec/anecdotes.md) and --moods
for the tones (docs/spec/anecdote-videos.md, 3.5). --dry-run only says how many and about
how much."""

from django.core.management.base import BaseCommand

from catalog.services import anecdote_mood, anecdote_question, anecdote_title
from catalog.services.ai_edit_jobs import money


class Command(BaseCommand):
    help = "Queue a game question for the anecdotes without one (--redo-ai: old AI ones)."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Only count; spend nothing.")
        parser.add_argument("--limit", type=int, default=None, help="At most N anecdotes.")
        parser.add_argument(
            "--redo-ai",
            action="store_true",
            help="Redo the AI's questions made with older instructions.",
        )
        parser.add_argument(
            "--titles", action="store_true", help="Queue a title for the anecdotes without one."
        )
        parser.add_argument(
            "--moods", action="store_true", help="Queue a tone for the anecdotes without one."
        )

    def handle(self, *args, **options):
        if options["titles"]:
            return self.titles(options)
        if options["moods"]:
            return self.moods(options)
        source = anecdote_question.outdated() if options["redo_ai"] else anecdote_question.missing()
        what = "with an old AI question" if options["redo_ai"] else "without a question"
        rows = source.order_by("pk").prefetch_related("protagonists")
        if options["limit"]:
            rows = rows[: options["limit"]]
        rows = list(rows)
        if options["dry_run"]:
            cost = anecdote_question.estimated_cost(rows)
            self.stdout.write(
                f"{len(rows)} anecdotes {what}; about {money(cost)} ({cost:.6f} USD) once each."
            )
            return
        count = anecdote_question.queue_missing(options["limit"], rows=source)
        self.stdout.write(f"{count} anecdotes queued; the worker asks for their questions.")

    def titles(self, options):
        source = anecdote_title.missing()
        count = source.count() if not options["limit"] else min(source.count(), options["limit"])
        if options["dry_run"]:
            self.stdout.write(f"{count} anecdotes without a title.")
            return
        count = anecdote_title.queue_missing(options["limit"], rows=source)
        self.stdout.write(f"{count} anecdotes queued; the worker asks for their titles.")

    def moods(self, options):
        source = anecdote_mood.missing()
        count = source.count() if not options["limit"] else min(source.count(), options["limit"])
        if options["dry_run"]:
            self.stdout.write(f"{count} anecdotes without a tone.")
            return
        count = anecdote_mood.queue_missing(options["limit"], rows=source)
        self.stdout.write(f"{count} anecdotes queued; the worker asks for their tones.")
