"""Eye colour of each person and the coloured versions already made (docs/spec/eye-color.md,
section 5). Run it in the worker, which has the models and writes the images.

Recommended order: --measure, then --report of two or three persons you know well, then
--fix-existing --dry-run and, last, --fix-existing.
"""

import cv2
import numpy as np
from django.core.management.base import BaseCommand, CommandError

from catalog.models import EyeFixJob, Person, PhotoVariant
from catalog.services import eye_colors, eye_fix_jobs
from scanner.services import eye_color, images

ROW_HEIGHT = 96
SWATCH = 96


class Command(BaseCommand):
    help = "Measure eye colours, correct the coloured versions that exist, or make a report."

    def add_arguments(self, parser):
        parser.add_argument("--measure", action="store_true", help="Measure and recalculate.")
        parser.add_argument("--fix-existing", action="store_true", help="Correct versions.")
        parser.add_argument("--dry-run", action="store_true", help="Only count.")
        parser.add_argument("--person", type=int, help="Only this person (id).")
        parser.add_argument("--limit", type=int, help="At most this many versions.")
        parser.add_argument(
            "--report", nargs=2, metavar=("PERSON", "PATH"), help="Contact sheet of a person."
        )

    def handle(self, *args, **options):
        if not (options["measure"] or options["fix_existing"] or options["report"]):
            raise CommandError("Use --measure, --fix-existing or --report PERSON PATH.")
        if options["measure"]:
            self.measure()
        if options["report"]:
            self.report(*options["report"])
        if options["fix_existing"]:
            self.fix_existing(options["person"], options["limit"], options["dry_run"])

    def measure(self):
        rows = eye_colors.measure_and_refresh(all_persons=True)
        persons = {p.pk: p for p in Person.objects.filter(pk__in=rows)}
        for pk, row in sorted(rows.items(), key=lambda item: persons[item[0]].display_name):
            label = row.get_label_display() or "-"
            flag = "confident" if row.confident else "doubtful"
            self.stdout.write(
                f"{persons[pk].shown_name}: {label} · {row.samples} samples · {flag}"
                + (" · manual" if row.source == row.Source.MANUAL else "")
            )
        self.stdout.write(f"{len(rows)} persons")

    def fix_existing(self, person_id, limit, dry_run):
        scope = {"type": "persons", "persons": [person_id]} if person_id else {"type": "all"}
        plan = eye_colors.plan_scope(scope)
        ids = plan["variants"][:limit] if limit else plan["variants"]
        self.stdout.write(
            f"{len(ids)} versions · {plan['faces']} faces to correct · "
            f"{plan['skipped_total']} skipped {plan['skipped']}"
        )
        if dry_run:
            return
        changed = 0
        for pk in ids:
            variant = PhotoVariant.objects.filter(pk=pk).first()
            if variant is None:
                continue
            job = EyeFixJob.objects.create(
                variant=variant, apply_directly=True, status=EyeFixJob.Status.RUNNING
            )
            job = eye_fix_jobs.run(job)
            faces = (job.report or {}).get("faces") or []
            changed += sum(1 for e in faces if e.get("applied"))
            if job.status == EyeFixJob.Status.FAILED:
                self.stderr.write(f"version {pk}: {job.error}")
        self.stdout.write(f"done: {changed} faces corrected")

    def report(self, person_ref, path):
        person = Person.objects.filter(pk=int(person_ref) if person_ref.isdigit() else 0).first()
        person = person or Person.objects.filter(display_name__iexact=person_ref).first()
        if person is None:
            raise CommandError(f"No person {person_ref!r}")
        row = eye_colors.refresh_reference(person)
        samples = list(person.eye_samples.select_related("face__photo").exclude(eyes_box=None)[:40])
        width = 640
        rows = [self._header(person, row, width)]
        for sample in samples:
            rows.append(self._sample_row(sample, row, width))
        sheet = np.vstack(rows)
        if not cv2.imwrite(path, sheet):
            raise CommandError(f"Could not write {path}")
        self.stdout.write(f"{len(samples)} samples → {path}")

    def _swatch(self, lab, size=SWATCH):
        pixel = np.full((size, size, 3), [round(v) for v in lab], np.uint8)
        return cv2.cvtColor(pixel, cv2.COLOR_LAB2BGR)

    def _header(self, person, row, width):
        canvas = np.full((SWATCH + 16, width, 3), 255, np.uint8)
        if row.has_color:
            canvas[8 : 8 + SWATCH, 8 : 8 + SWATCH] = self._swatch(row.lab)
            text = f"{person.shown_name}: {row.get_label_display()} · {row.samples} samples"
            flag = "confident" if row.confident else "doubtful"
            text += f" · spread {row.spread or 0:.1f} · {flag}"
        else:
            text = f"{person.shown_name}: no reference"
        cv2.putText(canvas, text, (SWATCH + 20, 60), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 0, 0), 1)
        return canvas

    def _sample_row(self, sample, row, width):
        canvas = np.full((ROW_HEIGHT + 8, width, 3), 255, np.uint8)
        image = cv2.imread(str(images.photo_path(sample.face.photo.file_name)), cv2.IMREAD_COLOR)
        if image is not None:
            crop = eye_color.eyes_crop(image, sample.eyes_box, scale=1, min_width=1)
            if crop is not None:
                scale = ROW_HEIGHT / crop.shape[0]
                crop = cv2.resize(crop, (min(360, int(crop.shape[1] * scale)), ROW_HEIGHT))
                canvas[4 : 4 + ROW_HEIGHT, 4 : 4 + crop.shape[1]] = crop
        x = 372
        used = sample.rejected_reason == "" and sample.l is not None
        if sample.l is not None:
            canvas[4 : 4 + ROW_HEIGHT, x : x + ROW_HEIGHT] = self._swatch(
                (sample.l, sample.a, sample.b), ROW_HEIGHT
            )
        far = (
            f"dE {eye_color.delta_e((sample.l, sample.a, sample.b), row.lab):.1f}"
            if used and row.has_color
            else sample.rejected_reason
        )
        lines = [
            f"photo {sample.face.photo_id}",
            f"w {sample.weight:.1f} r {sample.radius:.1f}",
            far,
            str(sample.taken_on or ""),
        ]
        for i, line in enumerate(lines):
            cv2.putText(
                canvas, line, (x + ROW_HEIGHT + 8, 22 + 20 * i),
                cv2.FONT_HERSHEY_SIMPLEX, 0.42, (0, 0, 0), 1,
            )  # fmt: skip
        return canvas
