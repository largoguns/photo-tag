"""Which steps of the AI restoration are offered, and how they are measured on this machine.

docs/spec/restore-ai.md, «Recursos y tiempos»: like the colorize engines (catalog/services/
colorize_engines.py), each step runs once on a 2000 × 1500 test image in a process of its
own and its time and peak memory are stored. A step is offered when its model is in the
folder of models, and its latest measurement (for the current model version) is within
RESTORE_AI_MAX_SECONDS and COLORIZE_MAX_MEMORY_MB. Without any step there is no AI mode.
"""

import json
import logging
import math
import subprocess
import sys
import time

from django.conf import settings
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext

from catalog.models import RestoreStepBenchmark
from catalog.services.colorize_engines import BENCHMARK_SIZE, BENCHMARK_TIMEOUT_FACTOR, about
from scanner.services import restore_ai

logger = logging.getLogger("catalog")

LABELS = {
    "damage": gettext_lazy("Reparar arañazos y roturas"),
    "detail": gettext_lazy("Detalle y grano"),
    "faces": gettext_lazy("Mejorar caras"),
}
DAMAGE_ZONES = 2  # damaged areas of a typical photo, for the estimates
TYPICAL_FACES = 2  # faces of a typical photo of a batch


def latest(step):
    """The latest measurement of the step's current model, or None (also without model)."""
    model = restore_ai.model_for(step)
    if not model.available():
        return None
    return RestoreStepBenchmark.objects.filter(step=step, model_version=model.version()).first()


def within_limits(benchmark):
    return (
        benchmark is not None
        and not benchmark.error
        and benchmark.seconds is not None
        and benchmark.seconds <= settings.RESTORE_AI_MAX_SECONDS
        and (benchmark.memory_mb or 0) <= settings.COLORIZE_MAX_MEMORY_MB
    )


def offered():
    """The steps that can be used, in order; empty when the AI mode is off."""
    if not settings.RESTORE_AI_ENABLED:
        return []
    return [step for step in restore_ai.STEPS if within_limits(latest(step))]


def can_use(user):
    """The AI mode: administrators only, and only with some step offered."""
    return bool(user and user.is_authenticated and user.is_catalog_admin and offered())


def unavailable():
    """For the restore sheet: the steps not offered yet and why, in a few words, so a step
    that is missing does not just disappear (e.g. «Mejorar caras · se mide esta noche»)."""
    if not settings.RESTORE_AI_ENABLED:
        return []
    rows = []
    for step in restore_ai.STEPS:
        if not restore_ai.model_for(step).available():
            reason = _("falta el modelo")
        else:
            benchmark = latest(step)
            if within_limits(benchmark):
                continue
            reason = _("se mide esta noche") if benchmark is None else _("no cabe en el NAS")
        rows.append({"step": step, "label": LABELS[step], "reason": reason})
    return rows


def status(step):
    """For Administration: what is known about a step."""
    model = restore_ai.model_for(step)
    available = model.available()
    benchmark = latest(step) if available else None
    if not available:
        warning = _("Falta el modelo.")
    elif benchmark is None:
        warning = _("Sin medir todavía: se mide la primera noche.")
    elif benchmark.error:
        warning = _("La medición falló: %(error)s") % {"error": benchmark.error[:200]}
    elif not within_limits(benchmark):
        warning = _("Supera los límites del NAS: no se ofrece.")
    else:
        warning = ""
    return {
        "step": step,
        "label": LABELS[step],
        "model": model.file,
        "runtime": model.runtime,
        "available": available,
        "benchmark": benchmark,
        "ok": within_limits(benchmark),
        "warning": warning,
    }


def photo_seconds(steps=None, faces=TYPICAL_FACES):
    """Estimated seconds for one photo with `steps` (the offered ones by default), or None
    when nothing is measured. The faces step is measured for one face."""
    steps = offered() if steps is None else steps
    total = 0.0
    for step in steps:
        benchmark = latest(step)
        if benchmark is None or not benchmark.seconds:
            continue
        if step == "damage":
            total += benchmark.seconds * DAMAGE_ZONES
        elif step == "faces":
            total += benchmark.seconds * min(faces, settings.RESTORE_AI_FACE_MAX)
        else:
            total += benchmark.seconds
    return total or None


def estimate(steps=None, faces=TYPICAL_FACES):
    """«unos 6 min», or "" when not measured."""
    seconds = photo_seconds(steps, faces)
    return about(seconds) if seconds else ""


def per_night():
    """Photos of the night queue restored in one night."""
    from catalog.services import restore_ai_jobs

    limit = max(1, int(settings.RESTORE_AI_NIGHTLY_MAX))
    seconds = photo_seconds()
    if not seconds:
        return limit
    return max(1, min(limit, int(restore_ai_jobs.window_seconds() // seconds)))


def nights(count):
    """How many nights `count` photos of the queue take: 1, 2, 3…"""
    return max(1, math.ceil(count / per_night())) if count else 0


def nights_text(count):
    """«esta noche», «unas 3 noches»."""
    number = nights(count)
    if number <= 1:
        return _("esta noche")
    return ngettext("una noche", "unas %(n)s noches", number) % {"n": number}


# ---------------------------------------------------------------------------
# Measuring
# ---------------------------------------------------------------------------


def _test_image():
    import cv2
    import numpy as np

    width, height = BENCHMARK_SIZE
    rng = np.random.default_rng(0)
    small = rng.integers(0, 255, (height // 50, width // 50, 3), np.uint8)
    image = cv2.resize(small, (width, height), interpolation=cv2.INTER_CUBIC)
    return image


def measure_here(step):
    """Run the step once on the test image in this process: (seconds, peak MB). Only
    meaningful in a fresh process (`restore_benchmark --child`). The model is loaded
    inside the measurement, as in a real job."""
    import resource

    import cv2
    import numpy as np

    image = _test_image()
    started = time.monotonic()
    model = restore_ai.model_for(step)
    with restore_ai.loaded(model) as runner:
        if step == "damage":  # one damaged area
            mask = np.zeros(image.shape[:2], np.uint8)
            cv2.line(mask, (900, 600), (1100, 760), 255, 5)
            restore_ai.fill_damage(image, mask, restore_ai.lama_inpaint(runner))
        elif step == "detail":
            restore_ai.enhance_detail(image, restore_ai.esrgan_upscale(runner))
        else:  # one face, without looking for it
            engine = "gfpgan" if model is restore_ai.GFPGAN else "codeformer"
            enhance = restore_ai.face_enhancer(runner, engine)
            face = restore_ai.restore.Box(800, 500, 300, 300)
            points = restore_ai.FFHQ_TEMPLATE * (300 / 512) + (800, 500)
            restore_ai.restore_faces(image, [face], enhance, lambda _image, _face: points)
    seconds = time.monotonic() - started
    peak_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss  # KB on Linux
    return round(seconds, 2), round(peak_kb / 1024, 1)


def measure(step):
    """Measure a step in a process of its own and store the result."""
    model = restore_ai.model_for(step)
    timeout = max(60, settings.RESTORE_AI_MAX_SECONDS * BENCHMARK_TIMEOUT_FACTOR)
    command = [sys.executable, "manage.py", "restore_benchmark", "--step", step, "--child"]
    seconds = memory = None
    error = ""
    try:
        done = subprocess.run(  # noqa: S603 (our own command, fixed arguments)
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=settings.BASE_DIR,
            check=False,
        )
        lines = [line for line in done.stdout.splitlines() if line.startswith("{")]
        if done.returncode == 0 and lines:
            result = json.loads(lines[-1])
            seconds, memory = result["seconds"], result["memory_mb"]
        else:  # killed for memory (-9) or failed
            error = (done.stderr.strip().splitlines() or [f"exit {done.returncode}"])[-1]
    except subprocess.TimeoutExpired:
        error = _("Tardó más de %(seconds)s s.") % {"seconds": timeout}
    benchmark = RestoreStepBenchmark.objects.create(
        step=step,
        model_version=model.version(),
        seconds=seconds,
        memory_mb=memory,
        error=error[:2000],
    )
    logger.info(
        "event=restore_benchmark step=%s seconds=%s memory_mb=%s error=%s",
        step,
        seconds,
        memory,
        bool(error),
    )
    return benchmark


def pending():
    """Steps whose model is there without a measurement of its current version."""
    if not settings.RESTORE_AI_ENABLED:
        return []
    return [
        step
        for step in restore_ai.STEPS
        if restore_ai.model_for(step).available() and latest(step) is None
    ]


def measure_pending():
    return [measure(step) for step in pending()]
