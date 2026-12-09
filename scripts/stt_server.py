"""The local speech-to-text service of the «stt» container (docs/spec/
anecdote-voice-and-question.md, part A).

A minimal WSGI server (wsgiref, no framework) that loads NVIDIA Parakeet TDT 0.6B v3 (INT8
ONNX for sherpa-onnx) once at start-up and answers:

    POST /transcribe   16 kHz mono WAV → {"text": "…", "seconds": 12.3}
    GET  /health       200 once the model is loaded

One transcription at a time: another one meanwhile gets 429. Only on the internal
network, no published ports. The audio is never written anywhere and never logged: only
how long it was and how long it took.
"""

import io
import json
import logging
import os
import socketserver
import sys
import threading
import time
import wave
from pathlib import Path
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

logger = logging.getLogger("stt")

SAMPLE_RATE = 16000
MAX_SECONDS = int(os.environ.get("STT_MAX_SECONDS", "180"))
# A WAV of MAX_SECONDS (16-bit mono) and a margin; anything bigger is refused unread.
MAX_BYTES = (MAX_SECONDS + 10) * SAMPLE_RATE * 2 + 1024
PREFIX = "stt_parakeet_tdt_0.6b_v3_"
FILES = {
    "encoder": f"{PREFIX}encoder.int8.onnx",
    "decoder": f"{PREFIX}decoder.int8.onnx",
    "joiner": f"{PREFIX}joiner.int8.onnx",
    "tokens": f"{PREFIX}tokens.txt",
}


class BadWav(ValueError):
    pass


def read_wav(data):
    """(float32 samples in -1..1, seconds) of a 16 kHz mono 16-bit WAV."""
    import numpy as np

    try:
        with wave.open(io.BytesIO(data), "rb") as handle:
            if handle.getnchannels() != 1 or handle.getsampwidth() != 2:
                raise BadWav("mono 16-bit WAV expected")
            if handle.getframerate() != SAMPLE_RATE:
                raise BadWav(f"{SAMPLE_RATE} Hz expected")
            frames = handle.readframes(handle.getnframes())
    except (wave.Error, EOFError) as exc:
        raise BadWav(str(exc)) from None
    samples = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    return samples, len(samples) / SAMPLE_RATE


class Parakeet:
    """The recognizer: sherpa-onnx with the model files in `folder`."""

    def __init__(self, folder, threads=2):
        import sherpa_onnx

        paths = {key: str(Path(folder) / name) for key, name in FILES.items()}
        missing = [path for path in paths.values() if not Path(path).is_file()]
        if missing:
            raise FileNotFoundError(", ".join(missing))
        self.recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=paths["encoder"],
            decoder=paths["decoder"],
            joiner=paths["joiner"],
            tokens=paths["tokens"],
            num_threads=threads,
            sample_rate=SAMPLE_RATE,
            decoding_method="greedy_search",
            model_type="nemo_transducer",
        )

    def transcribe(self, samples):
        stream = self.recognizer.create_stream()
        stream.accept_waveform(SAMPLE_RATE, samples)
        self.recognizer.decode_stream(stream)
        return stream.result.text.strip()


def make_app(recognizer):
    """The WSGI application around `recognizer` (anything with transcribe(samples))."""
    busy = threading.Lock()

    def respond(start_response, status, body):
        data = json.dumps(body, ensure_ascii=False).encode()
        start_response(
            status, [("Content-Type", "application/json"), ("Content-Length", str(len(data)))]
        )
        return [data]

    def app(environ, start_response):
        method, path = environ.get("REQUEST_METHOD", "GET"), environ.get("PATH_INFO", "/")
        if path == "/health" and method == "GET":
            return respond(start_response, "200 OK", {"ok": True})
        if path != "/transcribe":
            return respond(start_response, "404 Not Found", {"error": "not found"})
        if method != "POST":
            return respond(start_response, "405 Method Not Allowed", {"error": "POST only"})
        try:
            length = int(environ.get("CONTENT_LENGTH") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return respond(start_response, "400 Bad Request", {"error": "empty"})
        if length > MAX_BYTES:
            return respond(start_response, "413 Content Too Large", {"error": "too long"})
        if not busy.acquire(blocking=False):
            return respond(start_response, "429 Too Many Requests", {"error": "busy"})
        try:
            data = environ["wsgi.input"].read(length)
            try:
                samples, seconds = read_wav(data)
            except BadWav as exc:
                return respond(start_response, "400 Bad Request", {"error": str(exc)})
            del data
            started = time.monotonic()
            text = recognizer.transcribe(samples)
            logger.info(
                "event=transcribed seconds=%.1f took=%.1f", seconds, time.monotonic() - started
            )
            return respond(start_response, "200 OK", {"text": text, "seconds": round(seconds, 1)})
        except Exception:  # never the audio nor the text in the log
            logger.exception("event=transcribe_failed")
            return respond(start_response, "500 Internal Server Error", {"error": "failed"})
        finally:
            busy.release()

    return app


class ThreadingServer(socketserver.ThreadingMixIn, WSGIServer):
    """A thread per request, so a second one is answered «busy» instead of waiting."""

    daemon_threads = True


class QuietHandler(WSGIRequestHandler):
    def log_message(self, format, *args):  # noqa: A002 (the base class's name)
        pass  # no access log: the transcriptions log what they need


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    folder = os.environ.get("STT_MODELS_DIR") or os.environ.get("REMOTE_MODELS_DIR", "/data/models")
    threads = int(os.environ.get("STT_THREADS", "2"))
    port = int(os.environ.get("STT_PORT", "8000"))
    started = time.monotonic()
    try:
        recognizer = Parakeet(folder, threads)
    except (FileNotFoundError, RuntimeError, OSError) as exc:
        # Without the model there is no dictation: exit, the button does not appear.
        logger.error("event=stt_model_missing detail=%s", exc)
        return 1
    logger.info("event=stt_ready threads=%s load=%.1fs", threads, time.monotonic() - started)
    with make_server(
        "0.0.0.0",  # noqa: S104 (only on the internal network, no published ports)
        port,
        make_app(recognizer),
        server_class=ThreadingServer,
        handler_class=QuietHandler,
    ) as server:
        server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
