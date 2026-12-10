"""Where finished videos and their thumbnails live.

Local volume VIDEOS_DIR (worker read-write, web read-only), addressed by storage keys
such as ``videos/<uuid>.mp4``. This module is the only one that knows about paths, so
moving to a federated object storage only has to change it (docs/spec/videos.md, section 18).
"""

import os
import shutil
import uuid
from pathlib import Path

from django.conf import settings
from django.db.models import Sum


def new_keys():
    """Fresh (video, thumbnail) keys for a job."""
    name = uuid.uuid4().hex
    return f"videos/{name}.mp4", f"videos/{name}.jpg"


def path(key):
    """Absolute path of a key; keys that escape the videos directory are rejected."""
    root = Path(settings.VIDEOS_DIR).resolve()
    target = (root / key).resolve()
    if not key or target == root or root not in target.parents:
        raise ValueError(f"Invalid storage key: {key!r}")
    return target


def store(local_path, key):
    """Copy a local file under `key` atomically (never a half-written file). Returns size."""
    target = path(key)
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(f".{target.name}.partial")
    try:
        shutil.copyfile(local_path, partial)
        os.replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)
    return target.stat().st_size


def exists(key):
    return bool(key) and path(key).is_file()


def delete(key):
    if key:
        path(key).unlink(missing_ok=True)


def used_bytes(origin=None, exclude_anecdotes=False, source_type=None):
    """Bytes taken by finished videos, optionally of one origin (manual or auto), without
    the anecdotes' (out of the automatic space limit) or of one source only."""
    from videos.models import VideoJob

    jobs = VideoJob.objects.exclude(video_key="")
    if origin:
        jobs = jobs.filter(origin=origin)
    if exclude_anecdotes:
        jobs = jobs.exclude(source_type=VideoJob.SourceType.ANECDOTE)
    if source_type:
        jobs = jobs.filter(source_type=source_type)
    return jobs.aggregate(total=Sum("video_size"))["total"] or 0
