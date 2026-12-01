"""Timeline of clips joined by crossfades, rendered frame by frame at a fixed rate."""

from collections.abc import Callable
from dataclasses import dataclass

import cv2
import numpy as np

FPS = 30
DEFAULT_TRANSITION = 0.8  # seconds of crossfade between clips


@dataclass
class Clip:
    """`duration` seconds of video; render(t) returns the BGR frame at local time t.

    fade_in is the crossfade, in seconds, from the previous clip into this one (it
    overlaps the end of the previous clip, so it shortens the total duration).
    """

    duration: float
    render: Callable[[float], np.ndarray]
    fade_in: float = 0.0
    name: str = ""


def still(frame, duration, fade_in=0.0, name=""):
    """A clip showing the same frame all the time."""
    return Clip(duration=duration, render=lambda t: frame, fade_in=fade_in, name=name)


def ease_in_out(x):
    """Smooth 0→1 curve (cosine): no sudden starts or stops in movements."""
    x = min(1.0, max(0.0, x))
    return 0.5 - 0.5 * np.cos(np.pi * x)


class Timeline:
    def __init__(self, fps=FPS):
        self.fps = fps
        self.entries = []  # (start, clip)

    def add(self, clip):
        if clip.duration <= 0:
            raise ValueError("Clip duration must be positive")
        if not self.entries:
            start = 0.0
            clip.fade_in = 0.0
        else:
            previous_start, previous = self.entries[-1]
            fade = min(clip.fade_in, previous.duration, clip.duration)
            # Two consecutive fades must not overlap inside the previous clip.
            fade = min(fade, previous.duration - previous.fade_in)
            clip.fade_in = max(0.0, fade)
            start = previous_start + previous.duration - clip.fade_in
        self.entries.append((start, clip))
        return start

    def extend(self, clips):
        for clip in clips:
            self.add(clip)

    @property
    def duration(self):
        if not self.entries:
            return 0.0
        start, clip = self.entries[-1]
        return start + clip.duration

    @property
    def frame_count(self):
        return round(self.duration * self.fps)

    def start_of(self, index):
        return self.entries[index][0]

    def frame_at(self, t):
        active = [
            (start, clip) for start, clip in self.entries if start <= t < start + clip.duration
        ]
        if not active:  # rounding at the very end
            start, clip = self.entries[-1]
            return clip.render(max(0.0, clip.duration - 1 / self.fps))
        if len(active) == 1:
            start, clip = active[0]
            return clip.render(t - start)
        (start_a, clip_a), (start_b, clip_b) = active[-2], active[-1]
        weight = ease_in_out((t - start_b) / clip_b.fade_in) if clip_b.fade_in else 1.0
        frame_a, frame_b = clip_a.render(t - start_a), clip_b.render(t - start_b)
        return cv2.addWeighted(frame_a, 1.0 - weight, frame_b, weight, 0)

    def frames(self):
        for index in range(self.frame_count):
            yield self.frame_at(index / self.fps)
