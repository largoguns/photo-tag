"""Montage common to every style: cover, chapter cards, captions and credits (7.2, 10.4)."""

from django.utils.translation import gettext as _

from videos.services import canvas as canvases
from videos.services import text
from videos.services.timeline import DEFAULT_TRANSITION, Timeline, still

COVER_SECONDS = 2.0
CHAPTER_SECONDS = 1.5
CREDITS_SECONDS = 3.0


class VideoTooLong(ValueError):
    pass


def _card(background, lines, ctx):
    """Frame with centred `lines` over a darkened, very blurred photo (or plain dark)."""
    if background is None:
        frame = ctx.canvas.blank(18)
    else:
        frame = canvases.backdrop(background, ctx.canvas)
    return text.render(lines, ctx.canvas).apply(frame)


def cover(selection, ctx, background=None):
    height = ctx.canvas.short_side  # titles keep their size in vertical videos
    lines = [text.Line(selection.title, height // 13, bold=True)]
    if selection.years_label:
        lines.append(text.Line(selection.years_label, height // 22, color=text.SOFT_WHITE))
    return still(_card(background, lines, ctx), COVER_SECONDS, name="cover")


def chapter_card(title, ctx, background=None, duration=CHAPTER_SECONDS):
    """Card before a chapter («Navidad 1985») over its first photo (6.4)."""
    lines = [text.Line(title, ctx.canvas.short_side // 14, bold=True)]
    return still(
        _card(background, lines, ctx), duration, fade_in=DEFAULT_TRANSITION, name="chapter"
    )


def credits(selection, ctx, music=None, background=None):
    """Final 3 s: title, years, «Creado con PhotoTag» and the song, if any (10.4).

    music: optional dict with "title", "artist" and "license".
    """
    height = ctx.canvas.short_side  # titles keep their size in vertical videos
    lines = [text.Line(selection.title, height // 20, bold=True)]
    if selection.years_label:
        lines.append(text.Line(selection.years_label, height // 30, color=text.SOFT_WHITE))
    lines.append(text.Line(_("Creado con PhotoTag"), height // 30, color=text.SOFT_WHITE))
    if music:
        song = _("Música: %(title)s — %(artist)s") % {
            "title": music.get("title", ""),
            "artist": music.get("artist", ""),
        }
        lines.append(text.Line(song, height // 34, color=text.SOFT_WHITE))
        if music.get("license"):
            lines.append(text.Line(music["license"], height // 40, color=text.SOFT_WHITE))
    return still(
        _card(background, lines, ctx), CREDITS_SECONDS, fade_in=DEFAULT_TRANSITION, name="credits"
    )


def build(selection, clips, ctx, music=None, max_duration=None):
    """Timeline: cover → the style's clips → credits.

    The cover and credits use a blurred version of the first and last photos.
    Raises VideoTooLong if the result exceeds `max_duration` seconds.
    """
    if not clips:
        raise ValueError("The style produced no clips")
    first = last = None
    if selection.items:
        first = ctx.load_image(selection.items[0])
        last = ctx.load_image(selection.items[-1]) if len(selection.items) > 1 else first

    timeline = Timeline()
    timeline.add(cover(selection, ctx, first))
    clips[0].fade_in = clips[0].fade_in or DEFAULT_TRANSITION
    timeline.extend(clips)
    timeline.add(credits(selection, ctx, music, last))
    if max_duration and timeline.duration > max_duration + 1e-6:
        raise VideoTooLong(
            _("El vídeo duraría %(duration)d s y el máximo es %(max)d s.")
            % {"duration": round(timeline.duration), "max": max_duration}
        )
    return timeline
