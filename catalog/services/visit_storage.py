"""Where the audio of the visits lives (docs/spec/visits.md), as story_storage.py does for
the voice stories.

- The phone sends its recording in numbered chunks: they wait in VISITS_INCOMING_DIR/<visit>
  (a folder of the scans volume the web can write) until the worker joins them.
- The full recording goes to the photos volume (the archive) as ``visits/<uuid>.m4a``.

A chunk's file says all there is to know about it: «00012.3.webm» is the 13th chunk, of the
4th take. A take is a recording without interruptions: its chunks, one after another, are
one audio file (the first carries the header), and those of another take are not.
"""

import shutil
import uuid
from pathlib import Path

from django.conf import settings

PREFIX = "visits"
SUFFIXES = {"webm": ".webm", "mp4": ".mp4", "ogg": ".ogg", "aac": ".aac"}
MAX_CHUNKS = 20000  # more than two days at 10 s each


def new_key():
    return f"{PREFIX}/{uuid.uuid4().hex}.m4a"


def path(key):
    """Absolute path of a recording; keys that escape the visits folder are rejected."""
    root = (Path(settings.PHOTOS_DIR) / PREFIX).resolve()
    target = (Path(settings.PHOTOS_DIR) / key).resolve()
    if not key.startswith(f"{PREFIX}/") or root not in target.parents:
        raise ValueError(f"Invalid visit key: {key!r}")
    return target


def delete(key):
    path(key).unlink(missing_ok=True)


# --- Chunks -----------------------------------------------------------------------------


def incoming_dir(visit):
    return Path(settings.VISITS_INCOMING_DIR) / str(int(visit.pk))


def suffix_for(content_type):
    kind = (content_type or "").split(";")[0].strip().lower()
    main, _slash, sub = kind.partition("/")
    return SUFFIXES.get(sub) if main in ("audio", "video") else None


def chunks(visit):
    """{index: (take, path)} of the chunks received."""
    found = {}
    folder = incoming_dir(visit)
    if folder.is_dir():
        for item in folder.iterdir():
            parts = item.name.split(".")
            if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
                found[int(parts[0])] = (int(parts[1]), item)
    return found


def save_chunk(visit, index, take, suffix, data):
    """Write a chunk. Sending the same one again replaces it: it never counts twice."""
    folder = incoming_dir(visit)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{index:05d}.{take}{suffix}"
    partial = folder / f".{target.name}.{uuid.uuid4().hex}.partial"
    try:
        partial.write_bytes(data)
        for other in folder.glob(f"{index:05d}.*"):
            if other != target:
                other.unlink(missing_ok=True)
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)
    return target


def clear_incoming(visit):
    shutil.rmtree(incoming_dir(visit), ignore_errors=True)
