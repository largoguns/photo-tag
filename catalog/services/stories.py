"""Voice stories about the photos (docs/spec/voice-stories.md).

The web records the story and leaves the audio in the incoming folder; the worker
converts it (AAC in M4A, mono, 64 kbps, loudness normalized, silences trimmed) and marks
it ready. Stories are not voted: only their author or an administrator change them.
"""

import json
import logging
import subprocess
import tempfile
from pathlib import Path

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone, translation
from django.utils.translation import gettext as _

from accounts.services import audit
from catalog.models import Face, FileCleanup, Person, PhotoStory
from catalog.services import archive, story_storage, vetoes

logger = logging.getLogger("catalog")

SUMMARY_MAX = 500  # «De qué va», with an audio
TEXT_MAX = 5000  # a story written instead of recorded
VISIT_TEXT_MAX = 20000  # the transcript of a visit's clip (docs/spec/visits.md)
POINTS = ("story", 10)  # once per photo and user, for a story worth listening to
MIN_AUDIO_SECONDS = 20
MIN_TEXT_CHARS = 200
FFMPEG_TIMEOUT_SECONDS = 300
# Silences trimmed at both ends; loudness normalized (EBU R128) for every phone and mic.
SILENCE = "silenceremove=start_periods=1:start_duration=0.3:start_threshold=-45dB"
AUDIO_FILTER = f"{SILENCE},areverse,{SILENCE},areverse,loudnorm=I=-16:TP=-1.5:LRA=11"
AUDIO_TYPES = ("audio/", "video/webm", "video/mp4", "video/quicktime", "video/3gpp")


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def default_persons(photo, user=None):
    """Who the story mentions unless told otherwise: the accepted persons of the photo."""
    vetoed = vetoes.vetoed_ids(user) if user is not None else set()
    persons = []
    faces = Face.objects.filter(
        photo=photo, status=Face.Status.ACTIVE, person__isnull=False
    ).select_related("person")
    for face in faces.order_by("x", "id"):
        if face.person not in persons and face.person_id not in vetoed:
            persons.append(face.person)
    return persons


def for_photo(photo, user):
    """Stories of a photo for `user`: ready ones, and their own (or every one for an
    administrator) while processing or failed. Persons vetoed by `user` are left out."""
    stories = list(
        PhotoStory.objects.filter(photo=photo)
        .exclude(status=PhotoStory.Status.DRAFT)  # not even for its author (visits.md)
        .select_related("author", "told_by")
        .prefetch_related("persons")
        .order_by("created_at", "id")
    )
    shown = [s for s in stories if s.status == PhotoStory.Status.READY or can_change(user, s)]
    _decorate(shown, user)
    return shown


def ready():
    return PhotoStory.objects.filter(status=PhotoStory.Status.READY)


def about_person(person, user):
    """Ready stories that mention `person` or that they tell, newest first."""
    from django.db.models import Q

    stories = list(
        ready()
        .filter(Q(persons=person) | Q(told_by=person))
        .distinct()
        .select_related("author", "told_by", "photo")
        .prefetch_related("persons")
        .order_by("-created_at", "-id")
    )
    _decorate(stories, user)
    return stories


def for_person_page(person, user):
    """The stories of a person's page: `person_voices`, those with their voice, apart from
    the others that mention them."""
    voices, others = [], []
    for story in about_person(person, user):
        own = story.told_by_id == person.pk and story.has_audio
        (voices if own else others).append(story)
    return {"person_voices": voices, "person_stories": others}


def recent(user, count=3):
    stories = list(
        ready()
        .select_related("author", "told_by", "photo")
        .prefetch_related("persons")
        .order_by("-created_at", "-id")[:count]
    )
    _decorate(stories, user)
    return stories


def _decorate(stories, user):
    """Chips without the persons `user` vetoed (the story itself is shown), and what the
    user may do with each one."""
    vetoed = vetoes.vetoed_ids(user)
    visits = _visit_dates(stories)
    for story in stories:
        story.visit_when = visits.get(story.pk)  # «Visita del 23 de diciembre»
        story.text_max = _text_limit(story.has_audio, story.pk in visits)
        story.shown_persons = [p for p in story.persons.all() if p.pk not in vetoed]
        story.editable = can_change(user, story)
        story.teller = teller_name(story)
        story.recorded_by = (
            story.author.get_display_name() if story.told_by_id and story.author else ""
        )


def _visit_dates(stories):
    """{story pk: «23 de diciembre»} of the stories cut from a visit (visits.md)."""
    from catalog.models import VisitPhoto
    from catalog.services.visits import day_label

    rows = VisitPhoto.objects.filter(story__in=[s.pk for s in stories]).select_related("visit")
    return {row.story_id: day_label(row.visit.when) for row in rows}


def teller_name(story):
    if story.told_by_id:
        return story.told_by.shown_name
    return story.author.get_display_name() if story.author else _("Alguien")


def can_change(user, story):
    return bool(user and user.is_authenticated) and (
        user.is_catalog_admin or story.author_id == user.pk
    )


# ---------------------------------------------------------------------------
# Changes
# ---------------------------------------------------------------------------


def _persons(ids):
    ids = [int(pk) for pk in ids if str(pk).isdigit()]
    found = []
    for person in Person.objects.filter(pk__in=ids):
        person = person.resolved()
        if person not in found and not person.is_provisional:
            found.append(person)
    return found


def _text_limit(with_audio, from_visit=False):
    if from_visit:
        return VISIT_TEXT_MAX
    return SUMMARY_MAX if with_audio else TEXT_MAX


def _clean_text(text, with_audio, from_visit=False):
    text = (text or "").strip()
    limit = _text_limit(with_audio, from_visit)
    if len(text) > limit:
        raise ValidationError(
            _("El texto es demasiado largo: como mucho %(max)s caracteres.") % {"max": limit}
        )
    return text


def _audio_suffix(uploaded):
    if uploaded.size > settings.STORY_MAX_UPLOAD_MB * 1024 * 1024:
        raise ValidationError(
            _("El audio es demasiado grande: como mucho %(max)s MB.")
            % {"max": settings.STORY_MAX_UPLOAD_MB}
        )
    content_type = (uploaded.content_type or "").split(";")[0].strip().lower()
    suffix = Path(uploaded.name or "").suffix.lower()
    if not content_type.startswith(AUDIO_TYPES) and suffix not in story_storage.INCOMING_SUFFIXES:
        raise ValidationError(_("Ese fichero no es un audio."))
    if suffix not in story_storage.INCOMING_SUFFIXES:
        suffix = ".webm" if "webm" in content_type else ".m4a"
    return suffix


def create(user, photo, *, audio=None, text="", person_ids=None, told_by=None):
    """A new story: recorded (`audio`, an UploadedFile) or written (`text`)."""
    text = _clean_text(text, audio is not None)
    if audio is None and not text:
        raise ValidationError(_("Graba la historia o escríbela."))
    suffix = _audio_suffix(audio) if audio is not None else ""
    persons = default_persons(photo, user) if person_ids is None else _persons(person_ids)
    if told_by is not None:
        told_by = told_by.resolved()
    incoming = story_storage.receive(audio, suffix) if audio is not None else ""
    try:
        with transaction.atomic():
            story = PhotoStory.objects.create(
                photo=photo,
                author=user,
                told_by=told_by,
                text=text,
                incoming_name=incoming,
                status=PhotoStory.Status.PROCESSING if audio else PhotoStory.Status.READY,
                ready_at=None if audio else timezone.now(),
            )
            story.persons.set(persons)
            audit.log(user, "story.create", photo, story=story.pk, audio=bool(audio))
    except Exception:
        story_storage.delete_incoming(incoming)
        raise
    if not audio:
        _became_ready(story)
    return story


def edit(user, story, *, text, person_ids):
    if not can_change(user, story):
        raise PermissionDenied
    story.text = _clean_text(text, story.has_audio, story.visit_photos.exists())
    if not story.text and not story.has_audio:
        raise ValidationError(_("Una historia escrita necesita su texto."))
    with transaction.atomic():
        story.save(update_fields=["text", "updated_at"])
        story.persons.set(_persons(person_ids))
        audit.log(user, "story.edit", story.photo, story=story.pk)
    _award_or_revoke(story.author, story.photo)
    _changed(story.photo)


def delete(user, story):
    if not can_change(user, story):
        raise PermissionDenied
    author, photo = story.author, story.photo
    with transaction.atomic():
        audit.log(user, "story.delete", photo, story=story.pk, author=story.author_id)
        if story.audio_key:
            FileCleanup.objects.create(kind=FileCleanup.Kind.STORY, name=story.audio_key)
        incoming = story.incoming_name
        story.delete()
    story_storage.delete_incoming(incoming)  # the web may write the incoming folder
    _award_or_revoke(author, photo)
    _changed(photo)


def retry(user, story):
    if not can_change(user, story):
        raise PermissionDenied
    if story.status != PhotoStory.Status.FAILED or not story.incoming_name:
        return
    PhotoStory.objects.filter(pk=story.pk).update(status=PhotoStory.Status.PROCESSING, error="")


def worth_points(story):
    if story.status != PhotoStory.Status.READY:
        return False
    if story.audio_key and (story.duration_seconds or 0) >= MIN_AUDIO_SECONDS:
        return True
    return len(story.text) >= MIN_TEXT_CHARS


def _award_or_revoke(author, photo):
    """+10 once per photo and user for a story worth it; withdrawn if none is left."""
    from gamification.models import ScoreEvent
    from gamification.services import scoring

    if author is None:
        return
    stories = PhotoStory.objects.filter(photo=photo, author=author)
    if any(worth_points(s) for s in stories):
        scoring.safe(scoring.award)(author, POINTS[0], POINTS[1], photo)
    else:
        ScoreEvent.objects.filter(
            user=author, reason=POINTS[0], ref_type="catalog.photo", ref_id=str(photo.pk)
        ).delete()


def _became_ready(story):
    _award_or_revoke(story.author, story.photo)
    _changed(story.photo)


def _changed(photo):
    """The text of the stories goes to the export (dc:Description): export it again."""
    from catalog.models import Photo

    Photo.objects.filter(pk=photo.pk).update(catalog_changed_at=timezone.now())


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------


def duration_of(path):
    """Seconds of an audio file (ffprobe), or 0 if it has none."""
    result = subprocess.run(  # noqa: S603 (fixed arguments)
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return float(json.loads(result.stdout).get("format", {}).get("duration") or 0)


def convert(source, target, seconds=None):
    """AAC in M4A, mono, 64 kbps, silences trimmed and loudness normalized."""
    subprocess.run(  # noqa: S603 (fixed arguments)
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-i",
            str(source),
            "-vn",
            "-af",
            AUDIO_FILTER,
            "-ac",
            "1",
            "-ar",
            "44100",
            "-c:a",
            "aac",
            "-b:a",
            "64k",
            "-t",
            str(seconds or settings.STORY_MAX_SECONDS),
            "-movflags",
            "+faststart",
            str(target),
        ],
        capture_output=True,
        timeout=FFMPEG_TIMEOUT_SECONDS,
        check=True,
    )


def _process(story):
    archive.ensure_writable()  # the audio goes to the archive (docs/spec/drive-storage.md)
    source = story_storage.incoming_path(story.incoming_name)
    key = story_storage.new_key()
    target = story_storage.path(key)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as work:
        converted = Path(work) / "story.m4a"
        convert(source, converted)
        seconds = duration_of(converted)
        if seconds < 0.5:
            raise ValueError("no sound left after trimming the silences")
        partial = target.with_name(f".{target.name}.partial")
        partial.write_bytes(converted.read_bytes())
        partial.replace(target)
    return key, seconds


def process_pending(limit=5):
    """Worker job: convert the stories received. Returns how many became ready."""
    done = 0
    pending = PhotoStory.objects.filter(status=PhotoStory.Status.PROCESSING).exclude(
        incoming_name=""
    )
    for story in pending.select_related("photo", "author")[:limit]:
        try:
            key, seconds = _process(story)
        except Exception as exc:
            logger.exception("event=story_failed story=%s", story.pk)
            with translation.override(settings.LANGUAGE_CODE):  # shown later, in Spanish
                error = _("No se ha podido procesar el audio.")
                if isinstance(exc, ValueError):
                    error = _("No se oye nada en el audio.")
            PhotoStory.objects.filter(pk=story.pk).update(
                status=PhotoStory.Status.FAILED, error=error, updated_at=timezone.now()
            )
            continue
        incoming = story.incoming_name
        PhotoStory.objects.filter(pk=story.pk).update(
            status=PhotoStory.Status.READY,
            audio_key=key,
            duration_seconds=round(seconds, 1),
            incoming_name="",
            error="",
            updated_at=timezone.now(),
            ready_at=timezone.now(),
        )
        story.refresh_from_db()
        story_storage.delete_incoming(incoming)
        _became_ready(story)
        done += 1
        logger.info("event=story_ready story=%s seconds=%.1f", story.pk, seconds)
    return done
