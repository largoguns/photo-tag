"""Where the audio of the voice stories lives (docs/spec/voice-stories.md).

- Received files wait in STORIES_INCOMING_DIR (a folder of the scans volume the web can
  write); the worker converts them and removes them.
- The processed audio goes to the photos volume (worker read-write, web read-only) under
  keys such as ``stories/<uuid>.m4a``.

This module is the only one that knows about paths.
"""

import uuid
from pathlib import Path

from django.conf import settings

PREFIX = "stories"
INCOMING_SUFFIXES = {
    ".webm",
    ".mp4",
    ".m4a",
    ".aac",
    ".ogg",
    ".oga",
    ".opus",
    ".mp3",
    ".wav",
    ".3gp",
    ".amr",
    ".caf",
    ".flac",
}


def new_key():
    return f"{PREFIX}/{uuid.uuid4().hex}.m4a"


def path(key):
    """Absolute path of a processed audio; keys that escape the stories folder are rejected."""
    root = (Path(settings.PHOTOS_DIR) / PREFIX).resolve()
    target = (Path(settings.PHOTOS_DIR) / key).resolve()
    if not key.startswith(f"{PREFIX}/") or root not in target.parents:
        raise ValueError(f"Invalid story key: {key!r}")
    return target


def incoming_path(name):
    """Absolute path of a received file, by its name in the incoming folder."""
    root = Path(settings.STORIES_INCOMING_DIR).resolve()
    target = (root / name).resolve()
    if not name or target.parent != root:
        raise ValueError(f"Invalid incoming name: {name!r}")
    return target


def receive(uploaded, suffix):
    """Write an uploaded file to the incoming folder; return its name there."""
    name = f"{uuid.uuid4().hex}{suffix}"
    target = incoming_path(name)
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(f".{target.name}.partial")
    try:
        with partial.open("wb") as handle:
            for chunk in uploaded.chunks():
                handle.write(chunk)
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)
    return name


def delete(key):
    path(key).unlink(missing_ok=True)


def delete_incoming(name):
    if name:
        incoming_path(name).unlink(missing_ok=True)
