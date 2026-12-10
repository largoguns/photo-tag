"""The video of a narrated anecdote (docs/spec/anecdote-videos.md, section 3), in one of
two styles, kept in the job's `options["style"]`:

- story (the default, docs/spec/anecdotes.md story mode):
    Portada (4 s)  →  Narración (la voz + 1 s)  →  Final (4 s)  →  Créditos
  Nothing hidden: the title on the cover, the photos as they are, the voice as it was told
  and the whole text in the subtitles; at the end, the protagonists' faces and names.
- riddle (only with ANECDOTE_GAME=true):
    Portada (4 s)  →  Narración (la voz + 1 s)  →  Pausa (cuenta atrás)  →  Solución  →  Créditos
  Nothing gives the protagonists away before the answer: their faces are blurred in the
  cover and the narration, their names are covered by a beep in the voice and hidden as
  «███» in the subtitles. The music goes down under the voice with an envelope computed from
the words (we know when there is talking), not detected in the signal.

Frames are rendered with the common timeline (videos/services/timeline.py) and the audio
is mixed apart, in a WAV the encoder only has to compress.
"""

import logging
import math
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np
from django.conf import settings
from django.utils.translation import gettext as _

from catalog.models import Anecdote, Face, Photo, PhotoVariant
from videos.services import canvas as canvases
from videos.services import encoder, engine, text
from videos.services.sources import anecdote as source
from videos.services.styles import ken_burns
from videos.services.timeline import Clip, Timeline, ease_in_out, still

logger = logging.getLogger("videos")

COVER_SECONDS = 4.0
FADE = 0.6
NARRATION_TAIL = source.NARRATION_TAIL
MAX_HOLD = 12.0  # one photo stays at most 12 s; beyond that they repeat (3.1)
SOLUTION_INTRO = 1.0  # «Fueron…»
SOLUTION_PER_FACE = 1.5
SOLUTION_HOLD = 1.0
REVEAL_SECONDS = 4.0
CREDITS_SECONDS = 3.0
ENDING_SECONDS = 4.0  # story: the last photo with the protagonists
STORY, RIDDLE = "story", "riddle"
STYLES = (STORY, RIDDLE)
FACE_GROW = 0.30  # the blurred box: the face box 30 % bigger, with a soft edge (3.3)
SAMPLE_RATE = 48000
# The tone over the protagonists' names (3.3): a fifth, soft, with a slight tremolo.
TONE_HZ = (520, 780)
TONE_DBFS = -30  # RMS of the whole tone
TONE_RAMP = 0.04
TREMOLO_HZ = 6
TREMOLO_DEPTH = 0.2
TICK_HZ = 1500
TICK_DBFS = -24  # peak: the countdown must not cover the music
MUSIC_RMS_DBFS = -18  # the music's normal level
MUSIC_CROSSFADE = 2.0
MUSIC_FADE_IN = 1.0
# Under the voice (3.5): the music goes down 14 dB in the voice zones (words closer than
# 0.8 s joined, 0.2 s before and 0.4 s after), in 0.3 s, and back up in 0.6 s.
MUSIC_UNDER_VOICE_DB = -14
VOICE_JOIN = 0.8
VOICE_BEFORE = 0.2
VOICE_AFTER = 0.4
DUCK_DOWN = 0.3
DUCK_UP = 0.6
# Without words (an old video): voice where 50 ms windows are above −40 dBFS.
VOICE_WINDOW = 0.05
VOICE_DBFS = -40
FFMPEG_TIMEOUT = 600


# ---------------------------------------------------------------------------
# What the video is made of
# ---------------------------------------------------------------------------


def default_style():
    """story, or riddle with the anecdote game on."""
    from catalog.services import anecdotes

    return RIDDLE if anecdotes.game_enabled() else STORY


def style_of(options):
    """The style a job was (or will be) made with; jobs from before the styles: riddle."""
    style = (options or {}).get("style")
    return style if style in STYLES else RIDDLE


@dataclass
class Plan:
    anecdote: Anecdote
    question: str
    era: str
    teller: str
    protagonists: list
    items: list  # photo items of the narration
    voice: Path | None
    seconds: float  # of the voice
    subtitles: list = field(default_factory=list)
    beeps: list = field(default_factory=list)
    pause: int = 5
    voice_spans: list | None = None  # (start, end) of each word; None: detect in the voice
    notice: str = ""  # for the job: e.g. too many names covered
    style: str = RIDDLE

    @property
    def story(self):
        return self.style == STORY


def make_plan(job):
    from catalog.services import narration, story_storage

    anecdote = Anecdote.objects.select_related("author", "told_by").get(pk=job.anecdote_id)
    protagonists = list(anecdote.protagonists.all())
    alignment = narration.alignment_for(anecdote)
    style = style_of(job.options)
    story = style == STORY
    if story:
        from catalog.services import anecdote_title

        question = anecdote_title.shown(anecdote)
    else:
        question = source.question_for(anecdote) or _("¿Quiénes son?")
    if anecdote.told_by_id:
        teller = anecdote.told_by.shown_name
    else:
        teller = anecdote.author.get_display_name() if anecdote.author else ""
    voice = story_storage.path(anecdote.narration_key) if anecdote.narration_key else None
    beeps = (
        []
        if story
        else narration.beeps(alignment, anecdote.text, protagonists, anecdote_id=anecdote.pk)
    )
    seconds = float(anecdote.narration_seconds or alignment.seconds or 0)
    words = [(float(w["s"]), float(w["e"])) for w in alignment.words]
    return Plan(
        anecdote=anecdote,
        question=question,
        era=anecdote.era_label,
        teller=teller,
        protagonists=protagonists,
        items=[engine.Item.from_json(data) for data in job.items or []],
        voice=voice,
        seconds=seconds,
        subtitles=narration.subtitles(alignment, anecdote.text, protagonists, masked=not story),
        beeps=beeps,
        pause=0
        if story
        else int((job.options or {}).get("pause") or settings.ANECDOTE_VIDEO_PAUSE_SECONDS),
        voice_spans=words or None,
        notice="" if story else narration.beeps_notice(beeps, seconds),
        style=style,
    )


def solution_seconds(count):
    return SOLUTION_INTRO + SOLUTION_PER_FACE * count + SOLUTION_HOLD + REVEAL_SECONDS


def total_seconds(voice_seconds, protagonists, pause, style=RIDDLE):
    """The length of the video (fades between parts overlap)."""
    narration = FADE + voice_seconds + NARRATION_TAIL
    if style == STORY:
        parts = [COVER_SECONDS, narration, ENDING_SECONDS, CREDITS_SECONDS]
    else:
        parts = [COVER_SECONDS, narration, pause, solution_seconds(protagonists), CREDITS_SECONDS]
    return sum(parts) - FADE * (len(parts) - 1)


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------


def load_photo(item):
    """A photo of the video: its colorized version when the original is black and white
    and has one, else the photo itself."""
    from catalog.services import variant_storage

    photo = Photo.objects.filter(pk=item.pk).only("color_mode").first()
    if photo is not None and photo.color_mode in (
        Photo.ColorMode.GRAYSCALE,
        Photo.ColorMode.SEPIA,
        Photo.ColorMode.TINTED,
    ):
        variant = (
            PhotoVariant.objects.filter(photo_id=item.pk, kind=PhotoVariant.Kind.COLORIZED)
            .order_by("-created_at")
            .first()
        )
        if variant is not None:
            image = cv2.imread(str(variant_storage.path(variant.image_key)), cv2.IMREAD_COLOR)
            if image is not None:
                return image
    return engine.load_item_image(item)


def _boxes(photo_ids, person_ids):
    """{photo pk: [(x, y, w, h, person pk)]} of the active faces (photo pixels)."""
    found = {}
    for face in Face.objects.filter(photo_id__in=photo_ids, status=Face.Status.ACTIVE).only(
        "photo_id", "person_id", "x", "y", "w", "h"
    ):
        found.setdefault(face.photo_id, []).append((face.x, face.y, face.w, face.h, face.person_id))
    return found


def blur_faces(image, boxes, photo_width):
    """`image` with each box (photo pixels) blurred: a strong gaussian on the box made 30 %
    bigger, with a soft edge. A box cut by the border is blurred where it shows."""
    out = image.copy()
    scale = image.shape[1] / photo_width if photo_width else 1.0
    height, width = image.shape[:2]
    for x, y, w, h in boxes:
        grow_x, grow_y = w * FACE_GROW / 2, h * FACE_GROW / 2
        x0, y0 = (x - grow_x) * scale, (y - grow_y) * scale
        x1, y1 = (x + w + grow_x) * scale, (y + h + grow_y) * scale
        size = max(x1 - x0, y1 - y0)
        if size < 2:
            continue
        feather = max(2.0, 0.12 * size)
        left, top = max(0, int(x0 - 2 * feather)), max(0, int(y0 - 2 * feather))
        right = min(width, int(math.ceil(x1 + 2 * feather)))
        bottom = min(height, int(math.ceil(y1 + 2 * feather)))
        if right - left < 2 or bottom - top < 2:
            continue
        region = out[top:bottom, left:right].astype(np.float32)
        sigma = max(4.0, size / 6)
        veiled = cv2.GaussianBlur(region, (0, 0), sigma)
        veiled = cv2.GaussianBlur(veiled, (0, 0), sigma)
        mask = np.zeros(region.shape[:2], np.float32)
        center = ((x0 + x1) / 2 - left, (y0 + y1) / 2 - top)
        axes = (max(1.0, (x1 - x0) / 2), max(1.0, (y1 - y0) / 2))
        cv2.ellipse(
            mask,
            (round(center[0]), round(center[1])),
            (round(axes[0]), round(axes[1])),
            0,
            0,
            360,
            1.0,
            -1,
        )
        mask = cv2.GaussianBlur(mask, (0, 0), feather)[..., None]
        out[top:bottom, left:right] = (region * (1 - mask) + veiled * mask).astype(np.uint8)
    return out


# ---------------------------------------------------------------------------
# Frames
# ---------------------------------------------------------------------------


def _lines_card(background, lines, canvas):
    frame = canvases.backdrop(background, canvas) if background is not None else canvas.blank(18)
    return text.render(lines, canvas).apply(frame)


def _subtitle_overlay(value, canvas):
    """White text with a subtle outline over a translucent band (3.4)."""
    size = max(18, round(canvas.height * 0.045))
    overlay = text.render(
        [text.Line(value, size)], canvas, align="center", anchor="bottom", margin=0.05
    )
    top = max(0, overlay.y - size // 3)

    def apply(frame):
        frame = frame.copy()
        band = frame[top:]
        frame[top:] = (band.astype(np.float32) * 0.55).astype(np.uint8)
        return overlay.apply(frame)

    return apply


def photo_plan(count, seconds):
    """[(item index, start, duration)] of the narration: every photo the same time; with
    too few, each stays up to 12 s and then they repeat with another framing."""
    if count <= 0:
        return []
    slots = count
    if seconds / count > MAX_HOLD:
        slots = math.ceil(seconds / MAX_HOLD)
    duration = seconds / slots
    return [(index % count, index * duration, duration) for index in range(slots)]


class _Photos:
    """The narration's photos, loaded once, blurred and prepared for Ken Burns."""

    def __init__(self, items, ctx, protagonist_ids, blur=True):
        self.items = items
        self.ctx = ctx
        self.blur = blur  # the story style shows the faces
        self.protagonists = set(protagonist_ids)
        photos = Photo.objects.in_bulk([item.pk for item in items])
        self.widths = {pk: photo.width for pk, photo in photos.items()}
        self.faces = _boxes([item.pk for item in items], protagonist_ids)
        self.cache = ken_burns._Cache(self._build, size=4)
        self.blurred_cache = {}

    def boxes(self, item, only_protagonists=True):
        rows = self.faces.get(item.pk, [])
        if only_protagonists:
            rows = [r for r in rows if r[4] in self.protagonists]
        return [r[:4] for r in rows]

    def image(self, index, blurred=True):
        item = self.items[index]
        blurred = blurred and self.blur
        key = (index, blurred)
        if key not in self.blurred_cache:
            image = self.ctx.load_image(item)
            if blurred:
                width = self.widths.get(item.pk) or image.shape[1]
                image = blur_faces(image, self.boxes(item), width)
            if len(self.blurred_cache) > 6:
                self.blurred_cache.pop(next(iter(self.blurred_cache)))
            self.blurred_cache[key] = image
        return self.blurred_cache[key]

    def _build(self, index):
        image = self.image(index)
        return ken_burns.prepare(image, self.ctx.canvas), (image.shape[1], image.shape[0])

    def frame(self, index, movement_index, progress):
        item = self.items[index]
        prepared, size = self.cache.get(index)
        width = self.widths.get(item.pk) or size[0]
        scale = size[0] / width
        boxes = [(x * scale, y * scale, w * scale, h * scale) for x, y, w, h in self.boxes(item)]
        if not boxes:
            boxes = [
                (x * scale, y * scale, w * scale, h * scale)
                for x, y, w, h in self.boxes(item, only_protagonists=False)
            ]
        canvas = self.ctx.canvas
        movement = ken_burns.plan(
            canvas, ken_burns.faces_rect(boxes, size, canvas), movement_index, item.pk
        )
        zoom, center = movement.at(ease_in_out(progress))
        return ken_burns.compose(prepared, canvas, zoom, center)


def cover_clip(plan, photos, ctx):
    """The question (riddle) or the title (story) over the first photo, blurred and
    darkened; the era and, in a story, who tells it."""
    canvas = ctx.canvas
    short = canvas.short_side
    lines = [text.Line(plan.question, short // 11, bold=True)]
    if plan.era:
        lines.append(text.Line(plan.era, short // 22, color=text.SOFT_WHITE))
    if plan.story and plan.teller:
        told = _("Contada por %(name)s") % {"name": plan.teller}
        lines.append(text.Line(told, short // 24, color=text.SOFT_WHITE))
    background = photos.image(0) if plan.items else None
    return still(_lines_card(background, lines, canvas), COVER_SECONDS, name="cover")


def narration_clip(plan, photos, ctx):
    """Ken Burns of the photos (blurred faces in a riddle) with fades of 0.6 s, and the
    subtitles. The voice starts when the fade from the cover ends."""
    duration = FADE + plan.seconds + NARRATION_TAIL
    slots = photo_plan(len(plan.items), duration)
    overlays = [(s.start, s.end, _subtitle_overlay(s.text, ctx.canvas)) for s in plan.subtitles]

    def photo_at(slot_index, t):
        index, start, length = slots[slot_index]
        progress = (t - start) / (length + FADE)
        return photos.frame(index, slot_index, min(1.0, max(0.0, progress)))

    def render(t):
        current = 0
        for position, (_index, start, _length) in enumerate(slots):
            if start <= t:
                current = position
        frame = photo_at(current, t)
        start = slots[current][1]
        if current > 0 and t - start < FADE:
            weight = ease_in_out((t - start) / FADE)
            frame = cv2.addWeighted(photo_at(current - 1, t), 1 - weight, frame, weight, 0)
        voice_time = t - FADE
        for begin, end, apply in overlays:
            if begin <= voice_time < end:
                frame = apply(frame)
                break
        return frame

    return Clip(duration, render, fade_in=FADE, name="narration")


def _ring(frame, center, radius, fraction, thickness):
    cv2.circle(frame, center, radius, (90, 90, 90), thickness, cv2.LINE_AA)
    if fraction > 0:
        cv2.ellipse(
            frame,
            center,
            (radius, radius),
            -90,
            0,
            -360 * fraction,
            (255, 255, 255),
            thickness,
            cv2.LINE_AA,
        )
    return frame


def pause_clip(plan, photos, ctx):
    """The question again, «¿Ya lo sabes?» and a countdown with a ring that empties."""
    canvas = ctx.canvas
    short = canvas.short_side
    background = photos.image(0) if plan.items else None
    base = canvases.backdrop(background, canvas) if background is not None else canvas.blank(18)
    top = text.render(
        [
            text.Line(plan.question, short // 13, bold=True),
            text.Line(_("¿Ya lo sabes?"), short // 22, color=text.SOFT_WHITE),
        ],
        canvases.Canvas(canvas.width, canvas.height // 2),
    )
    base = top.apply(base)
    radius = short // 9
    center = (canvas.width // 2, canvas.height * 3 // 4 - radius // 4)
    numbers = {}

    def number(value):
        if value not in numbers:
            overlay = text.render([text.Line(str(value), radius, bold=True)], canvas)
            overlay.x = center[0] - overlay.alpha.shape[1] // 2
            overlay.y = center[1] - overlay.alpha.shape[0] // 2
            numbers[value] = overlay
        return numbers[value]

    pause = plan.pause

    def render(t):
        value = max(1, min(pause, pause - int(t)))
        fraction = 1.0 - (t - int(t))
        frame = _ring(base.copy(), center, radius, fraction, max(3, short // 120))
        return number(value).apply(frame)

    return Clip(float(pause), render, fade_in=FADE, name="pause")


def best_faces(protagonists, era_range):
    """{person pk: Face}: the biggest face of the era, else of any time."""
    found = {}
    for person in protagonists:
        faces = Face.objects.filter(
            person=person,
            status=Face.Status.ACTIVE,
            photo__discarded=False,
            photo__scan__reviewed=True,
        ).select_related("photo")
        chosen = None
        if era_range:
            in_era = [
                f
                for f in faces
                if f.photo.date_value and era_range[0] <= f.photo.date_value.year <= era_range[1]
            ]
            chosen = max(in_era, key=lambda f: f.w * f.h, default=None)
        chosen = chosen or max(faces, key=lambda f: f.w * f.h, default=None)
        if chosen is not None:
            found[person.pk] = chosen
    return found


def _round_face(image, face, photo_width, diameter):
    scale = image.shape[1] / photo_width if photo_width else 1.0
    side = max(face.w, face.h) * 1.6 * scale
    cx, cy = (face.x + face.w / 2) * scale, (face.y + face.h / 2) * scale
    x0, y0 = int(max(0, cx - side / 2)), int(max(0, cy - side / 2))
    x1 = int(min(image.shape[1], cx + side / 2))
    y1 = int(min(image.shape[0], cy + side / 2))
    crop = image[y0:y1, x0:x1]
    if crop.size == 0:
        return None
    return cv2.resize(crop, (diameter, diameter), interpolation=cv2.INTER_AREA)


class _Portraits:
    """The protagonists' faces in circles, in a centred row, each with its name under it
    (the best face of the era, 3.2)."""

    def __init__(self, plan, ctx, diameter_share, top_at):
        canvas = ctx.canvas
        short = canvas.short_side
        count = len(plan.protagonists)
        faces = best_faces(plan.protagonists, source._era_range(plan.anecdote))
        gap = short // 30
        diameter = int(
            min(short * diameter_share, (canvas.width * 0.9 - gap * (count - 1)) / max(1, count))
        )
        self.diameter = diameter = max(60, diameter)
        row = count * diameter + (count - 1) * gap
        left = (canvas.width - row) // 2
        self.top = top = top_at(diameter)
        self.items = []
        for index, person in enumerate(plan.protagonists):
            x = left + index * (diameter + gap)
            face = faces.get(person.pk)
            circle = None
            if face is not None:
                try:
                    image = ctx.load_image(engine.Item(engine.PHOTO, face.photo_id))
                    circle = _round_face(image, face, face.photo.width, diameter)
                except (FileNotFoundError, OSError):
                    circle = None
            name_size = max(16, short // 30)
            name = text.render([text.Line(person.shown_name, name_size, bold=True)], canvas)
            name.x = x + diameter // 2 - name.alpha.shape[1] // 2
            name.y = top + diameter + name_size // 3
            self.items.append((x, circle, name))
        mask = np.zeros((diameter, diameter), np.float32)
        cv2.circle(mask, (diameter // 2, diameter // 2), diameter // 2 - 1, 1.0, -1, cv2.LINE_AA)
        self.mask = mask[..., None]

    def apply(self, frame, shown=None):
        top, diameter, mask = self.top, self.diameter, self.mask
        for x, circle, name in self.items[: len(self.items) if shown is None else max(0, shown)]:
            if circle is not None:
                region = frame[top : top + diameter, x : x + diameter].astype(np.float32)
                if region.shape[:2] == circle.shape[:2]:
                    blended = region * (1 - mask) + circle.astype(np.float32) * mask
                    frame[top : top + diameter, x : x + diameter] = blended.astype(np.uint8)
            else:
                cv2.circle(
                    frame,
                    (x + diameter // 2, top + diameter // 2),
                    diameter // 2,
                    (70, 70, 70),
                    -1,
                    cv2.LINE_AA,
                )
            frame = name.apply(frame)
        return frame


def solution_clip(plan, photos, ctx):
    """«Fueron…», the faces in circles with their names one by one, then the related (or
    first) photo without blur and a soft zoom."""
    canvas = ctx.canvas
    short = canvas.short_side
    count = len(plan.protagonists)
    background = photos.image(0, blurred=False) if plan.items else None
    base = canvases.backdrop(background, canvas) if background is not None else canvas.blank(18)
    intro = text.render([text.Line(_("Fueron…"), short // 12, bold=True)], canvas)
    portraits = _Portraits(
        plan, ctx, 0.28, lambda diameter: canvas.height // 2 - diameter // 2 - short // 20
    )

    def faces_frame(t):
        shown = int((t - SOLUTION_INTRO) / SOLUTION_PER_FACE) + 1
        return portraits.apply(base.copy(), shown)

    reveal_from = SOLUTION_INTRO + SOLUTION_PER_FACE * count + SOLUTION_HOLD
    reveal = None
    if background is not None:
        reveal = ken_burns.prepare(background, canvas)

    def render(t):
        if t < SOLUTION_INTRO:
            return intro.apply(base)
        if t < reveal_from or reveal is None:
            return faces_frame(t)
        progress = ease_in_out((t - reveal_from) / REVEAL_SECONDS)
        zoom = 1.0 + 0.08 * progress
        middle = (canvas.width / 2, canvas.height / 2)
        return ken_burns.compose(reveal, canvas, zoom, middle)

    return Clip(solution_seconds(count), render, fade_in=FADE, name="solution")


def ending_clip(plan, photos, ctx):
    """Story: the last photo, still with a very soft zoom, and the protagonists at the
    bottom (faces in circles with their names), all at once."""
    canvas = ctx.canvas
    short = canvas.short_side
    prepared = None
    if plan.items:
        prepared = ken_burns.prepare(photos.image(len(plan.items) - 1, blurred=False), canvas)
    portraits = None
    if plan.protagonists:
        portraits = _Portraits(
            plan,
            ctx,
            0.18,
            lambda diameter: canvas.height - diameter - max(16, short // 30) * 2 - short // 16,
        )
    shade = np.linspace(0.0, 0.6, canvas.height // 2, dtype=np.float32)[:, None, None]
    middle = (canvas.width / 2, canvas.height / 2)

    def render(t):
        if prepared is None:
            frame = canvas.blank(18)
        else:
            zoom = 1.0 + 0.04 * ease_in_out(min(1.0, t / ENDING_SECONDS))
            frame = ken_burns.compose(prepared, canvas, zoom, middle).copy()
        if portraits is not None:
            # A soft dark gradient at the bottom, so the names read over any photo.
            bottom = frame[canvas.height - len(shade) :].astype(np.float32)
            frame[canvas.height - len(shade) :] = (bottom * (1 - shade)).astype(np.uint8)
            frame = portraits.apply(frame)
        return frame

    return Clip(ENDING_SECONDS, render, fade_in=FADE, name="ending")


def credits_clip(plan, photos, ctx, music=None):
    canvas = ctx.canvas
    short = canvas.short_side
    lines = []
    if plan.teller:
        lines.append(
            text.Line(_("Contada por %(name)s") % {"name": plan.teller}, short // 18, bold=True)
        )
    if plan.era:
        lines.append(text.Line(plan.era, short // 28, color=text.SOFT_WHITE))
    if music:
        song = _("Música: %(title)s — %(artist)s") % {
            "title": music.get("title", ""),
            "artist": music.get("artist", ""),
        }
        lines.append(text.Line(song, short // 34, color=text.SOFT_WHITE))
        if music.get("license"):
            lines.append(text.Line(music["license"], short // 40, color=text.SOFT_WHITE))
    lines.append(text.Line(_("Creado con PhotoTag"), short // 30, color=text.SOFT_WHITE))
    background = photos.image(0, blurred=False) if plan.items else None
    return still(
        _lines_card(background, lines, canvas), CREDITS_SECONDS, fade_in=FADE, name="credits"
    )


@dataclass
class Marks:
    voice_start: float
    pause_start: float
    reveal_at: float
    credits_start: float
    notice: str = ""


def marks_for(plan):
    """The same Marks as `build`, from the parts' lengths only (no image is rendered):
    remixing the audio of an existing video needs them (4)."""
    cover_end = COVER_SECONDS
    narration_start = cover_end - FADE
    narration_end = narration_start + FADE + plan.seconds + NARRATION_TAIL
    if plan.story:
        ending_start = narration_end - FADE
        return Marks(
            voice_start=narration_start + FADE,
            pause_start=0.0,
            reveal_at=0.0,  # no solution: nothing marks it as seen
            credits_start=ending_start + ENDING_SECONDS - FADE,
        )
    pause_start = narration_end - FADE
    solution_start = pause_start + plan.pause - FADE
    credits_start = solution_start + solution_seconds(len(plan.protagonists)) - FADE
    return Marks(
        voice_start=narration_start + FADE,
        pause_start=pause_start + FADE,
        reveal_at=solution_start + FADE,
        credits_start=credits_start,
    )


def build(plan, ctx, music=None):
    """The timeline and when each part starts (for the audio and «visto»)."""
    photos = _Photos(plan.items, ctx, [p.pk for p in plan.protagonists], blur=not plan.story)
    timeline = Timeline()
    timeline.add(cover_clip(plan, photos, ctx))
    narration_start = timeline.add(narration_clip(plan, photos, ctx))
    if plan.story:
        timeline.add(ending_clip(plan, photos, ctx))
        credits_start = timeline.add(credits_clip(plan, photos, ctx, music))
        marks = Marks(
            voice_start=narration_start + FADE,
            pause_start=0.0,
            reveal_at=0.0,
            credits_start=credits_start,
        )
        return timeline, marks
    pause_start = timeline.add(pause_clip(plan, photos, ctx))
    solution_start = timeline.add(solution_clip(plan, photos, ctx))
    credits_start = timeline.add(credits_clip(plan, photos, ctx, music))
    marks = Marks(
        voice_start=narration_start + FADE,
        pause_start=pause_start + FADE,
        reveal_at=solution_start + FADE,
        credits_start=credits_start,
    )
    return timeline, marks


# ---------------------------------------------------------------------------
# Sound (3.5)
# ---------------------------------------------------------------------------


def decode(path, seconds=None):
    """Mono float32 samples at 48 kHz of any audio file."""
    args = [settings.FFMPEG_PATH, "-v", "error", "-nostdin", "-i", str(path)]
    if seconds:
        args += ["-t", f"{seconds:.3f}"]
    args += ["-vn", "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "f32le", "-"]
    result = subprocess.run(args, capture_output=True, timeout=FFMPEG_TIMEOUT, check=False)
    if result.returncode != 0:
        raise encoder.EncoderError(result.stderr.decode(errors="replace")[-500:])
    return np.frombuffer(result.stdout, dtype=np.float32).copy()


def write_wav(path, samples):
    import wave

    data = np.clip(samples, -1.0, 1.0)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(SAMPLE_RATE)
        handle.writeframes((data * 32767).astype(np.int16).tobytes())
    return path


def _ramp(length):
    return np.linspace(0.0, 1.0, max(1, length), dtype=np.float32)


def name_tone(length):
    """`length` samples of the tone that covers a name: 520 + 780 Hz with a 6 Hz tremolo
    (±20 %), at −30 dBFS RMS."""
    times = np.arange(length, dtype=np.float32) / SAMPLE_RATE
    tone = sum(np.sin(2 * np.pi * hz * times) for hz in TONE_HZ)
    tone = tone * (1 + TREMOLO_DEPTH * np.sin(2 * np.pi * TREMOLO_HZ * times))
    # Two sines of amplitude A add up to an RMS of A; the tremolo adds √(1 + d²/2).
    amplitude = 10 ** (TONE_DBFS / 20) / math.sqrt(1 + TREMOLO_DEPTH**2 / 2)
    return (amplitude * tone).astype(np.float32)


def voice_track(voice, beeps, offset, total, cover=None):
    """The voice placed at `offset`, silenced under each name and, with
    ANECDOTE_NAME_COVER=tone, covered by the soft tone (40 ms ramps)."""
    cover = cover or settings.ANECDOTE_NAME_COVER
    track = np.zeros(int(total * SAMPLE_RATE) + 1, np.float32)
    start = int(offset * SAMPLE_RATE)
    end = min(len(track), start + len(voice))
    track[start:end] = voice[: end - start]
    ramp = int(TONE_RAMP * SAMPLE_RATE)
    for begin, finish in beeps:
        a = int((offset + begin) * SAMPLE_RATE)
        b = min(len(track), int((offset + finish) * SAMPLE_RATE))
        if b - a < 2:
            continue
        envelope = np.ones(b - a, np.float32)
        edge = min(ramp, (b - a) // 2)
        if edge:
            envelope[:edge] = _ramp(edge)
            envelope[-edge:] = _ramp(edge)[::-1]
        covered = track[a:b] * (1 - envelope)
        if cover == "tone":
            covered = covered + name_tone(b - a) * envelope
        track[a:b] = covered
    return track


def tick_track(pause_start, pause, total):
    """A tick each second of the countdown, with its peak at −24 dBFS."""
    track = np.zeros(int(total * SAMPLE_RATE) + 1, np.float32)
    length = int(0.04 * SAMPLE_RATE)
    times = np.arange(length, dtype=np.float32) / SAMPLE_RATE
    click = np.sin(2 * np.pi * TICK_HZ * times) * np.exp(-times * 90)
    click = click * (10 ** (TICK_DBFS / 20) / (np.abs(click).max() or 1.0))
    for second in range(pause):
        start = int((pause_start + second) * SAMPLE_RATE)
        end = min(len(track), start + length)
        track[start:end] += click[: end - start]
    return track


def voice_zones(spans):
    """Where there is talking, for the music (3.5): the words joined when closer than
    0.8 s, from 0.2 s before to 0.4 s after."""
    zones = []
    for start, end in sorted(spans):
        if zones and start - zones[-1][1] < VOICE_JOIN:
            zones[-1][1] = max(zones[-1][1], end)
        else:
            zones.append([start, end])
    return [(start - VOICE_BEFORE, end + VOICE_AFTER) for start, end in zones]


def detected_voice(voice):
    """(start, end) of the voice where there are no words: 50 ms windows above −40 dBFS."""
    window = int(VOICE_WINDOW * SAMPLE_RATE)
    count = len(voice) // window
    if not count:
        return []
    frames = voice[: count * window].reshape(count, window)
    loud = np.sqrt(np.mean(frames**2, axis=1)) > 10 ** (VOICE_DBFS / 20)
    spans, start = [], None
    for index, on in enumerate(loud):
        if on and start is None:
            start = index
        elif not on and start is not None:
            spans.append((start * VOICE_WINDOW, index * VOICE_WINDOW))
            start = None
    if start is not None:
        spans.append((start * VOICE_WINDOW, count * VOICE_WINDOW))
    return spans


def music_envelope(voice_spans, total, offset):
    """The music's gain (per sample): 1, and −14 dB in the voice zones, going down in 0.3 s
    from the zone's start and back up in 0.6 s from its end (linear in dB)."""
    length = int(total * SAMPLE_RATE) + 1
    db = np.zeros(length, np.float32)
    times = np.arange(length, dtype=np.float32) / SAMPLE_RATE
    for start, end in voice_zones(voice_spans):
        start, end = start + offset, end + offset
        down = np.clip((times - start) / DUCK_DOWN, 0.0, 1.0)
        up = np.clip(1.0 - (times - end) / DUCK_UP, 0.0, 1.0)
        zone = np.minimum(down, up) * MUSIC_UNDER_VOICE_DB
        db = np.minimum(db, zone)
    return (10 ** (db / 20)).astype(np.float32)


def music_track(song, total, credits_start):
    """The song at a steady level, looped with a crossfade if it is shorter, faded in at
    the start and out during the second half of the credits."""
    samples = decode(song)
    length = int(total * SAMPLE_RATE) + 1
    if not len(samples):
        return np.zeros(length, np.float32)
    rms = float(np.sqrt(np.mean(samples**2))) or 1.0
    samples = samples * (10 ** (MUSIC_RMS_DBFS / 20) / rms)
    fade = int(MUSIC_CROSSFADE * SAMPLE_RATE)
    track = samples
    while len(track) < length:
        overlap = min(fade, len(track) // 2, len(samples) // 2)
        if overlap <= 0:
            track = np.concatenate([track, samples])
            continue
        mixed = track[-overlap:] * _ramp(overlap)[::-1] + samples[:overlap] * _ramp(overlap)
        track = np.concatenate([track[:-overlap], mixed, samples[overlap:]])
    track = track[:length].astype(np.float32)
    fade_in = int(MUSIC_FADE_IN * SAMPLE_RATE)
    track[:fade_in] *= _ramp(fade_in)[: len(track[:fade_in])]
    out_start = int((credits_start + CREDITS_SECONDS / 2) * SAMPLE_RATE)
    if out_start < length:
        track[out_start:] *= _ramp(length - out_start)[::-1]
    return track


def mix(workdir, plan, marks, total, song=None):
    """The final audio (WAV): the voice (with its covered names and the ticks in a riddle;
    as it was told in a story) over the music, which goes down under the voice with
    `music_envelope`."""
    workdir = Path(workdir)
    voice = decode(plan.voice) if plan.voice else np.zeros(1, np.float32)
    voice_path = write_wav(
        workdir / "voice.wav", voice_track(voice, plan.beeps, marks.voice_start, total)
    )
    ticks_path = write_wav(workdir / "ticks.wav", tick_track(marks.pause_start, plan.pause, total))
    output = workdir / "mix.wav"
    args = [settings.FFMPEG_PATH, "-v", "error", "-nostdin", "-y"]
    if song is not None:
        spans = plan.voice_spans if plan.voice_spans else detected_voice(voice)
        music = music_track(song, total, marks.credits_start)
        music *= music_envelope(spans, total, marks.voice_start)[: len(music)]
        music_path = write_wav(workdir / "music.wav", music)
        args += ["-i", str(music_path), "-i", str(voice_path), "-i", str(ticks_path)]
        graph = "[0:a][1:a][2:a]amix=inputs=3:normalize=0:duration=longest,alimiter=limit=0.95[out]"
    else:
        args += ["-i", str(voice_path), "-i", str(ticks_path)]
        graph = "[0:a][1:a]amix=inputs=2:normalize=0:duration=longest,alimiter=limit=0.95[out]"
    args += ["-filter_complex", graph, "-map", "[out]", "-t", f"{total:.3f}", str(output)]
    result = subprocess.run(args, capture_output=True, timeout=FFMPEG_TIMEOUT, check=False)
    if result.returncode != 0:
        raise encoder.EncoderError(result.stderr.decode(errors="replace")[-800:])
    return output


# ---------------------------------------------------------------------------
# The job
# ---------------------------------------------------------------------------


def render(job, workdir, load_image=None, watch_factory=None, song=None):
    """Render an anecdote job into workdir → (video path, thumbnail path, Music, marks).

    `song`: the runner's Music (downloaded song and credits) or None.
    """
    from videos.services import runner

    plan = make_plan(job)
    ctx = engine.RenderContext(canvas=runner._canvas(job), options=dict(job.options or {}))
    if load_image is not None:
        ctx.load_image = load_image
    else:
        ctx.load_image = load_photo
    credits = song.credits if song is not None else None
    timeline, marks = build(plan, ctx, credits)
    total = timeline.duration
    if total > settings.VIDEO_MAX_DURATION_SECONDS + 1e-6:
        from videos.services.montage import VideoTooLong

        raise VideoTooLong(
            _("El vídeo duraría %(duration)d s y el máximo es %(max)d s.")
            % {"duration": round(total), "max": settings.VIDEO_MAX_DURATION_SECONDS}
        )
    audio = mix(workdir, plan, marks, total, song.path if song and song.path else None)
    marks.notice = plan.notice
    video_path = Path(workdir) / "video.mp4"
    thumbnail_path = Path(workdir) / "video.jpg"
    watch = (watch_factory or runner._Watch)(job, timeline.frame_count, timeline.fps)
    watch.check()
    cover_frame = round(COVER_SECONDS / 2 * timeline.fps)  # the cover, never a photo (3.6)
    with encoder.Encoder(
        video_path, ctx.canvas, timeline.fps, total, audio=audio, af="anull"
    ) as output:
        for index, frame in enumerate(timeline.frames()):
            watch.check(index)
            if index == cover_frame:
                runner._save_thumbnail(frame, thumbnail_path)
            output.write(frame)
        output.finish(timeout=watch.remaining())
    return video_path, thumbnail_path, marks
