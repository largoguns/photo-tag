"""More colorize styles in the app (docs/spec/colorize-engines.md): what is offered after
measuring, heavy engines and videos, hints, comparing styles and the remote models."""

import json
import subprocess

import pytest
from django.urls import reverse
from django.utils import translation

from catalog.models import ColorizeEngineBenchmark, ColorizeJob, Photo, PhotoVariant
from catalog.services import colorize_engines, colorize_jobs
from scanner.services import colorize
from tests.catalog.test_colorize_jobs import FakeEngine
from tests.catalog.test_photo_view import page
from videos.models import VideoJob
from videos.services import queue as video_queue

pytestmark = pytest.mark.django_db
Status = ColorizeJob.Status


class Light(FakeEngine):
    name = "light"
    label = "Natural"


class Heavy(FakeEngine):
    name = "heavy"
    label = "Fotos antiguas"
    heavy = True


class Guided(FakeEngine):
    name = "guided"
    label = "Guiado"
    hints = True

    def colorize_ab(self, lightness, faces=(), hints=()):
        Guided.seen_hints = list(hints)
        return super().colorize_ab(lightness)


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture(autouse=True)
def engines(settings, monkeypatch):
    monkeypatch.setattr(colorize, "ENGINES", {"light": Light, "heavy": Heavy, "guided": Guided})
    for engine in (Light, Heavy, Guided):
        monkeypatch.setattr(engine, "model_version", classmethod(lambda cls: "v1"))
    settings.COLORIZE_ENGINE = "light"
    settings.COLORIZE_ENGINES = ["light", "heavy", "guided"]
    settings.COLORIZE_REQUIRE_BENCHMARK = True
    settings.COLORIZE_MAX_SECONDS, settings.COLORIZE_MAX_MEMORY_MB = 180, 3000


@pytest.fixture
def mono(photo):
    Photo.objects.filter(pk=photo.pk).update(color_mode=Photo.ColorMode.SEPIA)
    photo.refresh_from_db()
    return photo


def measured(name, seconds=2.0, memory=400.0, version="v1"):
    return ColorizeEngineBenchmark.objects.create(
        engine=name, model_version=version, seconds=seconds, memory_mb=memory
    )


# --- What is offered ----------------------------------------------------------------------


def test_only_measured_engines_within_the_limits_are_offered_to_users(alice, admin_user):
    measured("light")
    measured("heavy", seconds=400)  # over COLORIZE_MAX_SECONDS
    measured("guided", version="old")  # another model version: not measured

    assert colorize_engines.offered(alice) == ["light"]
    assert colorize_engines.offered(admin_user) == ["light", "heavy", "guided"]
    states = {row["name"]: row for row in colorize_engines.choices(admin_user)}
    assert "límites" in states["heavy"]["warning"] and "Sin medir" in states["guided"]["warning"]
    with pytest.raises(colorize_jobs.ColorizeError):
        colorize_jobs.validated("heavy", 1.0, alice)


def test_too_much_memory_is_not_offered(alice):
    measured("light", memory=5000)
    assert colorize_engines.offered(alice) == []


def test_the_sheet_shows_each_style_with_its_time(client, mono, alice, admin_user):
    measured("light", seconds=2)
    measured("guided", seconds=42)
    client.force_login(admin_user)

    content = page(client, mono, edit="1")

    assert '<span class="colorize-style-name">Natural</span>' in content
    assert "unos 2 s" in content and "unos 42 s" in content
    assert 'value="heavy"' in content  # not measured yet: with its warning
    client.force_login(alice)  # colorizing is the administrators' work (fix-photo-view-ui)
    assert 'id="colorize-sheet"' not in page(client, mono, edit="1")


def test_an_unconfigured_engine_is_never_offered(settings, alice, admin_user):
    measured("heavy")
    settings.COLORIZE_ENGINES = ["light"]
    assert "heavy" not in colorize_engines.offered(admin_user)


def test_about():
    assert colorize_engines.about(40) == "unos 40 s"
    assert colorize_engines.about(180) == "unos 3 min"
    assert colorize_engines.about(7200) == "unas 2 h"


def test_the_batch_estimate(alice):
    measured("heavy", seconds=60)
    assert colorize_engines.batch_estimate("heavy", 120) == "unas 2 h para 120 fotos"


# --- Measuring ----------------------------------------------------------------------------


def test_measuring_runs_a_process_of_its_own_and_stores_the_result(monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, '{"seconds": 3.5, "memory_mb": 812}\n', "")

    monkeypatch.setattr(subprocess, "run", run)

    benchmark = colorize_engines.measure("heavy")

    assert calls[0][-3:] == ["--engine", "heavy", "--child"]
    assert (
        benchmark.seconds == 3.5 and benchmark.memory_mb == 812 and benchmark.model_version == "v1"
    )
    assert colorize_engines.pending() == ["light", "guided"]
    assert colorize_engines.pending(heavy=False) == ["light", "guided"]


def test_a_failed_measurement_is_an_error_and_is_not_offered(monkeypatch, alice):
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(command, -9, "", "Killed"),
    )
    benchmark = colorize_engines.measure("light")
    assert benchmark.error == "Killed" and colorize_engines.offered(alice) == []


def test_the_child_measures_here(settings):
    settings.COLORIZE_REQUIRE_BENCHMARK = False
    seconds, memory = colorize_engines.measure_here("light")
    assert seconds >= 0 and memory > 10


# --- Heavy engines and videos --------------------------------------------------------------


@pytest.fixture
def video_running(alice):
    from tests.videos.conftest import make_job

    job = make_job(alice)
    VideoJob.objects.filter(pk=job.pk).update(status=VideoJob.Status.RUNNING)
    return job


def test_a_heavy_job_waits_while_a_video_runs(mono, admin_user, video_running):
    colorize_jobs.enqueue(admin_user, mono, engine="heavy")
    assert colorize_jobs.claim_next() is None
    light = colorize_jobs.enqueue(admin_user, mono, engine="light")
    assert colorize_jobs.claim_next() == light  # the light ones go on as before
    ColorizeJob.objects.filter(pk=light.pk).update(status=Status.DONE)
    VideoJob.objects.filter(pk=video_running.pk).update(status=VideoJob.Status.DONE)
    assert colorize_jobs.claim_next().engine == "heavy"


def test_a_video_waits_while_a_heavy_job_runs(mono, admin_user, alice):
    from tests.videos.conftest import make_job

    job = colorize_jobs.enqueue(admin_user, mono, engine="heavy")
    ColorizeJob.objects.filter(pk=job.pk).update(status=Status.RUNNING)
    make_job(alice)
    assert video_queue.claim_next() is None
    ColorizeJob.objects.filter(pk=job.pk).update(status=Status.DONE)
    assert video_queue.claim_next() is not None


def test_heavy_jobs_get_more_time(settings):
    settings.COLORIZE_JOB_TIMEOUT_SECONDS, settings.COLORIZE_MAX_SECONDS = 180, 200
    assert colorize_engines.job_timeout("light") == 180
    assert colorize_engines.job_timeout("heavy") == 300


def test_heavy_models_are_loaded_per_job_and_released(monkeypatch, tmp_path, settings):
    import numpy as np

    loads = []

    class Net:
        def setInput(self, blob):  # noqa: N802 - OpenCV's name
            self.blob = blob

        def forward(self):
            return np.zeros((1, 3, *self.blob.shape[2:]), np.float32)

    def read(path):
        loads.append(path)
        return Net()

    monkeypatch.setattr(colorize.cv2.dnn, "readNetFromONNX", read)
    settings.COLORIZE_DEOLDIFY_RENDER_FACTOR = 8
    lightness = np.full((64, 64), 50, np.float32)
    colorize._network.cache_clear()
    colorize._network("light-model.onnx")  # a light model kept between jobs
    loads.clear()
    colorize.DeOldify().predict_ab(lightness)
    # The light models make room first: with them, the worker went over its 4 GB.
    assert colorize._network.cache_info().currsize == 0
    colorize.DeOldify().predict_ab(lightness)
    assert len(loads) == 2  # not cached between jobs


# --- Hints and retouches --------------------------------------------------------------------


def test_hints_are_stored_and_offered_again(client, mono, admin_user):
    client.force_login(admin_user)
    taps = [{"x": 0.5, "y": 0.4, "color": "#1565c0"}]
    client.post(
        reverse("colorize_box", args=[mono.pk]),
        {"engine": "guided", "saturation": "1", "hints": json.dumps(taps), "retouch_sent": "1"},
    )
    job = ColorizeJob.objects.get()
    assert job.options["hints"][0]["x"] == 0.5 and job.options["hints"][0]["b"] < -30
    assert job.options["clean"] is False and job.options["skin"] is False  # boxes unticked
    colorize_jobs.run_next()
    assert Guided.seen_hints[0]["color"] == "#1565c0"

    content = page(client, mono, edit="1")
    assert "data-hints" in content and "&quot;#1565c0&quot;" in content  # to start from


def test_bad_hints_are_refused(client, mono, admin_user):
    client.force_login(admin_user)
    url = reverse("colorize_box", args=[mono.pk])
    client.post(url, {"engine": "guided", "saturation": "1", "hints": "[{]"})
    many = [{"x": 0.1, "y": 0.1, "color": "#ffffff"}] * 31
    client.post(url, {"engine": "guided", "saturation": "1", "hints": json.dumps(many)})
    assert not ColorizeJob.objects.exists()


def test_hints_only_for_the_guided_style(admin_user, mono):
    hint = colorize.hint_from_hex(0.5, 0.5, "#ff0000")
    job = colorize_jobs.enqueue(admin_user, mono, engine="light", hints=[hint])
    assert "hints" not in job.options


# --- Comparing styles -------------------------------------------------------------------------


def make(user, photo, engine):
    colorize_jobs.enqueue(user, photo, engine=engine)
    colorize_jobs.run_next()
    return PhotoVariant.objects.get(photo=photo, engine=engine)


def test_style_chips_fade_between_versions_and_the_url_keeps_it(client, mono, admin_user):
    first = make(admin_user, mono, "light")
    second = make(admin_user, mono, "guided")
    client.force_login(admin_user)

    content = page(client, mono, edit="1", v="color", engine="light")

    assert f'id="photo-color-{first.pk}"' in content and f'id="photo-color-{second.pk}"' in content
    current = content.split(f'id="photo-color-{first.pk}"', 1)[1].split(">", 1)[0]
    assert "data-current" in current
    chips = content.split('class="colorize-style-chips"', 1)[1].split("</nav>", 1)[0]
    assert 'data-color-engine="guided"' in chips and "engine=light" in chips
    image = reverse("photo_image_kind", args=[mono.pk, "1600", "color"])
    assert client.get(image, {"engine": "guided"}).status_code == 200


def test_try_another_style_offers_only_the_missing_ones(client, mono, admin_user):
    make(admin_user, mono, "light")
    client.force_login(admin_user)

    content = page(client, mono, edit="1", v="color")

    other = content.split('id="colorize-sheet-other"', 1)[1].split("</dialog>", 1)[0]
    assert 'value="heavy"' in other and 'value="guided"' in other and 'value="light"' not in other
    assert 'data-open-sheet="colorize-sheet-other"' in content


def test_deleting_one_style_keeps_the_others(client, mono, admin_user):
    make(admin_user, mono, "light")
    make(admin_user, mono, "guided")
    client.force_login(admin_user)
    client.post(reverse("color_delete", args=[mono.pk]), {"engine": "light"})
    assert list(PhotoVariant.objects.values_list("engine", flat=True)) == ["guided"]


def test_the_admin_screen_lists_the_engines(client, admin_user):
    measured("light", seconds=1.5, memory=480)
    client.force_login(admin_user)
    content = client.get(reverse("admin_colorize")).content.decode()
    assert "Estilos de coloreado" in content and "1,5 s · 480 MB" in content
    assert "Sin medir" in content
