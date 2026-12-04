"""Measure the colorize engines on this machine (docs/spec/colorize-engines.md).

Each engine runs once on a 2000 × 1500 test image in a process of its own (`--child`), so
only that engine counts; its time and peak memory decide whether users are offered it.
"""

import json

from django.core.management.base import BaseCommand, CommandError

from catalog.services import colorize_engines
from scanner.services import colorize


class Command(BaseCommand):
    help = (
        "Measure how long each available colorize engine takes and how much memory it uses, "
        "and store it (Administración → Coloreado y restauración)."
    )

    def add_arguments(self, parser):
        parser.add_argument("--engine", help="Only this engine.")
        parser.add_argument(
            "--pending", action="store_true", help="Only engines not measured for their model."
        )
        parser.add_argument("--child", action="store_true", help=SUPPRESS_HELP)

    def handle(self, *args, **options):
        name = options["engine"]
        if name and name not in colorize.ENGINES:
            raise CommandError(f"Unknown engine: {name}")
        if options["child"]:
            seconds, memory = colorize_engines.measure_here(name)
            self.stdout.write(json.dumps({"seconds": seconds, "memory_mb": memory}))
            return
        if name:
            names = [name]
        elif options["pending"]:
            names = colorize_engines.pending()
        else:
            names = [n for n in colorize.ENGINES if colorize.ENGINES[n].available()]
        for engine in names:
            benchmark = colorize_engines.measure(engine)
            if benchmark.error:
                self.stdout.write(f"{engine}: error {benchmark.error}")
            else:
                self.stdout.write(
                    f"{engine}: {benchmark.seconds} s, {benchmark.memory_mb} MB"
                    + ("" if colorize_engines.within_limits(benchmark) else " (over the limits)")
                )


SUPPRESS_HELP = "==SUPPRESS=="
