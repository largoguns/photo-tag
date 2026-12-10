"""Dictating anecdotes (docs/spec/anecdote-voice-and-question.md, part A).

`web` turns the recording into a 16 kHz mono WAV with ffmpeg, in a temporary file that is
always deleted, and asks the local `stt` service (scripts/stt_server.py) for its text. The
audio never stays anywhere: not on disk, not in the database, not in the logs (only how
long it was and how long it took).
"""

import json
import logging
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

from django.conf import settings
from django.core.cache import cache
from django.utils.translation import gettext as _

logger = logging.getLogger("catalog")

HEALTH_CACHE_SECONDS = 60
HEALTH_TIMEOUT = 2
TRANSCRIBE_TIMEOUT = 50  # within the 60 s gunicorn gives a request
FFMPEG_TIMEOUT = 60
CACHE_KEY = "stt:available"


class SttError(Exception):
    pass


class Busy(SttError):
    """Another transcription is running (the service does one at a time)."""


class Unavailable(SttError):
    """No service, an error or a timeout."""


class BadAudio(SttError):
    """Not audio, empty or too big."""


def max_seconds():
    return settings.STT_MAX_SECONDS


def _url(path):
    return settings.STT_URL.rstrip("/") + path


def available():
    """The service is there and its model loaded (asked at most once a minute)."""
    if not settings.STT_URL:
        return False
    cached = cache.get(CACHE_KEY)
    if cached is not None:
        return cached
    try:
        with urllib.request.urlopen(_url("/health"), timeout=HEALTH_TIMEOUT) as response:  # noqa: S310 (our own service)
            ok = response.status == 200
    except (OSError, ValueError):
        ok = False
    cache.set(CACHE_KEY, ok, HEALTH_CACHE_SECONDS)
    return ok


def to_wav(source, target, seconds=None):
    """Whatever the browser recorded → WAV, 16 kHz, mono, cut at STT_MAX_SECONDS (or
    `seconds`)."""
    try:
        subprocess.run(  # noqa: S603 (fixed arguments)
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-y",
                "-i",
                str(source),
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-t",
                str(min(seconds or max_seconds(), max_seconds())),
                "-f",
                "wav",
                str(target),
            ],
            capture_output=True,
            timeout=FFMPEG_TIMEOUT,
            check=True,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        raise BadAudio(_("Eso no parece una grabación.")) from None


def wav_seconds(path):
    try:
        with wave.open(str(path), "rb") as handle:
            return handle.getnframes() / float(handle.getframerate() or 1)
    except (wave.Error, OSError, EOFError):
        return 0.0


def transcribe_wav(path):
    """Text of a WAV file from the service. Raises Busy or Unavailable."""
    return transcribe_wav_words(path)[0]


def transcribe_wav_words(path, timeout=TRANSCRIBE_TIMEOUT):
    """(text, words with times [{"w", "s", "e"}]) of a WAV file. Raises Busy or
    Unavailable."""
    request = urllib.request.Request(  # noqa: S310 (our own service)
        _url("/transcribe"),
        data=Path(path).read_bytes(),
        headers={"Content-Type": "audio/wav"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            data = json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise Busy() from None
        raise Unavailable(f"http {exc.code}") from None
    except (OSError, ValueError) as exc:  # no service, a timeout, a broken answer
        cache.delete(CACHE_KEY)
        raise Unavailable(type(exc).__name__) from None
    words = [
        {"w": str(w.get("w", "")), "s": float(w.get("s", 0)), "e": float(w.get("e", 0))}
        for w in data.get("words") or []
        if isinstance(w, dict) and w.get("w")
    ]
    return str(data.get("text") or "").strip(), words


def transcribe_upload(upload):
    """The text of a recording uploaded by the browser. The temporary files are always
    deleted, whatever happens."""
    if upload is None or not upload.size:
        raise BadAudio(_("No ha llegado ninguna grabación."))
    if upload.size > settings.STT_MAX_UPLOAD_MB * 1024 * 1024:
        raise BadAudio(_("La grabación es demasiado grande."))
    kind = (upload.content_type or "").split(";")[0].strip().lower()
    if not (kind.startswith("audio/") or kind in ("video/webm", "video/mp4", "application/ogg")):
        raise BadAudio(_("Eso no parece una grabación."))
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="phototag-stt-") as folder:
        source = Path(folder) / "recording"
        target = Path(folder) / "recording.wav"
        try:
            with source.open("wb") as handle:
                for chunk in upload.chunks():
                    handle.write(chunk)
            to_wav(source, target)
            seconds = wav_seconds(target)
            if seconds <= 0:
                raise BadAudio(_("La grabación está vacía."))
            text = transcribe_wav(target)
        finally:
            source.unlink(missing_ok=True)
            target.unlink(missing_ok=True)
    logger.info(
        "event=anecdote_dictated seconds=%.1f took=%.1f", seconds, time.monotonic() - started
    )
    return text
