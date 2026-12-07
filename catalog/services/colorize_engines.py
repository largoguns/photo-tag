"""Which colorize engines are offered, and how they are measured on this machine.

docs/spec/colorize-engines.md, «Control de recursos»: each engine is run once on a test
image in a process of its own (so only that engine counts) and its time and peak memory
are stored. Users are offered an engine only when it is configured, its model is there and
its latest measurement (for the current model version) is within COLORIZE_MAX_SECONDS and
COLORIZE_MAX_MEMORY_MB. Administrators see every available engine, with a warning.
"""

import json
import logging
import subprocess
import sys
import time

from django.conf import settings
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from catalog.models import ColorizeEngineBenchmark
from scanner.services import colorize

logger = logging.getLogger("catalog")

BENCHMARK_SIZE = (2000, 1500)  # width × height of the test image
BENCHMARK_TIMEOUT_FACTOR = 3  # a measurement that takes this × the limit is stopped
HEAVY_MARGIN = 1.5  # heavy jobs may take COLORIZE_MAX_SECONDS plus 50 %


def latest(name):
    """The latest measurement of the engine's current model version, or None."""
    engine = colorize.ENGINES.get(name)
    if engine is None:
        return None
    return ColorizeEngineBenchmark.objects.filter(
        engine=name, model_version=engine.model_version()
    ).first()


def within_limits(benchmark):
    return (
        benchmark is not None
        and not benchmark.error
        and benchmark.seconds is not None
        and benchmark.seconds <= settings.COLORIZE_MAX_SECONDS
        and (benchmark.memory_mb or 0) <= settings.COLORIZE_MAX_MEMORY_MB
    )


def status(name):
    """For Administration and the sheets: what is known about an engine."""
    engine = colorize.ENGINES[name]
    available = engine.available()
    benchmark = latest(name) if available else None
    ok = within_limits(benchmark)
    if not available:
        warning = _("Falta el modelo.")
    elif benchmark is None:
        warning = _("Sin medir todavía: solo lo ven los administradores.")
    elif benchmark.error:
        warning = _("La medición falló: %(error)s") % {"error": benchmark.error[:200]}
    elif not ok:
        warning = _("Supera los límites del NAS: solo lo ven los administradores.")
    else:
        warning = ""
    return {
        "name": name,
        "label": colorize.engine_label(name),
        "heavy": engine.heavy,
        "configured": name in colorize.configured(),
        "available": available,
        "benchmark": benchmark,
        "ok": ok,
        "warning": warning,
        "estimate": about(benchmark.seconds) if benchmark and benchmark.seconds else "",
    }


def offered(user=None):
    """Names of the engines `user` can choose, the default one first."""
    names = colorize.available_engines()
    if not settings.COLORIZE_REQUIRE_BENCHMARK or (user is not None and user.is_catalog_admin):
        return names
    return [name for name in names if within_limits(latest(name))]


def can_use(user, name):
    return name in offered(user)


def choices(user):
    """[{name, label, estimate, warning, heavy, hints}] for the generation sheets."""
    rows = []
    for name in offered(user):
        state = status(name)
        rows.append(
            {
                "name": name,
                "label": state["label"],
                "estimate": state["estimate"],
                "warning": state["warning"] if user is not None and user.is_catalog_admin else "",
                "heavy": state["heavy"],
                "hints": colorize.ENGINES[name].hints,
                "seconds": state["benchmark"].seconds if state["benchmark"] else None,
            }
        )
    return rows


def about(seconds):
    """«unos 40 s», «unos 3 min», «unas 2 h»."""
    seconds = max(1, round(seconds))
    if seconds < 90:
        return _("unos %(n)s s") % {"n": seconds}
    minutes = round(seconds / 60)
    if minutes < 90:
        return _("unos %(n)s min") % {"n": minutes}
    hours = round(minutes / 60)
    return ngettext("una hora", "unas %(n)s h", hours) % {"n": hours}


def batch_estimate(name, count):
    """For a batch of `count` photos: «unas 2 h para 120 fotos», or "" when not measured."""
    benchmark = latest(name)
    if benchmark is None or not benchmark.seconds:
        return ""
    return ngettext("%(time)s para %(count)s foto", "%(time)s para %(count)s fotos", count) % {
        "time": about(benchmark.seconds * count),
        "count": count,
    }


def job_timeout(name):
    """Seconds a job of this engine may take: the general limit, or for heavy engines
    COLORIZE_MAX_SECONDS plus a margin."""
    if name == "ai":  # restoring with AI (docs/spec/restore-ai.md)
        return settings.RESTORE_AI_MAX_SECONDS
    engine = colorize.ENGINES.get(name)
    if engine is not None and engine.heavy:
        return max(
            settings.COLORIZE_JOB_TIMEOUT_SECONDS, settings.COLORIZE_MAX_SECONDS * HEAVY_MARGIN
        )
    return settings.COLORIZE_JOB_TIMEOUT_SECONDS


# ---------------------------------------------------------------------------
# Measuring
# ---------------------------------------------------------------------------


def measure_here(name):
    """Run the engine once on the test image in this process: (seconds, peak MB). Only
    meaningful in a fresh process (`colorize_benchmark --child`)."""
    import resource

    import numpy as np

    engine = colorize.get_engine(name)
    width, height = BENCHMARK_SIZE
    rng = np.random.default_rng(0)
    small = rng.integers(0, 255, (height // 50, width // 50), np.uint8)
    image = cv2_resize(small, (width, height))
    faces = [colorize.Box(width // 3, height // 4, width // 8, height // 5)]
    started = time.monotonic()
    colorize.colorize(image, engine, faces=faces, clean=True, skin=True)
    seconds = time.monotonic() - started
    peak_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss  # KB on Linux
    return round(seconds, 2), round(peak_kb / 1024, 1)


def cv2_resize(image, size):
    import cv2

    return cv2.cvtColor(cv2.resize(image, size, interpolation=cv2.INTER_CUBIC), cv2.COLOR_GRAY2BGR)


def measure(name):
    """Measure an engine in a process of its own and store the result."""
    engine = colorize.ENGINES[name]
    timeout = max(60, settings.COLORIZE_MAX_SECONDS * BENCHMARK_TIMEOUT_FACTOR)
    command = [sys.executable, "manage.py", "colorize_benchmark", "--engine", name, "--child"]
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
    benchmark = ColorizeEngineBenchmark.objects.create(
        engine=name,
        model_version=engine.model_version(),
        seconds=seconds,
        memory_mb=memory,
        error=error[:2000],
    )
    logger.info(
        "event=colorize_benchmark engine=%s seconds=%s memory_mb=%s error=%s",
        name,
        seconds,
        memory,
        bool(error),
    )
    return benchmark


def pending(heavy=None):
    """Available engines without a measurement of their current model version."""
    names = []
    for name in colorize.available_engines():
        engine = colorize.ENGINES[name]
        if heavy is not None and engine.heavy != heavy:
            continue
        if latest(name) is None:
            names.append(name)
    return names


def measure_pending(heavy=None):
    """Worker: light engines when it starts, all of them at night (colorize-engines.md)."""
    return [measure(name) for name in pending(heavy)]


def measure_light():
    """Worker start: the light engines not measured yet (a few seconds each)."""
    return measure_pending(heavy=False)
