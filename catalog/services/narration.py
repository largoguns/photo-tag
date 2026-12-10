"""Narrated anecdotes (docs/spec/anecdote-videos.md, section 1).

Every new anecdote is told aloud. `web` keeps the recording in the incoming folder
(`AnecdoteNarrationUpload`) and asks `stt` for its text and word times; on publishing,
the worker turns it into the archive's audio (as a voice story) and, if web could not,
asks `stt` for the words. The author corrects the text, so the recorded words are aligned
with it (`align`): the video's subtitles and beeps need the time of each written word.
"""

import datetime
import difflib
import hashlib
import logging
import re
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone, translation
from django.utils.translation import gettext as _

from accounts.services import audit
from catalog.models import Anecdote, AnecdoteNarrationUpload, FileCleanup
from catalog.services import anecdotes, archive, stories, story_storage, stt

logger = logging.getLogger("catalog")

Status = Anecdote.NarrationStatus
ALIGN_MIN = 0.6  # below it the text is no longer what was told (1.3)
UPLOAD_HOURS = 24
LINE_CHARS = 42  # subtitles: two lines of about 42 characters at most (3.4)
SUBTITLE_CHARS = 2 * LINE_CHARS
SUBTITLE_PAUSE = 0.6
SUBTITLE_MIN_SECONDS = 1.2
BEEP_MARGIN = 0.06
POINTS = ("anecdote_narrated", 5)  # +5 over the written anecdote's 10, once
WORKER_TRANSCRIBE_TIMEOUT = 600  # the worker has no request to answer: it can wait
WORD = re.compile(r"\w+(?:['’]\w+)*", re.UNICODE)
SENTENCE_END = re.compile(r"[.!?…;:]+[»\"”')]*\s*|\n+")


# ---------------------------------------------------------------------------
# Aligning the written text with the recorded words (1.3)
# ---------------------------------------------------------------------------


def normalize(word):
    """Lower case, without accents nor signs: «Empanada,» and «empanada» are the same."""
    folded = "".join(
        char
        for char in unicodedata.normalize("NFKD", str(word).casefold())
        if not unicodedata.combining(char)
    )
    return re.sub(r"\W+", "", folded)


def text_hash(text):
    return hashlib.sha256((text or "").encode()).hexdigest()


@dataclass
class Token:
    """A word of the written text, where it is (characters) and when it is said."""

    word: str
    start: int
    end: int
    s: float = 0.0
    e: float = 0.0
    matched: bool = False


@dataclass
class Alignment:
    tokens: list
    ratio: float
    seconds: float

    @property
    def good(self):
        return self.ratio >= ALIGN_MIN


def tokens_of(text):
    return [Token(m.group(), m.start(), m.end()) for m in WORD.finditer(text or "")]


def align(words, text, seconds=None):
    """The words of `text` with the times of the recorded `words` ([{"w", "s", "e"}]):
    paired with difflib on normalised words; the ones without a pair (corrections) are
    spread between their neighbours. `ratio` is the share of written words paired."""
    words = [w for w in words or [] if normalize(w.get("w", ""))]
    tokens = tokens_of(text)
    total = float(seconds or (words[-1]["e"] if words else 0.0))
    if not tokens:
        return Alignment(tokens, 0.0, total)
    matcher = difflib.SequenceMatcher(
        None, [normalize(t.word) for t in tokens], [normalize(w["w"]) for w in words], False
    )
    for block in matcher.get_matching_blocks():
        for offset in range(block.size):
            token, word = tokens[block.a + offset], words[block.b + offset]
            token.s, token.e, token.matched = float(word["s"]), float(word["e"]), True
    _interpolate(tokens, total)
    paired = sum(1 for t in tokens if t.matched)
    return Alignment(tokens, paired / len(tokens), total)


def _interpolate(tokens, total):
    """Unpaired words share the gap between the paired neighbours (or the audio's ends)."""
    index = 0
    while index < len(tokens):
        if tokens[index].matched:
            index += 1
            continue
        end = index
        while end < len(tokens) and not tokens[end].matched:
            end += 1
        start_time = tokens[index - 1].e if index > 0 else 0.0
        end_time = tokens[end].s if end < len(tokens) else max(total, start_time)
        step = max(0.0, end_time - start_time) / (end - index)
        for offset, token in enumerate(tokens[index:end]):
            token.s = start_time + offset * step
            token.e = token.s + step
        index = end


# ---------------------------------------------------------------------------
# Subtitles and beeps (3.3, 3.4)
# ---------------------------------------------------------------------------


@dataclass
class Subtitle:
    start: float
    end: float
    text: str  # already hidden: «███» for each protagonist


def _sentences(text):
    """(start, end) character ranges of the sentences of `text`."""
    ranges, start = [], 0
    for match in SENTENCE_END.finditer(text):
        if text[start : match.end()].strip():
            ranges.append((start, match.end()))
        start = match.end()
    if text[start:].strip():
        ranges.append((start, len(text)))
    return ranges


def _chunks(alignment, text):
    """Groups of consecutive tokens for a subtitle: cut at the end of a sentence, at a pause
    of more than 0.6 s, or before two lines are full."""
    ends = {end for _start, end in _sentences(text)}
    groups, current = [], []
    for index, token in enumerate(alignment.tokens):
        if current:
            first = current[0]
            length = token.end - first.start
            pause = token.s - current[-1].e
            if length > SUBTITLE_CHARS or pause > SUBTITLE_PAUSE:
                groups.append(current)
                current = []
        current.append(token)
        following = (
            text[token.end : alignment.tokens[index + 1].start]
            if index + 1 < len(alignment.tokens)
            else ""
        )
        if any(token.end <= end <= token.end + len(following) for end in ends) and following:
            if re.search(r"[.!?…;:]", following):
                groups.append(current)
                current = []
    if current:
        groups.append(current)
    return groups


def _piece(text, start, end, next_start=None):
    """The written text of a subtitle, with its punctuation."""
    stop = next_start if next_start is not None else len(text)
    tail = re.match(r"[^\w]*", text[end:stop]).group()
    return " ".join((text[start:end] + tail.rstrip()).split())


def subtitles(alignment, text, protagonists):
    """The subtitles of the narration (3.4): with the times of their words when the text is
    close to what was told; by sentences spread over the duration when it is not."""
    if not alignment.tokens:
        return []
    found = []
    if alignment.good:
        groups = _chunks(alignment, text)
        for index, group in enumerate(groups):
            next_start = groups[index + 1][0].start if index + 1 < len(groups) else None
            piece = _piece(text, group[0].start, group[-1].end, next_start)
            found.append([group[0].s, group[-1].e, piece])
    else:
        ranges = _sentences(text)
        lengths = [max(1, end - start) for start, end in ranges]
        clock = 0.0
        for (start, end), length in zip(ranges, lengths, strict=True):
            span = alignment.seconds * length / sum(lengths)
            found.append([clock, clock + span, " ".join(text[start:end].split())])
            clock += span
    for index, (start, end, _piece_text) in enumerate(found):
        limit = found[index + 1][0] if index + 1 < len(found) else max(end, alignment.seconds)
        found[index][1] = min(max(end, start + SUBTITLE_MIN_SECONDS), max(limit, end))
    return [
        Subtitle(start, end, anecdotes.mask(piece, protagonists)) for start, end, piece in found
    ]


def name_spans(text, protagonists):
    """(start, end) characters of every mention of the protagonists (what `mask` hides)."""
    from catalog.models import PersonNickname

    nicknames = {}
    for person_id, nickname in PersonNickname.objects.filter(
        person_id__in=[p.pk for p in protagonists]
    ).values_list("person_id", "text"):
        nicknames.setdefault(person_id, []).append(nickname)
    terms = set()
    for person in protagonists:
        terms |= anecdotes.terms_for(person, nicknames.get(person.pk, []))
    return sorted(anecdotes.spans(text, terms))


def beeps(alignment, text, protagonists):
    """(start, end) seconds of the voice to cover with the beep (3.3): each name of a
    protagonist, 60 ms more on each side; the whole sentence when the text is far from
    what was told."""
    mentions = name_spans(text, protagonists)
    if not mentions:
        return []
    found = []
    if alignment.good:
        for start, end in mentions:
            inside = [t for t in alignment.tokens if t.start < end and start < t.end]
            if inside:
                found.append((inside[0].s - BEEP_MARGIN, inside[-1].e + BEEP_MARGIN))
    else:
        for sub in subtitles(alignment, text, []):
            if anecdotes.MASK in anecdotes.mask(sub.text, protagonists):
                found.append((sub.start, sub.end))
    return _merge([(max(0.0, s), min(alignment.seconds or e, e)) for s, e in found])


def _merge(spans):
    merged = []
    for start, end in sorted(spans):
        if end <= start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def alignment_for(anecdote):
    return align(anecdote.narration_words or [], anecdote.text, anecdote.narration_seconds)


def realign(anecdote):
    """After the text changes: only the hash (the alignment itself is computed when the
    video is made; it is quick, nothing is transcribed again)."""
    if anecdote.narration_words is None:
        return False
    Anecdote.objects.filter(pk=anecdote.pk).update(narration_text_hash=text_hash(anecdote.text))
    anecdote.narration_text_hash = text_hash(anecdote.text)
    return True


def far_from_told(anecdote):
    """«El texto es bastante distinto de lo que contaste»: only with the words."""
    if not anecdote.narration_words:
        return False
    return not alignment_for(anecdote).good


# ---------------------------------------------------------------------------
# Uploading (web)
# ---------------------------------------------------------------------------


def limits():
    return settings.ANECDOTE_NARRATION_MIN_SECONDS, settings.ANECDOTE_NARRATION_MAX_SECONDS


def _seconds_of(path):
    try:
        return stories.duration_of(path)
    except Exception:
        return 0.0


def receive(user, uploaded):
    """«Siguiente» of «Cuéntala»: the recording to the incoming folder, its text and word
    times from `stt` (None if it could not). Returns the upload. Raises ValidationError."""
    if uploaded is None or not uploaded.size:
        raise ValidationError(_("No ha llegado ninguna grabación."))
    suffix = stories._audio_suffix(uploaded)
    name = story_storage.receive(uploaded, suffix)
    path = story_storage.incoming_path(name)
    minimum, maximum = limits()
    seconds = _seconds_of(path)
    if seconds and seconds < minimum:
        story_storage.delete_incoming(name)
        raise ValidationError(
            _("La grabación es muy corta: cuéntala en al menos %(min)d segundos.")
            % {"min": minimum}
        )
    text, words = "", None
    if stt.available():
        try:
            text, words = _transcribe(path, maximum)
        except stt.SttError as exc:
            logger.info("event=narration_stt_failed error=%s", type(exc).__name__)
            text, words = "", None
    upload = AnecdoteNarrationUpload.objects.create(
        user=user,
        incoming_name=name,
        seconds=round(min(seconds, maximum), 1),
        text=text,
        words=words,
    )
    logger.info(
        "event=narration_received upload=%s seconds=%.1f words=%s",
        upload.pk,
        upload.seconds,
        len(words) if words is not None else "none",
    )
    return upload


def _transcribe(path, maximum, timeout=stt.TRANSCRIBE_TIMEOUT):
    """(text, words) of an audio file: a WAV for `stt` in a temporary folder."""
    with tempfile.TemporaryDirectory(prefix="phototag-narration-") as folder:
        wav = Path(folder) / "narration.wav"
        try:
            stt.to_wav(path, wav, seconds=maximum)
            return stt.transcribe_wav_words(wav, timeout=timeout)
        finally:
            wav.unlink(missing_ok=True)


def upload_for(user, pk):
    """The user's own upload, still unused, or None."""
    if not str(pk or "").isdigit():
        return None
    return AnecdoteNarrationUpload.objects.filter(pk=pk, user=user).first()


def attach(anecdote, upload):
    """Publishing (or re-narrating): the recording goes to the worker. The previous
    narration stays until the new one is ready."""
    previous = anecdote.narration_incoming
    Anecdote.objects.filter(pk=anecdote.pk).update(
        narration_incoming=upload.incoming_name,
        narration_incoming_words=upload.words,
        narration_status=Status.PROCESSING,
        narration_error="",
        narration_failed_at=None,
    )
    anecdote.narration_incoming = upload.incoming_name
    anecdote.narration_incoming_words = upload.words
    anecdote.narration_status = Status.PROCESSING
    upload.delete()  # the file now belongs to the anecdote
    if previous and previous != upload.incoming_name:
        story_storage.delete_incoming(previous)


def renarrate(user, anecdote, upload):
    """«Volver a narrar» (or «Narrarla» an old one): only its author or an administrator."""
    if not anecdotes.can_change(user, anecdote):
        raise PermissionDenied
    attach(anecdote, upload)
    audit.log(user, "anecdote.narrate", anecdote, again=bool(anecdote.narration_key))


def purge_uploads(now=None):
    """Nightly: recordings nobody published within 24 h."""
    limit = (now or timezone.now()) - datetime.timedelta(hours=UPLOAD_HOURS)
    done = 0
    for upload in AnecdoteNarrationUpload.objects.filter(created_at__lt=limit):
        story_storage.delete_incoming(upload.incoming_name)
        upload.delete()
        done += 1
    if done:
        logger.info("event=narration_uploads_purged count=%s", done)
    return done


# ---------------------------------------------------------------------------
# The worker
# ---------------------------------------------------------------------------


def _process(anecdote):
    """(key, seconds, words): the archive's audio and, if missing, its words."""
    archive.ensure_writable()
    source = story_storage.incoming_path(anecdote.narration_incoming)
    key = story_storage.new_key()
    target = story_storage.path(key)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="phototag-narration-") as work:
        converted = Path(work) / "narration.m4a"
        stories.convert(source, converted, seconds=settings.ANECDOTE_NARRATION_MAX_SECONDS)
        seconds = stories.duration_of(converted)
        if seconds < 0.5:
            raise ValueError("no sound left after trimming the silences")
        # The silences trimmed move the times: the words are always those of this audio.
        words = None
        if settings.STT_URL:
            try:
                words = _transcribe(
                    converted,
                    settings.ANECDOTE_NARRATION_MAX_SECONDS,
                    timeout=WORKER_TRANSCRIBE_TIMEOUT,
                )[1]
            except stt.SttError as exc:
                logger.info("event=narration_words_later anecdote=%s error=%s", anecdote.pk, exc)
        partial = target.with_name(f".{target.name}.partial")
        partial.write_bytes(converted.read_bytes())
        partial.replace(target)
    return key, seconds, words


def process_pending(limit=3, now=None):
    """Worker job: narrations received (new ones, and failed ones the next night), and the
    words of ready narrations that still lack them."""
    now = now or timezone.now()
    done = 0
    retry = now - datetime.timedelta(hours=20)
    pending = (
        Anecdote.objects.exclude(narration_incoming="")
        .filter(
            Q(narration_status=Status.PROCESSING)
            | Q(narration_status=Status.FAILED, narration_failed_at__lt=retry)
        )
        .order_by("pk")
    )
    for anecdote in pending[:limit]:
        done += _process_one(anecdote, now)
    for anecdote in Anecdote.objects.filter(
        narration_status=Status.READY, narration_words__isnull=True
    ).exclude(narration_key="")[:limit]:
        _words_later(anecdote)
    return done


def _process_one(anecdote, now):
    try:
        key, seconds, words = _process(anecdote)
    except Exception as exc:
        logger.exception("event=narration_failed anecdote=%s", anecdote.pk)
        with translation.override(settings.LANGUAGE_CODE):
            error = _("No se ha podido procesar el audio.")
            if isinstance(exc, ValueError):
                error = _("No se oye nada en el audio.")
        Anecdote.objects.filter(pk=anecdote.pk).update(
            narration_status=Status.FAILED, narration_error=error, narration_failed_at=now
        )
        return 0
    with transaction.atomic():
        old_key = anecdote.narration_key
        incoming = anecdote.narration_incoming
        Anecdote.objects.filter(pk=anecdote.pk).update(
            narration_key=key,
            narration_seconds=round(seconds, 2),
            narration_status=Status.READY,
            narration_words=words,
            narration_text_hash=text_hash(anecdote.text) if words is not None else "",
            narration_incoming="",
            narration_incoming_words=None,
            narration_error="",
            narration_failed_at=None,
        )
        if old_key and old_key != key:  # the old narration goes only now (1.2)
            FileCleanup.objects.create(kind=FileCleanup.Kind.STORY, name=old_key)
    story_storage.delete_incoming(incoming)
    anecdote.refresh_from_db()
    award(anecdote)
    logger.info(
        "event=narration_ready anecdote=%s seconds=%.1f words=%s",
        anecdote.pk,
        seconds,
        len(words) if words is not None else "later",
    )
    return 1


def _words_later(anecdote):
    """`stt` was not there when it was processed: its words now."""
    try:
        words = _transcribe(
            story_storage.path(anecdote.narration_key),
            settings.ANECDOTE_NARRATION_MAX_SECONDS,
            timeout=WORKER_TRANSCRIBE_TIMEOUT,
        )[1]
    except (stt.SttError, ValueError, OSError):
        return False
    Anecdote.objects.filter(pk=anecdote.pk).update(
        narration_words=words, narration_text_hash=text_hash(anecdote.text)
    )
    return True


def award(anecdote):
    """+5 for a narrated anecdote (15 with the 10 of publishing it), once."""
    from gamification.services import scoring

    if anecdote.author is None or not anecdote.narration_key:
        return
    scoring.safe(scoring.award)(anecdote.author, *POINTS, anecdote)


# ---------------------------------------------------------------------------
# Listening
# ---------------------------------------------------------------------------


def can_listen(user, anecdote):
    """The narration as it was told (with the names) only for whoever has the anecdote
    complete: its author and whoever has seen it (3.6)."""
    if not (user and user.is_authenticated) or not anecdote.narration_key:
        return False
    if anecdote.hidden_from_quiz:
        return anecdotes.visible_for(user).filter(pk=anecdote.pk).exists()
    return anecdote.pk in anecdotes.revealed_ids(user, [anecdote.pk])
