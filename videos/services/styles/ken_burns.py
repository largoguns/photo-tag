"""Ken Burns: slow zoom and pan over each photo, ending on its people (docs/spec/videos.md, 6.3).

Coordinates: the photo sits whole on the canvas (contain) over a blurred copy of itself.
A viewport (centre c, zoom z >= 1) of that canvas is shown on each frame. Frames are
composed with one affine warp from a copy of the photo reduced once to its largest size
on screen, with float matrices, so the movement is smooth at sub-pixel precision.
"""

import math
import random
from collections import OrderedDict
from dataclasses import dataclass

import cv2
import numpy as np

from catalog.models import Face
from videos.services import canvas as canvases
from videos.services import color, engine, text
from videos.services.styles.years import _caption
from videos.services.timeline import Clip, ease_in_out

HOLD_SECONDS = 3.0
FAST_HOLD_SECONDS = 2.0  # videos made by hand speed up to this before leaving photos out
TRANSITION_SECONDS = 0.8
MAX_ZOOM = 1.15  # 100 %–115 % (6.3)
ZOOM_OUT_END = 1.05  # zooming out ends slightly closer than the whole photo
FACE_MARGIN = 0.25  # room around the faces rectangle, relative to its size
CACHE_SIZE = 3
GRADE_SIDE = 480


def duration(photos, chapters=0, hold=HOLD_SECONDS, transition=TRANSITION_SECONDS):
    """Length of a Ken Burns video: cover + photos + chapter cards + credits."""
    from videos.services import montage

    photo_clip = hold + 2 * transition
    card_clip = montage.CHAPTER_SECONDS + 2 * transition
    clips = photos + chapters + 1  # every clip after the cover fades in
    return (
        montage.COVER_SECONDS
        + photos * photo_clip
        + chapters * card_clip
        + montage.CREDITS_SECONDS
        - clips * transition
    )


def max_photos(chapters, limit, hold=HOLD_SECONDS):
    """How many photos fit in `limit` seconds with `chapters` chapter cards."""
    base = duration(0, chapters, hold)
    per_photo = duration(1, 0, hold) - duration(0, 0, hold)
    return max(0, int((limit - base + 1e-9) // per_photo))


def pace(photos, chapters, limit, fastest=FAST_HOLD_SECONDS):
    """Seconds per photo so the video fits in `limit`: 3 s, or less down to `fastest`.

    Rounded down to tenths of a second. None when not even `fastest` is enough.
    """
    if photos <= 0 or duration(photos, chapters) <= limit + 1e-9:
        return HOLD_SECONDS
    hold = (limit - duration(photos, chapters, hold=0.0)) / photos
    if hold + 1e-9 < fastest:
        return None
    return max(fastest, math.floor(hold * 10 + 1e-6) / 10)


@dataclass(frozen=True)
class Movement:
    start_zoom: float
    start_center: tuple
    end_zoom: float
    end_center: tuple

    def at(self, s):
        """(zoom, centre) at progress s in [0, 1] (already eased)."""
        zoom = self.start_zoom + (self.end_zoom - self.start_zoom) * s
        cx = self.start_center[0] + (self.end_center[0] - self.start_center[0]) * s
        cy = self.start_center[1] + (self.end_center[1] - self.start_center[1]) * s
        return zoom, (cx, cy)


def viewport(canvas, zoom, center):
    """(x, y, w, h) of the canvas area shown at `zoom` around `center`."""
    w, h = canvas.width / zoom, canvas.height / zoom
    return center[0] - w / 2, center[1] - h / 2, w, h


def clamp_center(canvas, zoom, center):
    """Move `center` so the viewport stays inside the canvas."""
    half_w, half_h = canvas.width / (2 * zoom), canvas.height / (2 * zoom)
    cx = min(max(center[0], half_w), canvas.width - half_w)
    cy = min(max(center[1], half_h), canvas.height - half_h)
    return cx, cy


def faces_rect(boxes, photo_size, canvas):
    """Rectangle around the face boxes (photo pixels), in canvas pixels, with margin."""
    if not boxes:
        return None
    x, y, w, h = canvases.contain_rect(photo_size, canvas)
    scale = w / photo_size[0]
    x0 = min(b[0] for b in boxes)
    y0 = min(b[1] for b in boxes)
    x1 = max(b[0] + b[2] for b in boxes)
    y1 = max(b[1] + b[3] for b in boxes)
    margin_x, margin_y = FACE_MARGIN * (x1 - x0), FACE_MARGIN * (y1 - y0)
    left = x + (x0 - margin_x) * scale
    top = y + (y0 - margin_y) * scale
    right = x + (x1 + margin_x) * scale
    bottom = y + (y1 + margin_y) * scale
    # Never beyond the photo itself.
    left, top = max(left, x), max(top, y)
    right, bottom = min(right, x + w), min(bottom, y + h)
    return left, top, right - left, bottom - top


def plan(canvas, target_rect, index, seed):
    """Movement of one photo. Even positions zoom in, odd ones zoom out.

    Both end centred on target_rect (the faces), as close as the rectangle allows while
    fitting whole. Without faces, the end point is the centre or a third, at random.
    """
    middle = (canvas.width / 2, canvas.height / 2)
    if target_rect:
        x, y, w, h = target_rect
        target = (x + w / 2, y + h / 2)
        fit = min(canvas.width / max(w, 1), canvas.height / max(h, 1))
    else:
        thirds = [middle] + [
            (canvas.width * fx, canvas.height * fy)
            for fx in (1 / 3, 2 / 3)
            for fy in (1 / 3, 2 / 3)
        ]
        target = random.Random(seed).choice(thirds)
        fit = MAX_ZOOM
    fit = max(1.0, fit)

    if index % 2 == 0:  # closer
        end_zoom = min(MAX_ZOOM, fit)
        return Movement(1.0, middle, end_zoom, clamp_center(canvas, end_zoom, target))
    # farther: from the opposite side, slightly zoomed in, to the people
    end_zoom = min(ZOOM_OUT_END, fit)
    opposite = (2 * middle[0] - target[0], 2 * middle[1] - target[1])
    start = clamp_center(canvas, MAX_ZOOM, opposite)
    return Movement(MAX_ZOOM, start, end_zoom, clamp_center(canvas, end_zoom, target))


def _view_matrix(canvas, zoom, center):
    """Affine canvas → frame for a viewport."""
    return np.array(
        [
            [zoom, 0.0, canvas.width / 2 - zoom * center[0]],
            [0.0, zoom, canvas.height / 2 - zoom * center[1]],
        ]
    )


@dataclass
class Prepared:
    photo: np.ndarray  # the photo reduced to its size on screen at MAX_ZOOM
    rect: tuple  # where the whole photo sits on the canvas
    background: np.ndarray


def prepare(image, canvas):
    rect = canvases.contain_rect((image.shape[1], image.shape[0]), canvas)
    width = max(1, round(rect[2] * MAX_ZOOM))
    height = max(1, round(rect[3] * MAX_ZOOM))
    interpolation = cv2.INTER_AREA if width < image.shape[1] else cv2.INTER_LINEAR
    photo = cv2.resize(image, (width, height), interpolation=interpolation)
    background = canvases.blurred(image, canvas, darken=0.15)
    return Prepared(photo, rect, background)


def compose(prepared, canvas, zoom, center):
    view = _view_matrix(canvas, zoom, center)
    frame = cv2.warpAffine(
        prepared.background,
        view,
        canvas.size,
        flags=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_REFLECT,
    )
    x, y, w, _ = prepared.rect
    k = w / prepared.photo.shape[1]  # reduced photo → canvas
    placement = np.array([[k, 0.0, x], [0.0, k, y], [0.0, 0.0, 1.0]])
    matrix = view @ placement
    cv2.warpAffine(
        prepared.photo,
        matrix,
        canvas.size,
        dst=frame,
        flags=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_TRANSPARENT,
    )
    return frame


def _reduced(image):
    scale = min(1.0, GRADE_SIDE / max(image.shape[:2]))
    if scale == 1.0:
        return image
    return cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)


class _Cache:
    def __init__(self, build, size=CACHE_SIZE):
        self.build, self.size, self.items = build, size, OrderedDict()

    def get(self, index):
        if index in self.items:
            self.items.move_to_end(index)
            return self.items[index]
        value = self.items[index] = self.build(index)
        if len(self.items) > self.size:
            self.items.popitem(last=False)
        return value


def _chapter_type_name(pk):
    """Event type name for chapter titles, in the active (site) language."""
    from catalog.models import EventType

    event_type = EventType.objects.filter(pk=pk).first() if pk else None
    return str(event_type) if event_type else ""


def _chapter_clip(item, type_name, ctx, transition):
    """Card «Navidad 1985» over the chapter's first photo, visible 1.5 s (6.4)."""
    from videos.services import montage
    from videos.services.sources.theme import chapter_title

    title = chapter_title(item.chapter, type_name).strip()
    return montage.chapter_card(
        title,
        ctx,
        ctx.load_image(item),
        duration=montage.CHAPTER_SECONDS + 2 * transition,
    )


def _chapter_starts(items):
    return sum(
        1
        for index, item in enumerate(items)
        if item.chapter and (index == 0 or items[index - 1].chapter != item.chapter)
    )


class KenBurnsStyle:
    HOLD_SECONDS = HOLD_SECONDS
    HOLD_LIMITS = (2.0, 6.0)  # «Ajustar a la música» (10.3)

    @staticmethod
    def default_hold(options):
        """The pace chosen when the job was made (3 s, or less so every photo fits)."""
        return float(options.get("hold_seconds") or HOLD_SECONDS)

    def estimate(self, selection, hold, transition=TRANSITION_SECONDS, options=None):
        """Length of the video with `hold` seconds per photo (cards and credits included)."""
        items = selection.items
        return duration(len(items), _chapter_starts(items), hold, transition)

    def clips(self, selection, ctx):
        hold = self.default_hold(ctx.options)
        transition = float(ctx.option("transition_seconds", TRANSITION_SECONDS))
        show_year = bool(ctx.option("show_year", False))
        canvas = ctx.canvas
        items = selection.items

        boxes = {}
        for face in Face.objects.filter(
            photo_id__in=[item.pk for item in items], status=Face.Status.ACTIVE
        ).only("pk", "photo_id", "x", "y", "w", "h"):
            boxes.setdefault(face.photo_id, []).append(face)
        grader = color.Grader.fit(
            ctx.option("color", color.NATURAL), [_reduced(ctx.load_image(item)) for item in items]
        )

        def build(index):
            image = grader.apply(ctx.load_image(items[index]))
            return prepare(image, canvas), (image.shape[1], image.shape[0])

        cache = _Cache(build)
        duration = hold + 2 * transition
        chapter_name = _chapter_type_name(ctx.option("chapter_type"))
        clips = []
        for index, item in enumerate(items):
            if item.chapter and (index == 0 or items[index - 1].chapter != item.chapter):
                clips.append(_chapter_clip(item, chapter_name, ctx, transition))
            faces = boxes.get(item.pk, [])
            if item.focus:
                faces = [face for face in faces if face.pk == item.focus] or faces
            face_boxes = [(f.x, f.y, f.w, f.h) for f in faces]
            label = _caption(None, item, show_event=False) if show_year else ""
            overlay = text.caption(label, canvas) if label else None

            def render(t, index=index, item=item, face_boxes=face_boxes, overlay=overlay):
                prepared, size = cache.get(index)
                movement = plan(canvas, faces_rect(face_boxes, size, canvas), index, item.pk)
                zoom, center = movement.at(ease_in_out(t / duration))
                frame = compose(prepared, canvas, zoom, center)
                return overlay.apply(frame) if overlay else frame

            clips.append(Clip(duration, render, fade_in=transition, name=f"photo-{item.pk}"))
        return clips


engine.register_style("ken_burns", KenBurnsStyle())
