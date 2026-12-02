"""«Paso de los años»: a person's aligned faces with crossfades (docs/spec/videos.md, 6.1)."""

from collections import OrderedDict

import cv2
import numpy as np

from catalog.models import Face
from videos.services import color, engine, faces, text
from videos.services.timeline import Clip, ease_in_out

HOLD_SECONDS = 1.5
TRANSITION_SECONDS = 0.8
SMOOTH_ZOOM = 0.04  # «Movimiento suave»: from 100 % to 104 %
CACHE_SIZE = 3  # aligned frames kept in memory (two clips overlap during a fade)
GRADE_SIDE = 480  # images are reduced to this size to learn the colour correction


class _FrameCache:
    """Aligned frames computed on first use; only the last few are kept."""

    def __init__(self, build, size=CACHE_SIZE):
        self.build = build
        self.size = size
        self.frames = OrderedDict()

    def get(self, index):
        if index in self.frames:
            self.frames.move_to_end(index)
            return self.frames[index]
        frame = self.build(index)
        self.frames[index] = frame
        if len(self.frames) > self.size:
            self.frames.popitem(last=False)
        return frame


def _reduced(image):
    scale = min(1.0, GRADE_SIDE / max(image.shape[:2]))
    if scale == 1.0:
        return image
    return cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)


def zoom(frame, factor, center):
    """Zoom into `center` by `factor` (>= 1) at sub-pixel precision."""
    if factor <= 1.0:
        return frame
    cx, cy = center
    matrix = np.array([[factor, 0, (1 - factor) * cx], [0, factor, (1 - factor) * cy]])
    height, width = frame.shape[:2]
    return cv2.warpAffine(frame, matrix, (width, height), flags=cv2.INTER_LINEAR)


def _caption(face, item, show_event):
    from videos.services.sources.person import decade_label

    if item.decade:
        label = decade_label(item.decade)
    else:
        label = item.label or (str(item.year) if item.year else "")
    if show_event:
        photo = face.photo
        event = photo.event_description or (str(photo.event_type) if photo.event_type else "")
        if event:
            label = f"{label} · {event}" if label else event
    return label


class YearsStyle:
    HOLD_SECONDS = HOLD_SECONDS
    HOLD_LIMITS = (0.8, 4.0)  # «Ajustar a la música» (10.3)

    def estimate(self, selection, hold, transition=TRANSITION_SECONDS):
        """Length of the video with `hold` seconds per face (cover and credits included)."""
        from videos.services import montage

        count = len(selection.items)
        return (
            montage.COVER_SECONDS
            + count * (hold + 2 * transition)
            + montage.CREDITS_SECONDS
            - (count + 1) * transition
        )

    def clips(self, selection, ctx):
        hold = float(ctx.option("hold_seconds", HOLD_SECONDS))
        transition = float(ctx.option("transition_seconds", TRANSITION_SECONDS))
        smooth = bool(ctx.option("smooth_motion", True))
        highlight = bool(ctx.option("highlight_face", True))
        show_event = bool(ctx.option("show_event", False))

        items = selection.items
        by_pk = Face.objects.select_related("photo", "photo__event_type").in_bulk(
            [item.pk for item in items]
        )
        missing = [item.pk for item in items if item.pk not in by_pk]
        if missing:
            raise ValueError(f"Faces no longer exist: {missing}")
        grader = color.Grader.fit(
            ctx.option("color", color.NATURAL),
            [_reduced(ctx.load_image(item)) for item in items],
        )
        canvas = ctx.canvas
        points = faces.template(canvas)
        zoom_center = (points[:2, 0].mean(), points[:, 1].mean())

        def build(index):
            item = items[index]
            image = grader.apply(ctx.load_image(item))
            frame = faces.align(image, by_pk[item.pk].landmarks, canvas)
            return faces.highlight(frame, canvas) if highlight else frame

        cache = _FrameCache(build)
        duration = hold + 2 * transition
        clips = []
        for index, item in enumerate(items):
            label = _caption(by_pk[item.pk], item, show_event)
            overlay = text.caption(label, canvas) if label else None

            def render(t, index=index, overlay=overlay):
                frame = cache.get(index)
                if smooth:
                    frame = zoom(frame, 1 + SMOOTH_ZOOM * ease_in_out(t / duration), zoom_center)
                return overlay.apply(frame) if overlay else frame

            clips.append(Clip(duration, render, fade_in=transition, name=f"face-{item.pk}"))
        return clips


engine.register_style("years", YearsStyle())
