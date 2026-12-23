"""What the worker does with a visit's recording (docs/spec/visits.md, 5 and 6).

1. Joins the pieces into one file in the archive, and only then forgets the pieces.
2. Cuts from it a clip per photo: a story in DRAFT, in no list until the review accepts it.
3. Transcribes each clip with the local STT service (the audio goes nowhere else).
4. Asks for the suggestions (visit_extraction.py) and leaves the visit for its review.

Every step saves what it did, so a visit that has to wait (the transcription is busy, the
text engine is paused) goes on from there. A failure never deletes any audio.
"""

import logging
import subprocess
import tempfile
from datetime import datetime, time, timedelta
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone, translation
from django.utils.translation import gettext as _

from catalog.models import PhotoStory, Visit, VisitMark, VisitPhoto
from catalog.services import (
    archive,
    name_mask,
    stories,
    story_storage,
    stt,
    visit_extraction,
    visit_storage,
)
from catalog.services.names import name_key

logger = logging.getLogger("catalog")

Status = Visit.Status

JOIN_TIMEOUT_SECONDS = 1800
CUT_TIMEOUT_SECONDS = 600
STT_TIMEOUT_SECONDS = 600  # per window: the worker is in no hurry
WINDOW_SECONDS = 200
OVERLAP_SECONDS = 5
BUSY_WAIT = timedelta(minutes=10)
MAX_WAITS = 48  # eight hours without the transcription service: say it
NIGHT = time(3, 0)  # when a visit waiting for the text engine tries again
SPEECH_GAP = 1.5  # a pause between words that still counts as talking
MIN_CLIP_SECONDS = 0.5


class Wait(Exception):
    """Not now: the visit stays as it is until `until`."""

    def __init__(self, until, counts=False):
        super().__init__("wait")
        self.until, self.counts = until, counts


class Failed(Exception):
    """Cannot be done; the message is shown (never with anything anybody said)."""


# ---------------------------------------------------------------------------
# 1. One recording
# ---------------------------------------------------------------------------


def _ffmpeg(arguments, timeout):
    subprocess.run(  # noqa: S603 (fixed arguments)
        ["ffmpeg", "-nostdin", "-v", "error", "-y", *arguments],
        capture_output=True,
        timeout=timeout,
        check=True,
    )


def join_takes(sources, target):
    """The takes, one after another → AAC in M4A, mono."""
    inputs = [part for source in sources for part in ("-i", str(source))]
    # Each take starts at zero, whatever its container says.
    chains = ";".join(
        f"[{i}:a]aresample=44100,aformat=channel_layouts=mono,asetpts=N/SR/TB[a{i}]"
        for i in range(len(sources))
    )
    joined = "".join(f"[a{i}]" for i in range(len(sources)))
    _ffmpeg(
        [
            *inputs,
            "-filter_complex",
            f"{chains};{joined}concat=n={len(sources)}:v=0:a=1[out]",
            "-map",
            "[out]",
            "-c:a",
            "aac",
            "-b:a",
            f"{settings.VISIT_STORED_BITRATE}k",
            "-movflags",
            "+faststart",
            str(target),
        ],
        JOIN_TIMEOUT_SECONDS,
    )


def _take_files(visit, work):
    """[(take index, file)]: the pieces of each take one after another (only the first
    carries the header, so they are one file)."""
    takes = {}
    for _index, (take, path) in sorted(visit_storage.chunks(visit).items()):
        takes.setdefault(take, []).append(path)
    files = []
    for take, paths in sorted(takes.items()):
        source = Path(work) / f"take-{take}{paths[0].suffix}"
        with source.open("wb") as handle:
            for path in paths:
                handle.write(path.read_bytes())
        files.append((take, source))
    return files


def _wav_of(source, target):
    """A take decoded on its own: its real length, or 0 if there is no sound in it."""
    try:
        _ffmpeg(
            ["-i", str(source), "-vn", "-ac", "1", "-ar", "44100", "-f", "wav", str(target)],
            JOIN_TIMEOUT_SECONDS,
        )
    except subprocess.CalledProcessError:
        return 0.0  # the app closed before the take had anything in it
    return stt.wav_seconds(target)


def real_time(seconds, takes, lengths):
    """A moment of the phone's clock → the same one in the joined recording. The phone's
    clock only counts what was recorded, but each take is a little longer or shorter than
    what it measured.

    takes: [{"index", "start", "end"}] by the phone; lengths: {take index: real seconds}.
    """
    offset, last = 0.0, 0.0
    for take in takes:
        length = lengths.get(take["index"], 0.0)
        if seconds < take["end"] or take is takes[-1]:
            return round(offset + min(max(0.0, seconds - take["start"]), length), 2)
        offset += length
        last = offset
    return round(last or seconds, 2)


def join(visit):
    """The full recording to the archive; segments and marks to its times."""
    archive.ensure_writable()
    key = visit_storage.new_key()
    target = visit_storage.path(key)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="phototag-visit-") as work:
        files, lengths = [], {}
        for take, source in _take_files(visit, work):
            wav = Path(work) / f"take-{take}.wav"
            lengths[take] = _wav_of(source, wav)
            source.unlink(missing_ok=True)
            if lengths[take] > 0:
                files.append(wav)
        if not files:
            raise Failed(_("No se oye nada en la grabación."))
        joined = Path(work) / "visit.m4a"
        join_takes(files, joined)
        seconds = stories.duration_of(joined)
        partial = target.with_name(f".{target.name}.partial")
        partial.write_bytes(joined.read_bytes())
        partial.replace(target)
    takes = (visit.upload_info or {}).get("takes") or []

    def moment(value):
        return min(real_time(value, takes, lengths) if takes else value, seconds)

    with transaction.atomic():
        for row in visit.photos.all():
            segments = [[moment(start), moment(end)] for start, end in row.segments]
            row.segments = [pair for pair in segments if pair[1] > pair[0]]
            row.save(update_fields=["segments"])
        for mark in visit.marks.all():
            VisitMark.objects.filter(pk=mark.pk).update(at_seconds=moment(mark.at_seconds))
        visit.audio_key = key
        visit.duration_seconds = round(seconds, 1)
        visit.save(update_fields=["audio_key", "duration_seconds"])
    visit_storage.clear_incoming(visit)
    logger.info("event=visit_joined visit=%s seconds=%.0f takes=%s", visit.pk, seconds, len(files))


# ---------------------------------------------------------------------------
# 2. A clip per photo
# ---------------------------------------------------------------------------


def merged(segments):
    """Segments in order, those that touch joined: coming back to a photo makes two."""
    result = []
    for start, end in sorted(segments):
        if result and start <= result[-1][1] + 0.05:
            result[-1][1] = max(result[-1][1], end)
        else:
            result.append([start, end])
    return result


def cut(source, segments, target):
    """The segments of the recording, one after another, as WAV."""
    pairs = merged(segments)
    names = "".join(f"[s{i}]" for i in range(len(pairs)))
    split = f"[0:a]asplit={len(pairs)}" + "".join(f"[i{i}]" for i in range(len(pairs)))
    trims = ";".join(
        f"[i{i}]atrim=start={start}:end={end},asetpts=PTS-STARTPTS[s{i}]"
        for i, (start, end) in enumerate(pairs)
    )
    _ffmpeg(
        [
            "-i",
            str(source),
            "-filter_complex",
            f"{split};{trims};{names}concat=n={len(pairs)}:v=0:a=1[out]",
            "-map",
            "[out]",
            "-ac",
            "1",
            "-f",
            "wav",
            str(target),
        ],
        CUT_TIMEOUT_SECONDS,
    )


def _length(segments):
    return sum(end - start for start, end in merged(segments))


def make_story(visit, row, wav, work):
    """The clip as a story nobody sees yet, told by whom they visited."""
    archive.ensure_writable()
    converted = Path(work) / "story.m4a"
    stories.convert(wav, converted, seconds=_length(row.segments) + 1)
    seconds = stories.duration_of(converted)
    if seconds < MIN_CLIP_SECONDS:
        return None  # only silence
    key = story_storage.new_key()
    target = story_storage.path(key)
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(f".{target.name}.partial")
    partial.write_bytes(converted.read_bytes())
    partial.replace(target)
    with transaction.atomic():
        story = PhotoStory.objects.create(
            photo=row.photo,
            author=visit.created_by,
            told_by=visit.interviewee,
            status=PhotoStory.Status.DRAFT,
            audio_key=key,
            duration_seconds=round(seconds, 1),
        )
        story.persons.set(stories.default_persons(row.photo))
        row.story = story
        row.save(update_fields=["story"])
    return story


# ---------------------------------------------------------------------------
# 3. Its text
# ---------------------------------------------------------------------------


def windows(seconds):
    """[(start, length)] of the pieces the STT service takes, each one overlapping the
    next: a word cut at the end of one is whole in the other."""
    size = min(WINDOW_SECONDS, max(OVERLAP_SECONDS * 2, stt.max_seconds() - OVERLAP_SECONDS))
    found, start = [], 0.0
    while True:
        found.append((start, min(size, seconds - start)))
        if start + size >= seconds:
            return found
        start += size - OVERLAP_SECONDS


def join_texts(before, after, limit=40):
    """Two transcriptions whose ends were heard twice, without repeating it: the longest
    run of words that ends one and starts the other. Up to three words at the cut may have
    been misheard, and those of the piece that heard them whole are kept."""
    left, right = before.split(), after.split()
    if not left or not right:
        return " ".join(left or right)
    a = [name_key(word.strip(".,;:¡!¿?«»\"'…")) for word in left[-limit:]]
    b = [name_key(word.strip(".,;:¡!¿?«»\"'…")) for word in right[:limit]]
    best = None  # (matching words, -words dropped, end in left, start in right)
    for lost in range(min(4, len(a))):
        tail = a[: len(a) - lost]
        for skipped in range(min(4, len(b))):
            head = b[skipped:]
            for size in range(min(len(tail), len(head)), 0, -1):
                if tail[-size:] == head[:size] and (size > 1 or lost + skipped == 0):
                    found = (size, -(lost + skipped), len(left) - lost, skipped + size)
                    best = max(best, found) if best else found
                    break
    if best is None:
        return " ".join(left + right)
    _size, _dropped, end, start = best
    return " ".join(left[:end] + right[start:])


def speech_seconds(words):
    """How long somebody was talking: words with short pauses between them."""
    total, current = 0.0, None
    for start, end in sorted((w["s"], w["e"]) for w in words):
        if current and start <= current[1] + SPEECH_GAP:
            current[1] = max(current[1], end)
        else:
            if current:
                total += current[1] - current[0]
            current = [start, end]
    return total + (current[1] - current[0] if current else 0.0)


def _window_wav(source, start, length, target):
    _ffmpeg(
        [
            "-ss",
            f"{start:.2f}",
            "-t",
            f"{length:.2f}",
            "-i",
            str(source),
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "wav",
            str(target),
        ],
        CUT_TIMEOUT_SECONDS,
    )


def transcribe(wav, work):
    """(text, seconds of speech) of a clip, by pieces. Raises stt.Busy or Unavailable."""
    text, words = "", []
    for start, length in windows(stt.wav_seconds(wav)):
        piece = Path(work) / "window.wav"
        _window_wav(wav, start, length, piece)
        part, heard = stt.transcribe_wav_words(piece, timeout=STT_TIMEOUT_SECONDS)
        text = join_texts(text, part) if text else part
        words += [{"s": w["s"] + start, "e": w["e"] + start} for w in heard]
    return text.strip(), speech_seconds(words)


def _photo(visit, row):
    """The clip and the text of one photo; what is already done is not done again."""
    if not row.segments:
        VisitPhoto.objects.filter(pk=row.pk).update(transcribed=True)
        return
    with tempfile.TemporaryDirectory(prefix="phototag-visit-") as work:
        wav = Path(work) / "clip.wav"
        cut(visit_storage.path(visit.audio_key), row.segments, wav)
        story = row.story or make_story(visit, row, wav, work)
        text, spoken = "", 0.0
        if story is not None and settings.STT_URL:
            text, spoken = transcribe(wav, work)
        if story is not None and not spoken and (text or not settings.STT_URL):
            spoken = story.duration_seconds or 0  # no times: as long as the clip
    text = text[: stories.VISIT_TEXT_MAX]
    with transaction.atomic():
        row.transcript, row.speech_seconds = text, round(spoken, 1)
        row.save_story = story is not None and spoken > settings.VISIT_STORY_MIN_SECONDS
        row.transcribed = True
        row.save(update_fields=["transcript", "speech_seconds", "save_story", "transcribed"])
        if story is not None:
            PhotoStory.objects.filter(pk=story.pk).update(text=text)


# ---------------------------------------------------------------------------
# The whole visit
# ---------------------------------------------------------------------------


def next_night(now=None):
    local = timezone.localtime(now or timezone.now())
    when = timezone.make_aware(datetime.combine(local.date(), NIGHT), local.tzinfo)
    return when if when > local else when + timedelta(days=1)


def _transcribe_all(visit):
    """Returns how many photos it did."""
    rows = list(visit.photos.filter(transcribed=False).select_related("photo", "story"))
    for row in rows:
        try:
            _photo(visit, row)
        except (stt.Busy, stt.Unavailable):
            raise Wait(timezone.now() + BUSY_WAIT, counts=True) from None
    return len(rows)


def _extract_all(visit):
    """The suggestions of each photo. A paused engine, or one over its daily limit, makes
    the visit wait for the night: another one is never used instead."""
    pending = visit.photos.filter(extraction=VisitPhoto.Extraction.PENDING)
    try:
        for row in pending.select_related("photo", "visit__interviewee"):
            visit_extraction.extract(row)
    except visit_extraction.Later as later:
        soon = later.soon and visit.attempts < 3
        raise Wait(timezone.now() + BUSY_WAIT if soon else next_night(), counts=soon) from None
    finally:
        name_mask.release()


def process(visit):
    """Everything that is left to do with `visit`."""
    if visit.status == Status.UPLOADED:
        visit.status = Status.PROCESSING
        visit.save(update_fields=["status"])
    if not visit.audio_key:
        join(visit)
    if _transcribe_all(visit):
        visit.attempts = 0  # the waits for the transcription are over
        visit.save(update_fields=["attempts"])
    _extract_all(visit)
    visit.status = Status.REVIEW
    visit.error, visit.retry_at, visit.attempts = "", None, 0
    visit.save(update_fields=["status", "error", "retry_at", "attempts"])
    logger.info("event=visit_ready visit=%s", visit.pk)


def _fail(visit, message):
    Visit.objects.filter(pk=visit.pk).update(
        status=Status.FAILED, error=message[:300], retry_at=None
    )


def process_pending(limit=2, now=None):
    """Worker job. Returns how many visits are ready to review."""
    now = now or timezone.now()
    done = 0
    pending = Visit.objects.filter(status__in=(Status.UPLOADED, Status.PROCESSING)).filter(
        Q(retry_at__isnull=True) | Q(retry_at__lte=now)
    )
    for visit in pending.order_by(F("retry_at").asc(nulls_first=True), "pk")[:limit]:
        with translation.override(settings.LANGUAGE_CODE):  # its errors are shown later
            try:
                process(visit)
            except Wait as wait:
                attempts = visit.attempts + (1 if wait.counts else 0)
                if attempts > MAX_WAITS:
                    _fail(visit, _("El servicio que pasa la voz a texto no responde."))
                    continue
                Visit.objects.filter(pk=visit.pk).update(retry_at=wait.until, attempts=attempts)
                logger.info("event=visit_waits visit=%s until=%s", visit.pk, wait.until)
            except archive.ArchiveUnavailable:
                raise  # the job's own guard: it starts again when the archive is back
            except Exception as exc:
                # Only the kind of error: its text could carry something somebody said.
                logger.error("event=visit_failed visit=%s error=%s", visit.pk, type(exc).__name__)
                _fail(
                    visit, str(exc) if isinstance(exc, Failed) else _("No se ha podido procesar.")
                )
            else:
                done += 1
    return done
