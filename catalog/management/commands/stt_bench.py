"""Measure dictation (docs/spec/anecdote-voice-and-question.md, «Medir antes de dar por
bueno»): transcribe a file with the `stt` service and print how long the audio is, how
long it took and the text."""

import tempfile
import time
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from catalog.services import stt


class Command(BaseCommand):
    help = "Transcribe an audio file with the stt service and time it."

    def add_arguments(self, parser):
        parser.add_argument("file", help="Any audio file ffmpeg can read.")

    def handle(self, *args, **options):
        source = Path(options["file"])
        if not source.is_file():
            raise CommandError(f"No such file: {source}")
        with tempfile.TemporaryDirectory(prefix="phototag-stt-") as folder:
            target = Path(folder) / "bench.wav"
            stt.to_wav(source, target)
            seconds = stt.wav_seconds(target)
            started = time.monotonic()
            try:
                text = stt.transcribe_wav(target)
            except stt.SttError as exc:
                raise CommandError(f"stt failed: {type(exc).__name__} {exc}") from None
            took = time.monotonic() - started
        self.stdout.write(f"audio: {seconds:.1f} s")
        self.stdout.write(f"took: {took:.1f} s ({took / seconds if seconds else 0:.2f}x real time)")
        self.stdout.write(f"text: {text}")
