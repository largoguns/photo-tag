"""The text AI's suggestions for the event types that exist (docs/spec/events.md,
«Sugerencias de la IA»). Run in the worker, which holds the key.

--english [--dry-run]: ask for and fill in the English name of the active types without
one (--dry-run only lists what it would put). --report: the three suggestions of every
active type beside what it has now, differences marked with «*»; nothing is changed.
Each type is one request counted in TEXT_AI_DAILY_MAX; at the maximum the command stops.
"""

from django.core.management.base import BaseCommand, CommandError

from catalog.models import EventType
from catalog.services import event_type_ai, text_ai

STOPS = ("limit", "budget", "paused")


class Command(BaseCommand):
    help = "Fill in the missing English names of event types, or report the AI's suggestions."

    def add_arguments(self, parser):
        group = parser.add_mutually_exclusive_group(required=True)
        group.add_argument(
            "--english", action="store_true", help="Fill in the empty English names."
        )
        group.add_argument(
            "--report", action="store_true", help="List the suggestions; change nothing."
        )
        parser.add_argument(
            "--dry-run", action="store_true", help="With --english: only list what it would put."
        )

    def handle(self, *args, **options):
        from scanner.services import text_ai as engines

        engine = engines.get_engine()
        if engine is None:
            raise CommandError("The text AI is not configured (TEXT_AI_ENGINE).")
        types = EventType.objects.filter(active=True, is_provisional=False).order_by(
            "order", "name"
        )
        if options["english"]:
            types = types.filter(name_en="")
        types = list(types)
        tags = event_type_ai.available_tags()
        row = text_ai.status_row()
        for index, event_type in enumerate(types):
            try:
                result = event_type_ai.suggest(engine, event_type.name, tags, row)
            except text_ai.Stop as stop:
                if stop.reason in STOPS:
                    left = len(types) - index
                    self.stdout.write(
                        f"Stopped ({stop.reason}): {left} event types left; try again tomorrow."
                    )
                    return
                self.stdout.write(f"{event_type.name}: no answer ({stop.reason}).")
                continue
            except event_type_ai.Invalid:
                self.stdout.write(f"{event_type.name}: no valid answer.")
                continue
            if options["english"]:
                self.english(event_type, result, options["dry_run"])
            else:
                self.report(event_type, result)

    def english(self, event_type, result, dry_run):
        if dry_run:
            self.stdout.write(f"{event_type.name} → {result['name_en']}")
            return
        put = event_type_ai.apply_name_en(event_type, result["name_en"])
        state = "" if put else " (already had one; left as it was)"
        self.stdout.write(f"{event_type.name} → {result['name_en']}{state}")

    def report(self, event_type, result):
        subjects = dict(EventType.Subjects.choices)
        tags_now = ", ".join(link.tag.name for link in event_type.music_links.select_related("tag"))
        tags_new = ", ".join(result["music_tags"])
        pairs = [
            ("English", event_type.name_en, result["name_en"]),
            ("Music", tags_now, tags_new),
            (
                "Protagonists",
                str(subjects.get(event_type.subjects, "")),
                str(subjects.get(result["subjects"], "")),
            ),
        ]
        self.stdout.write(event_type.name)
        for label, now, proposed in pairs:
            mark = "*" if now != proposed else " "
            self.stdout.write(f"  {mark} {label}: {now or '—'} → {proposed or '—'}")
