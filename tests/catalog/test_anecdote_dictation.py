"""Dictating anecdotes (docs/spec/anecdote-voice-and-question.md, part A): the upload in
web, the temporary files always deleted, the errors, the button only with the service,
and the minimal stt server (scripts/stt_server.py) with a fake recognizer."""

import importlib.util
import io
import json
import logging
import subprocess
import threading
import urllib.error
import wave
from pathlib import Path

import numpy as np
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import translation

from catalog.models import Anecdote, Person
from catalog.services import stt
from tests.conftest import make_user

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parents[2]


def wav_bytes(seconds=0.5, rate=16000):
    samples = (
        np.sin(np.linspace(0, 440 * 2 * np.pi * seconds, int(rate * seconds))) * 8000
    ).astype(np.int16)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(samples.tobytes())
    return buffer.getvalue()


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture
def user(client):
    user = make_user("alicia")
    client.force_login(user)
    return user


@pytest.fixture
def seen(monkeypatch):
    """stt.transcribe_wav replaced: records the WAV it got (and whether it existed)."""
    calls = []

    def fake(path):
        calls.append((Path(path), Path(path).is_file(), wave.open(str(path)).getframerate()))
        if fake.error:
            raise fake.error
        return "y se comieron la empanada entera"

    fake.error = None
    monkeypatch.setattr(stt, "transcribe_wav", fake)
    fake.calls = calls
    return fake


def upload(data=None, name="dictation.webm", kind="audio/webm"):
    return SimpleUploadedFile(name, data if data is not None else wav_bytes(), content_type=kind)


def test_without_a_session_it_is_refused(client):
    response = client.post(reverse("anecdote_dictate"), {"audio": upload()})
    assert response.status_code in (302, 403)


def test_the_text_comes_back_and_the_temporary_files_go(client, user, seen):
    response = client.post(reverse("anecdote_dictate"), {"audio": upload()})
    assert response.status_code == 200
    assert response.json() == {"text": "y se comieron la empanada entera"}
    path, existed, rate = seen.calls[0]
    assert existed and rate == 16000
    assert not path.exists() and not path.parent.exists()


@pytest.mark.parametrize(
    ("error", "status", "message"),
    [
        (stt.Busy(), 429, "El dictado está ocupado, prueba en unos segundos."),
        (stt.Unavailable("timeout"), 503, "No se ha podido pasar a texto."),
    ],
)
def test_failures_still_delete_the_temporary_files(client, user, seen, error, status, message):
    seen.error = error
    response = client.post(reverse("anecdote_dictate"), {"audio": upload()})
    assert response.status_code == status
    assert message in response.json()["error"]
    path = seen.calls[0][0]
    assert not path.exists() and not path.parent.exists()


def test_not_audio_or_too_big_is_refused(client, user, seen, settings):
    response = client.post(
        reverse("anecdote_dictate"), {"audio": upload(b"%PDF-1.4", "a.pdf", "application/pdf")}
    )
    assert response.status_code == 400
    response = client.post(reverse("anecdote_dictate"), {"audio": upload(b"not really audio")})
    assert response.status_code == 400
    assert response.json()["error"] == "Eso no parece una grabación."
    settings.STT_MAX_UPLOAD_MB = 0
    response = client.post(reverse("anecdote_dictate"), {"audio": upload()})
    assert response.status_code == 400
    assert seen.calls == []


def test_the_audio_stays_nowhere(client, user, seen, caplog, tmp_path):
    caplog.set_level(logging.DEBUG)
    client.post(reverse("anecdote_dictate"), {"audio": upload()})
    logged = " ".join(record.getMessage() for record in caplog.records)
    assert "event=anecdote_dictated" in logged
    assert "empanada" not in logged and "RIFF" not in logged
    assert not Anecdote.objects.exists()


def test_service_errors_are_typed(monkeypatch, tmp_path, settings):
    settings.STT_URL = "http://stt:8000"
    path = tmp_path / "a.wav"
    path.write_bytes(wav_bytes())

    def busy(*args, **kwargs):
        raise urllib.error.HTTPError("http://stt:8000/transcribe", 429, "busy", {}, None)

    monkeypatch.setattr(stt.urllib.request, "urlopen", busy)
    with pytest.raises(stt.Busy):
        stt.transcribe_wav(path)

    def timeout(*args, **kwargs):
        raise TimeoutError("timed out")

    monkeypatch.setattr(stt.urllib.request, "urlopen", timeout)
    with pytest.raises(stt.Unavailable):
        stt.transcribe_wav(path)


def test_ffmpeg_turns_any_recording_into_16k_mono(tmp_path):
    source = tmp_path / "in.m4a"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=f=440:d=1:sample_rate=44100",
         "-ac", "2", "-c:a", "aac", str(source)],
        check=True,
    )  # fmt: skip
    target = tmp_path / "out.wav"
    stt.to_wav(source, target)
    with wave.open(str(target)) as handle:
        assert (handle.getframerate(), handle.getnchannels()) == (16000, 1)
    assert 0.9 < stt.wav_seconds(target) < 1.2


# ---------------------------------------------------------------------------
# The «Dictar» button: only with the service
# ---------------------------------------------------------------------------


def test_without_the_service_there_is_no_button(client, user):
    page = client.get(reverse("anecdote_form")).content.decode()
    assert "data-dictate" not in page


def test_with_the_service_the_button_is_there(client, user, monkeypatch):
    """Editing keeps «Dictar»; new anecdotes are told out loud (anecdote-videos.md)."""
    from catalog.models import Anecdote, Person

    monkeypatch.setattr(stt, "available", lambda: True)
    person = Person.objects.create(display_name="Pepa")
    anecdote = Anecdote.objects.create(author=user, text="x" * 60)
    anecdote.protagonists.set([person])
    page = client.get(reverse("anecdote_form") + f"?pk={anecdote.pk}").content.decode()
    assert "data-dictate" in page and "Dictar" in page
    assert 'data-max-seconds="240"' in page


def test_availability_is_asked_once_a_minute(monkeypatch, settings):
    from django.core.cache import cache

    settings.STT_URL = "http://stt:8000"
    cache.delete(stt.CACHE_KEY)
    calls = []

    def down(*args, **kwargs):
        calls.append(args)
        raise OSError("no such host")

    monkeypatch.setattr(stt.urllib.request, "urlopen", down)
    assert stt.available() is False
    assert stt.available() is False
    assert len(calls) == 1
    cache.delete(stt.CACHE_KEY)


# ---------------------------------------------------------------------------
# scripts/stt_server.py
# ---------------------------------------------------------------------------


def server_module():
    spec = importlib.util.spec_from_file_location("stt_server", ROOT / "scripts" / "stt_server.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeRecognizer:
    def __init__(self, gate=None):
        self.gate = gate
        self.started = threading.Event()
        self.lengths = []

    def transcribe(self, samples):
        self.lengths.append(len(samples))
        self.started.set()
        if self.gate is not None:
            self.gate.wait(5)
        return "hola", [{"w": "hola", "s": 0.1, "e": 0.5}]


def call(app, method, path, body=b""):
    from wsgiref.util import setup_testing_defaults

    environ = {"REQUEST_METHOD": method, "PATH_INFO": path, "CONTENT_LENGTH": str(len(body))}
    setup_testing_defaults(environ)
    environ["wsgi.input"] = io.BytesIO(body)
    status = []
    body_out = b"".join(app(environ, lambda s, headers: status.append(s)))
    return status[0], body_out


def test_the_server_health_and_a_short_wav():
    module = server_module()
    recognizer = FakeRecognizer()
    app = module.make_app(recognizer)
    assert call(app, "GET", "/health")[0].startswith("200")
    status, body = call(app, "POST", "/transcribe", wav_bytes(0.5))
    assert status.startswith("200")
    assert json.loads(body) == {
        "text": "hola",
        "seconds": 0.5,
        "words": [{"w": "hola", "s": 0.1, "e": 0.5}],
    }
    assert recognizer.lengths == [8000]
    assert call(app, "POST", "/transcribe", wav_bytes(0.5, rate=44100))[0].startswith("400")
    assert call(app, "POST", "/transcribe", b"nope")[0].startswith("400")
    assert call(app, "GET", "/transcribe")[0].startswith("405")


def test_the_server_answers_busy_during_a_transcription():
    module = server_module()
    gate = threading.Event()
    recognizer = FakeRecognizer(gate)
    app = module.make_app(recognizer)
    results = []
    first = threading.Thread(
        target=lambda: results.append(call(app, "POST", "/transcribe", wav_bytes()))
    )
    first.start()
    assert recognizer.started.wait(5)
    assert call(app, "POST", "/transcribe", wav_bytes())[0].startswith("429")
    gate.set()
    first.join(5)
    assert results[0][0].startswith("200")
    assert call(app, "POST", "/transcribe", wav_bytes())[0].startswith("200")


def test_the_server_refuses_too_long_a_recording():
    module = server_module()
    app = module.make_app(FakeRecognizer())
    environ_body = b"x" * (module.MAX_BYTES + 1)
    assert call(app, "POST", "/transcribe", environ_body)[0].startswith("413")


def test_fetch_models_takes_the_vocabulary_but_not_pickles(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "fetch_models", ROOT / "scripts" / "fetch_models.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.fetch({"name": "weights.pth", "url": "x", "sha256": "0"}, tmp_path) is False
    source = tmp_path / "src.txt"
    source.write_text("▁hola 0\n")
    entry = {
        "name": "stt_tokens.txt",
        "url": source.as_uri(),
        "sha256": module.sha256_of(source),
    }
    assert module.fetch(entry, tmp_path) is True
    assert (tmp_path / "stt_tokens.txt").read_text() == "▁hola 0\n"


def test_remote_json_lists_the_dictation_model():
    import json

    entries = {e["name"]: e for e in json.loads((ROOT / "models" / "remote.json").read_text())}
    module = server_module()
    for name in module.FILES.values():
        assert name in entries
        assert entries[name]["license"] == "CC-BY-4.0"
        assert entries[name]["url"].endswith("/models-v3/" + name)


@pytest.mark.slow
def test_the_real_model_transcribes_spanish(tmp_path, settings):
    """With the model in REMOTE_MODELS_DIR (or models/): a sentence in Spanish."""
    module = server_module()
    folder = Path(settings.REMOTE_MODELS_DIR)
    if not all((folder / name).is_file() for name in module.FILES.values()):
        folder = ROOT / "models"
    if not all((folder / name).is_file() for name in module.FILES.values()):
        pytest.skip("no dictation model")
    recognizer = module.Parakeet(folder, threads=2)
    samples, _seconds = module.read_wav(wav_bytes(1.0))
    text, words = recognizer.transcribe(samples)
    assert isinstance(text, str) and isinstance(words, list)
    assert Person.objects.count() == 0
