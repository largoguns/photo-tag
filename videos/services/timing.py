"""«Ajustar a la música»: how long each element is shown (docs/spec/videos.md, 10.3).

A video's length is linear in the time each element is shown (`hold`), so the hold
that makes the video last as long as the song is solved directly, then kept within the
style's limits and the maximum video length. When the song cannot be matched, the
encoder cuts it with its fade-out.
"""

from django.conf import settings


def natural_seconds(style, selection):
    """Length of the video with the style's default hold."""
    return style.estimate(selection, style.HOLD_SECONDS)


def fit_hold(style, selection, song_seconds, max_seconds=None):
    """Seconds per element so the video lasts about `song_seconds`."""
    max_seconds = max_seconds or settings.VIDEO_MAX_DURATION_SECONDS
    low, high = style.HOLD_LIMITS
    base = style.estimate(selection, 0.0)
    per_second = style.estimate(selection, 1.0) - base  # one second more per element
    if per_second <= 0:
        return style.HOLD_SECONDS
    hold = (song_seconds - base) / per_second
    longest = (max_seconds - base) / per_second  # never beyond the maximum length
    return max(low, min(hold, high, longest))
