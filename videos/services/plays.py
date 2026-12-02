"""Plays of a video (docs/spec/videos.md, 11): «nuevo» marks and the space limit (8.4).

A play is counted when the browser asks for the video from its start (no Range, or a
Range starting at byte 0) or downloads it; at most once per user and video every 30 min,
since players ask for the start several times.
"""

from datetime import timedelta

from django.utils import timezone

from videos.http import parse_range
from videos.models import VideoView

REPEAT = timedelta(minutes=30)


def from_start(request, size):
    byte_range = parse_range(request.headers.get("Range"), size)
    return byte_range is None or (byte_range != "invalid" and byte_range[0] == 0)


def register(job, user, now=None):
    """Count a play unless the user played this video in the last 30 minutes."""
    now = now or timezone.now()
    recent = VideoView.objects.filter(video=job, user=user, viewed_at__gte=now - REPEAT)
    if recent.exists():
        return False
    VideoView.objects.create(video=job, user=user, viewed_at=now)
    return True
