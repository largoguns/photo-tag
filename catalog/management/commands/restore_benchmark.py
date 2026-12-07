"""Measure the steps of the AI restoration on this machine (docs/spec/restore-ai.md).

Each step runs once on a 2000 × 1500 test image in a process of its own (`--child`), so
only that model counts; its time and peak memory decide whether the step is offered.
"""

import json

from django.core.management.base import BaseCommand, CommandError

from catalog.services import restore_ai_steps
from scanner.services import restore_ai

SUPPRESS_HELP = "==SUPPRESS=="


class Command(BaseCommand):
    help = (
        "Measure how long each step of the AI restoration takes and how much memory it "
        "uses, and store it (Administración → Coloreado y restauración)."
    )

    def add_arguments(self, parser):
        parser.add_argument("--step", help=f"Only this step ({', '.join(restore_ai.STEPS)}).")
        parser.add_argument(
            "--pending", action="store_true", help="Only steps not measured for their model."
        )
        parser.add_argument("--child", action="store_true", help=SUPPRESS_HELP)

    def handle(self, *args, **options):
        step = options["step"]
        if step and step not in restore_ai.STEPS:
            raise CommandError(f"Unknown step: {step}")
        if options["child"]:
            seconds, memory = restore_ai_steps.measure_here(step)
            self.stdout.write(json.dumps({"seconds": seconds, "memory_mb": memory}))
            return
        if step:
            steps = [step]
        elif options["pending"]:
            steps = restore_ai_steps.pending()
        else:
            steps = [s for s in restore_ai.STEPS if restore_ai.model_for(s).available()]
        missing = [s for s in steps if not restore_ai.model_for(s).available()]
        for name in missing:
            self.stdout.write(f"{name}: no model ({restore_ai.model_for(name).path})")
        for name in steps:
            if name in missing:
                continue
            benchmark = restore_ai_steps.measure(name)
            if benchmark.error:
                self.stdout.write(f"{name}: error {benchmark.error}")
            else:
                self.stdout.write(
                    f"{name}: {benchmark.seconds} s, {benchmark.memory_mb} MB"
                    + ("" if restore_ai_steps.within_limits(benchmark) else " (over the limits)")
                )
