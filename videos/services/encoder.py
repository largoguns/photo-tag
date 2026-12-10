"""H.264 encoding with ffmpeg (docs/spec/videos.md, 8.3 and 10.3).

Frames are piped raw to ffmpeg instead of being written to disk as images: a 5-minute
1080p video would otherwise need thousands of PNG files and several GB on the NAS.
"""

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
from django.conf import settings

AUDIO_FADE_IN = 1.0
AUDIO_FADE_OUT = 3.0
AUDIO_RATE = 48000
# Lower CPU priority: the NAS keeps serving the web and other stacks while encoding.
NICENESS = 10


class EncoderError(RuntimeError):
    pass


def _niced(command):
    nice = shutil.which("nice")
    return [nice, "-n", str(NICENESS), *command] if nice else command


def probe(path):
    """Duration and streams of a media file, read with ffprobe."""
    result = subprocess.run(
        [
            settings.FFPROBE_PATH,
            "-v",
            "error",
            "-show_entries",
            "format=duration:format_tags=comment:"
            "stream=codec_type,codec_name,width,height,pix_fmt,r_frame_rate:stream_tags=comment",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if result.returncode != 0:
        raise EncoderError(result.stderr.strip() or "ffprobe failed")
    data = json.loads(result.stdout or "{}")
    fmt = data.get("format", {})
    streams = data.get("streams", [])
    # The comment tag (a song's licence) is in the container or, for Ogg, in the stream.
    tags = [fmt.get("tags") or {}] + [stream.get("tags") or {} for stream in streams]
    comment = next(
        (str(value).strip() for t in tags for key, value in t.items() if key.lower() == "comment"),
        "",
    )
    return {
        "duration": float(fmt.get("duration") or 0),
        "streams": streams,
        "comment": comment,
    }


def audio_filter(video_duration, audio_duration):
    """Loudness normalisation, 1 s fade in and 3 s fade out at the end of the music."""
    end = min(video_duration, audio_duration) if audio_duration else video_duration
    fade_out = min(AUDIO_FADE_OUT, end)
    fade_in = min(AUDIO_FADE_IN, end)
    return (
        "loudnorm=I=-16:TP=-1.5:LRA=11,"
        f"afade=t=in:st=0:d={fade_in:.3f},"
        f"afade=t=out:st={end - fade_out:.3f}:d={fade_out:.3f}"
    )


def command(output, canvas, fps, duration, audio=None, audio_duration=None, af=None):
    """ffmpeg's arguments. `af`: the audio filter (default: loudness and fades); "anull"
    for an audio already mixed (anecdote videos)."""
    args = [
        settings.FFMPEG_PATH,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "bgr24",
        "-s",
        f"{canvas.width}x{canvas.height}",
        "-r",
        str(fps),
        "-i",
        "-",
    ]
    if audio:
        args += ["-i", str(audio), "-map", "0:v:0", "-map", "1:a:0"]
    args += [
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "22",
        "-pix_fmt",
        "yuv420p",
        "-r",
        str(fps),
    ]
    if audio:
        args += [
            "-af",
            af or audio_filter(duration, audio_duration),
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            str(AUDIO_RATE),
        ]
    args += ["-t", f"{duration:.3f}", "-movflags", "+faststart", str(output)]
    return _niced(args)


class Encoder:
    """Context manager: write BGR frames, get an MP4. Kills ffmpeg on any error."""

    def __init__(self, output, canvas, fps, duration, audio=None, log_path=None, af=None):
        self.af = af
        self.output = Path(output)
        self.canvas = canvas
        self.fps = fps
        self.duration = duration
        self.audio = audio
        self.log_path = Path(log_path or self.output.with_suffix(".log"))
        self.process = None
        self._log = None

    def __enter__(self):
        audio_duration = probe(self.audio)["duration"] if self.audio else None
        self._log = self.log_path.open("wb")
        self.process = subprocess.Popen(
            command(
                self.output,
                self.canvas,
                self.fps,
                self.duration,
                self.audio,
                audio_duration,
                af=self.af,
            ),
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=self._log,
        )
        return self

    def _error(self, message):
        self._log.flush()
        details = self.log_path.read_text(errors="replace").strip()[-1000:]
        return EncoderError(f"{message}: {details}" if details else message)

    def write(self, frame):
        expected = (self.canvas.height, self.canvas.width, 3)
        if frame.shape != expected or frame.dtype != np.uint8:
            raise EncoderError(f"Frame {frame.shape}/{frame.dtype} does not match {expected}")
        try:
            self.process.stdin.write(np.ascontiguousarray(frame).tobytes())
        except (BrokenPipeError, OSError) as exc:
            raise self._error("ffmpeg stopped accepting frames") from exc

    def finish(self, timeout=None):
        try:
            self.process.stdin.close()
        except (BrokenPipeError, OSError):
            pass  # ffmpeg already exited: its return code tells what happened
        try:
            code = self.process.wait(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise EncoderError("ffmpeg did not finish in time") from exc
        if code != 0:
            raise self._error(f"ffmpeg exited with code {code}")

    def __exit__(self, exc_type, exc, tb):
        if self.process and self.process.poll() is None:
            if exc_type is not None:
                self.process.kill()
                try:
                    self.process.stdin.close()
                except (BrokenPipeError, OSError):
                    pass
            else:
                self.finish()
            self.process.wait()
        if self._log:
            self._log.close()
        return False
