"""«Paso de los años»: a person's aligned faces with crossfades (docs/spec/videos.md, 6.1)."""

from collections import OrderedDict

import cv2
import numpy as np

from catalog.models import Face
from videos.services import color, engine, faces, mesh, morph, text
from videos.services.timeline import Clip, ease_in_out

HOLD_SECONDS = 1.5
TRANSITION_SECONDS = 0.8
SMOOTH_ZOOM = 0.04  # «Movimiento suave»: from 100 % to 104 %
# Morphing between faces (6.2): each face stays MORPH_HOLD_SECONDS, then morphs into the
# next one for MORPH_SECONDS.
MORPH_HOLD_SECONDS = 0.6
MORPH_SECONDS = 1.2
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


def _event_text(photo, event_type_id=None):
    """The photo's event for the caption: the one of the video's type, else the first."""
    events = list(photo.events.all())  # prefetched
    chosen = next((e for e in events if e.event_type_id == event_type_id), None)
    chosen = chosen or (events[0] if events else None)
    if chosen is None:
        return ""
    return chosen.description or str(chosen.event_type)


def _age(face):
    """«Tenía 2 años», «Tenía unos 30 años»: the person's age in the photo, or ""
    (life-dates.md)."""
    from catalog.services import life_dates

    when = life_dates.photo_period(face.photo)
    if face.person is None or when is None:
        return ""
    return life_dates.age_caption(
        life_dates.age_range(face.person, when),
        months=life_dates.month_range(face.person, when),
    )


def _caption(face, item, show_event, event_type_id=None, show_age=False):
    from videos.services.sources.person import decade_label

    if item.decade:
        label = decade_label(item.decade)
    else:
        label = item.label or (str(item.year) if item.year else "")
    if show_age:  # the age instead of the year, when both dates are known
        label = _age(face) or label
    if show_event:
        event = _event_text(face.photo, event_type_id)
        if event:
            label = f"{label} · {event}" if label else event
    return label


class YearsStyle:
    HOLD_SECONDS = HOLD_SECONDS
    HOLD_LIMITS = (0.8, 4.0)  # «Ajustar a la música» (10.3)

    @staticmethod
    def default_hold(options):
        return MORPH_HOLD_SECONDS if options.get("morph") else HOLD_SECONDS

    def estimate(self, selection, hold, transition=TRANSITION_SECONDS, options=None):
        """Length of the video with `hold` seconds per face (cover and credits included)."""
        from videos.services import montage

        count = len(selection.items)
        ends = montage.COVER_SECONDS + montage.CREDITS_SECONDS
        if (options or {}).get("morph"):
            # Faces joined by morphs; the first and last fade from the cover / into the credits.
            morph_seconds = float((options or {}).get("morph_seconds", MORPH_SECONDS))
            return ends + count * hold + max(0, count - 1) * morph_seconds
        return ends + count * (hold + 2 * transition) - (count + 1) * transition

    def clips(self, selection, ctx):
        transition = float(ctx.option("transition_seconds", TRANSITION_SECONDS))
        hold = float(ctx.option("hold_seconds", self.default_hold(ctx.options)))
        smooth = bool(ctx.option("smooth_motion", True))
        highlight = bool(ctx.option("highlight_face", True))
        show_event = bool(ctx.option("show_event", False))
        show_age = bool(ctx.option("show_age", False))

        items = selection.items
        by_pk = (
            Face.objects.select_related("photo", "person")
            .prefetch_related("photo__events__event_type")
            .in_bulk([item.pk for item in items])
        )
        chapter_type = ctx.option("chapter_type", None)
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
        overlays = []
        for item in items:
            label = _caption(by_pk[item.pk], item, show_event, chapter_type, show_age)
            overlays.append(text.caption(label, canvas) if label else None)

        def finish(frame, overlay):
            """Highlight and caption go on the final frame (never warped by a morph)."""
            if highlight:
                frame = faces.highlight(frame, canvas)
            return overlay.apply(frame) if overlay else frame

        def aligned(index):
            item = items[index]
            image = grader.apply(ctx.load_image(item))
            return faces.align(image, by_pk[item.pk].landmarks, canvas)

        if ctx.option("morph"):
            return self._morph_clips(
                items, aligned, finish, overlays, hold, transition, smooth, zoom_center, ctx
            )

        cache = _FrameCache(aligned)
        duration = hold + 2 * transition
        clips = []
        for index, item in enumerate(items):

            def render(t, index=index):
                frame = cache.get(index)
                if smooth:
                    frame = zoom(frame, 1 + SMOOTH_ZOOM * ease_in_out(t / duration), zoom_center)
                return finish(frame, overlays[index])

            clips.append(Clip(duration, render, fade_in=transition, name=f"face-{item.pk}"))
        return clips

    def _morph_clips(self, items, aligned, finish, overlays, hold, transition, smooth, center, ctx):
        """Hold on each face, then morph into the next one (6.2).

        A pair of faces where Face Mesh finds no points is joined by a crossfade instead.
        The first face fades in from the cover and the last one out into the credits.
        """
        canvas = ctx.canvas
        morph_seconds = float(ctx.option("morph_seconds", MORPH_SECONDS))
        last = len(items) - 1

        def build(index):
            frame = aligned(index)
            return frame, mesh.face_points(frame, canvas)

        cache = _FrameCache(build)

        def zoom_at(index, t):
            """Zoom factor of a face's hold clip at local time t (the end is the max)."""
            if not smooth:
                return 1.0
            duration = hold + (transition if index in (0, last) else 0)
            return 1 + SMOOTH_ZOOM * ease_in_out(t / duration)

        def end_of(index):
            """Last frame of a face's hold (zoomed) and its points moved by that zoom."""
            frame, points = cache.get(index)
            factor = zoom_at(index, float("inf"))
            if factor == 1.0:
                return frame, points
            frame = zoom(frame, factor, center)
            if points is not None:
                points = factor * (points - center) + center
            return frame, points

        morphs = {}

        def transition_frame(index, t):
            """Morph (or crossfade) from face `index` to face `index + 1` at t in [0, 1]."""
            if index not in morphs:
                morphs.clear()  # one pair at a time: frames are big
                frame_a, points_a = end_of(index)
                frame_b, points_b = cache.get(index + 1)
                if points_a is not None and points_b is not None:
                    morphs[index] = (
                        "morph",
                        morph.Morph(frame_a, points_a, frame_b, points_b, canvas),
                    )
                else:
                    morphs[index] = ("fade", (frame_a, frame_b))
            kind, value = morphs[index]
            if kind == "morph":
                return value.frame(t)
            weight = float(ease_in_out(t))
            return cv2.addWeighted(value[0], 1.0 - weight, value[1], weight, 0)

        clips = []
        for index, item in enumerate(items):
            duration = hold + (transition if index in (0, last) else 0)
            if index == last and last == 0:
                duration = hold + 2 * transition

            def render_hold(t, index=index):
                frame, _ = cache.get(index)
                return finish(zoom(frame, zoom_at(index, t), center), overlays[index])

            fade = transition if index == 0 else 0.0
            clips.append(Clip(duration, render_hold, fade_in=fade, name=f"face-{item.pk}"))
            if index < last:

                def render_morph(t, index=index):
                    frame = transition_frame(index, t / morph_seconds)
                    overlay = overlays[index] if t < morph_seconds / 2 else overlays[index + 1]
                    return finish(frame, overlay)

                clips.append(Clip(morph_seconds, render_morph, name=f"morph-{item.pk}"))
        return clips


engine.register_style("years", YearsStyle())
