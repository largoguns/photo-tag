"""Remixing the audio of the anecdote videos that already exist (docs/spec/
anecdote-videos.md, 4): the beeps and the music recomputed with the current rules and put
in the MP4 without encoding the image again (`ffmpeg -c:v copy`).

The same song is used (downloaded again from Navidrome); if it is gone, or the video had
none, an automatic one, and the job says so. The new file is written apart and replaces
the old one only when complete; the old one goes to FileCleanup. Neither the source
fingerprint nor «reveal_at» change.
"""

import copy
import logging
import subprocess
from dataclasses import dataclass
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.utils.translation import gettext as _

from catalog.models import Anecdote, FileCleanup
from catalog.services import anecdotes, narration
from videos.models import VideoJob
from videos.services import anecdote_video, encoder, runner, storage

logger = logging.getLogger("videos")

LEGACY_MARGIN = 0.06  # the beeps before (3.3): 60 ms and whole sentences


@dataclass
class Row:
    anecdote: Anecdote
    job: VideoJob
    before: float  # seconds beeped with the old rules
    after: float  # seconds beeped now
    song: str  # «Title — Artist», or "" without music


def candidates(anecdote_id=None):
    """The anecdotes whose current video is done and stored."""
    found = Anecdote.objects.filter(video__status=VideoJob.Status.DONE).exclude(video__video_key="")
    if anecdote_id is not None:
        found = found.filter(pk=anecdote_id)
    return list(found.select_related("video", "author", "told_by").order_by("pk"))


def legacy_beeped(anecdote):
    """Seconds of beep the video has now (the rules before 3.3 changed): every word lasting
    until the next one, 60 ms more on each side, and whole sentences when the text is far
    from what was told."""
    protagonists = list(anecdote.protagonists.all())
    alignment = narration.align(
        anecdote.narration_words, anecdote.text, anecdote.narration_seconds, saved_ends=True
    )
    spans = []
    if alignment.good:
        for start, end in narration.name_spans(anecdote.text, protagonists):
            inside = [t for t in alignment.tokens if t.start < end and start < t.end]
            if inside:
                spans.append((inside[0].s - LEGACY_MARGIN, inside[-1].e + LEGACY_MARGIN))
    else:
        for sub in narration.subtitles(alignment, anecdote.text, []):
            if anecdotes.MASK in anecdotes.mask(sub.text, protagonists):
                spans.append((sub.start, sub.end))
    return _covered(spans)


def _covered(spans):
    """Seconds covered by `spans`, overlaps counted once."""
    total, reach = 0.0, 0.0
    for start, end in sorted((max(0.0, s), e) for s, e in spans):
        start = max(start, reach)
        if end > start:
            total += end - start
            reach = end
    return total


def describe(anecdote):
    """The --dry-run row of an anecdote."""
    job = anecdote.video
    plan = anecdote_video.make_plan(job)
    music = job.music or {}
    song = " — ".join(x for x in (music.get("title", ""), music.get("artist", "")) if x)
    return Row(anecdote, job, legacy_beeped(anecdote), _covered(plan.beeps), song)


def _song(job, workdir):
    """The video's song again, else an automatic one (and why)."""
    previous = (job.music or {}).get("id")
    if previous:
        again = copy.copy(job)
        again.options = dict(job.options or {}) | {"music": previous}
        song = runner._music(again, workdir, None, None)
        if song.path:
            return song
    automatic = copy.copy(job)
    automatic.options = dict(job.options or {}) | {"music": "auto"}
    song = runner._music(automatic, workdir, None, None)
    if song.path and previous:
        song.notice = _("La canción del vídeo ya no estaba: se ha puesto otra automática.")
    return song


class NavidromeDown(Exception):
    """Without Navidrome a video with music would lose it: it is left as it is."""


def remix(anecdote, workdir):
    """Replace the audio of the anecdote's video. Returns the job, updated."""
    from videos.services import music

    job = anecdote.video
    if not music.library().available:
        raise NavidromeDown("Navidrome did not answer: the video is left as it is.")
    workdir = Path(workdir)
    plan = anecdote_video.make_plan(job)
    marks = anecdote_video.marks_for(plan)
    total = anecdote_video.total_seconds(
        plan.seconds, len(plan.protagonists), plan.pause, plan.style
    )
    song = _song(job, workdir)
    audio = anecdote_video.mix(workdir, plan, marks, total, song.path)
    output = workdir / "remixed.mp4"
    args = [
        settings.FFMPEG_PATH, "-v", "error", "-nostdin", "-y",
        "-i", str(storage.path(job.video_key)), "-i", str(audio),
        "-map", "0:v", "-map", "1:a", "-c:v", "copy",
        "-c:a", "aac", "-b:a", "192k", "-ar", str(encoder.AUDIO_RATE),
        "-t", f"{total:.3f}", "-movflags", "+faststart", str(output),
    ]  # fmt: skip
    result = subprocess.run(
        args, capture_output=True, timeout=anecdote_video.FFMPEG_TIMEOUT, check=False
    )
    if result.returncode != 0:
        raise encoder.EncoderError(result.stderr.decode(errors="replace")[-800:])
    old_key = job.video_key
    new_key = storage.new_keys()[0]
    size = storage.store(output, new_key)
    notice = " ".join(filter(None, [song.notice, plan.notice]))[:255]
    with transaction.atomic():
        VideoJob.objects.filter(pk=job.pk).update(
            video_key=new_key,
            video_size=size,
            music=song.info,
            notice=notice,
            music_error=song.error[:255],
        )
        FileCleanup.objects.create(kind=FileCleanup.Kind.VIDEO, name=old_key)
    logger.info("event=anecdote_video_remixed anecdote=%s job=%s", anecdote.pk, job.pk)
    job.refresh_from_db()
    return job
