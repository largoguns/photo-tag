"""What the worker does with a visit: joining, cutting, transcribing and the suggestions
(docs/spec/visits.md, 5 and 6). ffmpeg and the engines are stand-ins, but for the last test."""

import json
import logging
import shutil
import subprocess
from datetime import timedelta

import pytest
from django.utils import timezone, translation

from catalog.models import (
    AiProviderStatus,
    EventType,
    Location,
    Person,
    PhotoStory,
    Relationship,
    Visit,
    VisitMark,
    VisitSuggestion,
)
from catalog.services import (
    name_mask,
    stories,
    story_storage,
    stt,
    text_ai,
    visit_extraction,
    visit_processing,
    visit_storage,
)
from tests.catalog import visit_helpers as make
from tests.helpers import add_event

pytestmark = pytest.mark.django_db

needs_ffmpeg = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg not installed"
)


class Engine:
    """A text engine that notes what it is sent and answers what it is told."""

    name, model, paid = "fake", "fake-1", False

    def __init__(self, *answers):
        self.answers, self.sent = list(answers), []

    def text(self, system, user):
        self.sent.append(user)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, str) else json.dumps(answer), 10, 10, {}

    def cost(self, *_tokens):
        return 0


@pytest.fixture
def engine():
    from scanner.services import text_ai as engines

    def use(*answers):
        fake = Engine(*answers)
        engines.use_engine(fake)
        return fake

    yield use
    engines.use_engine(None)


@pytest.fixture(autouse=True)
def recogniser():
    """Knows «Lola» and nobody else: what it misses is for the safety net."""

    def find(text):
        import re

        return [m.span() for m in re.finditer("Lola", text)]

    name_mask.use_recogniser(find)
    yield
    name_mask.use_recogniser(None)


@pytest.fixture
def papa(db):
    papa = make.person("José García", "Papá", birth=1952, sex="male")
    make.parent(papa, make.person("Rosario Gil", "Mamá Rosario", birth=1925, sex="female"))
    return papa


@pytest.fixture
def visit(alice, papa, data_dirs):
    photos = [make.photo(i, faces=[(papa, 100), (None, 600)]) for i in (1, 2)]
    visit = make.ready(alice, papa, photos, status="uploaded")
    visit.upload_info = {
        "session": make.SESSION,
        "chunks": 3,
        "takes": [{"index": 0, "start": 0, "end": 20}, {"index": 1, "start": 20, "end": 60}],
    }
    visit.save()
    for index, take in ((0, 0), (1, 0), (2, 1)):
        visit_storage.save_chunk(visit, index, take, ".webm", f"<{index}>".encode())
    return visit


@pytest.fixture
def ffmpeg(monkeypatch):
    """No ffmpeg: files with the text of what would have been done, 21 and 40 s takes."""
    calls = {"cuts": [], "joined": None, "takes": {}}

    def wav_of(source, target):
        calls["takes"][source.name] = source.read_bytes()
        target.write_bytes(b"wav")
        return {"take-0": 21.0, "take-1": 40.0}[source.stem]

    def join_takes(sources, target):
        calls["joined"] = [source.name for source in sources]
        target.write_bytes(b"joined")

    def cut(source, segments, target):
        assert source.read_bytes() == b"joined"
        calls["cuts"].append(visit_processing.merged(segments))
        target.write_bytes(b"clip")

    monkeypatch.setattr(visit_processing, "_wav_of", wav_of)
    monkeypatch.setattr(visit_processing, "join_takes", join_takes)
    monkeypatch.setattr(visit_processing, "cut", cut)
    monkeypatch.setattr(
        stories, "convert", lambda source, target, seconds=None: target.write_bytes(b"m4a")
    )
    monkeypatch.setattr(
        stories, "duration_of", lambda path: 61.0 if path.name == "visit.m4a" else 25.0
    )
    return calls


@pytest.fixture
def speech(settings, monkeypatch):
    """The transcription answers `text` for every clip."""
    settings.STT_URL = "http://stt.test"
    said = {"text": "Esa es Lola, mi prima.", "seconds": 24.0}

    def transcribe(_wav, _work):
        if isinstance(said["text"], Exception):
            raise said["text"]
        return said["text"], said["seconds"]

    monkeypatch.setattr(visit_processing, "transcribe", transcribe)
    return said


def _segments(visit, *segments):
    for row, own in zip(visit.photos.all(), segments, strict=True):
        row.segments = own
        row.save()


# --- Joining and cutting ----------------------------------------------------------------


def test_joins_the_takes_and_moves_the_times(visit, ffmpeg, settings):
    settings.STT_URL = ""
    settings.VISIT_EXTRACTION_ENGINE = "off"
    _segments(visit, [[0, 10], [30, 60]], [[10, 30]])
    VisitMark.objects.create(visit=visit, at_seconds=25)
    assert visit_processing.process_pending() == 1
    visit.refresh_from_db()
    assert ffmpeg["takes"] == {"take-0.webm": b"<0><1>", "take-1.webm": b"<2>"}
    assert ffmpeg["joined"] == ["take-0.wav", "take-1.wav"]
    # The first take was 21 s long, not 20: what came after moves one second.
    assert [row.segments for row in visit.photos.all()] == [[[0, 10], [31, 61]], [[10, 31]]]
    assert visit.marks.get().at_seconds == 26
    assert visit_storage.path(visit.audio_key).read_bytes() == b"joined"
    assert visit.duration_seconds == 61 and visit.status == "review"
    assert visit_storage.chunks(visit) == {}
    # A photo seen twice: one clip with both segments.
    assert ffmpeg["cuts"] == [[[0, 10], [31, 61]], [[10, 31]]]


def test_the_clip_is_a_draft_nobody_sees(visit, ffmpeg, speech, alice, papa, client, settings):
    settings.VISIT_EXTRACTION_ENGINE = "off"
    _segments(visit, [[0, 30]], [])
    visit_processing.process_pending()
    row, unseen = visit.photos.all()
    story = row.story
    assert story.status == "draft" and story.told_by == papa and story.author == alice
    assert story.text == "Esa es Lola, mi prima." == row.transcript
    assert story_storage.path(story.audio_key).read_bytes() == b"m4a"
    assert row.save_story and unseen.story is None and not unseen.save_story
    assert stories.for_photo(row.photo, alice) == []
    assert stories.about_person(papa, alice) == [] and stories.recent(alice) == []
    client.force_login(alice)
    from django.urls import reverse

    assert client.get(reverse("story_audio", args=[story.pk])).status_code == 404
    assert client.post(reverse("story_delete", args=[story.pk])).status_code == 404


def test_little_speech_is_not_kept_by_default(visit, ffmpeg, speech, settings):
    settings.VISIT_EXTRACTION_ENGINE = "off"
    speech["seconds"] = 12
    _segments(visit, [[0, 30]], [])
    visit_processing.process_pending()
    assert not visit.photos.first().save_story


def test_a_failure_keeps_the_audio(visit, ffmpeg, monkeypatch, caplog):
    def broken(*_args):
        raise subprocess.CalledProcessError(1, "ffmpeg")

    monkeypatch.setattr(visit_processing, "join_takes", broken)
    assert visit_processing.process_pending() == 0
    visit.refresh_from_db()
    assert visit.status == "failed" and visit.error
    assert len(visit_storage.chunks(visit)) == 3


def test_a_busy_transcription_waits(visit, ffmpeg, speech):
    _segments(visit, [[0, 30]], [])
    speech["text"] = stt.Busy()
    assert visit_processing.process_pending() == 0
    visit.refresh_from_db()
    assert visit.status == "processing" and visit.attempts == 1
    assert visit.retry_at > timezone.now()
    clip = visit.photos.first().story_id
    assert visit_processing.process_pending() == 0  # not before its time
    speech["text"] = "Hola."
    visit_processing.process_pending(now=timezone.now() + timedelta(hours=1))
    visit.refresh_from_db()
    assert visit.status == "review" and visit.photos.first().story_id == clip


# --- Transcribing -----------------------------------------------------------------------


def test_windows_overlap(settings):
    settings.STT_MAX_SECONDS = 240
    assert visit_processing.windows(150) == [(0.0, 150)]
    assert visit_processing.windows(400) == [(0.0, 200), (195.0, 200), (390.0, 10)]


@pytest.mark.parametrize(
    "before, after, whole",
    [
        ("Fuimos a la playa con", "la playa con mi padre", "Fuimos a la playa con mi padre"),
        # The word cut in half at the end of one is whole in the other.
        ("y vino mi tía Encar", "vino mi tía Encarna a verlos", "y vino mi tía Encarna a verlos"),
        ("Era en Córdoba.", "En cordoba, sí.", "Era en Córdoba. sí."),
        ("Una cosa.", "Otra distinta.", "Una cosa. Otra distinta."),
        ("", "Solo esto.", "Solo esto."),
    ],
)
def test_the_overlap_is_not_repeated(before, after, whole):
    assert visit_processing.join_texts(before, after) == whole


def test_transcribe_joins_the_windows(settings, monkeypatch, tmp_path):
    settings.STT_MAX_SECONDS = 240
    monkeypatch.setattr(stt, "wav_seconds", lambda _path: 300)
    starts = []
    monkeypatch.setattr(
        visit_processing, "_window_wav", lambda _s, start, _l, _t: starts.append(start)
    )
    answers = iter(
        [
            ("Vivíamos en la calle Real", [{"w": "x", "s": 0, "e": 199}]),
            ("la calle Real con mis padres", [{"w": "x", "s": 0, "e": 10}]),
        ]
    )
    monkeypatch.setattr(stt, "transcribe_wav_words", lambda _path, timeout: next(answers))
    text, spoken = visit_processing.transcribe(tmp_path / "clip.wav", tmp_path)
    assert text == "Vivíamos en la calle Real con mis padres"
    assert starts == [0.0, 195.0]
    assert spoken == 205  # the overlap counts once


# --- What is sent -----------------------------------------------------------------------


def _one(visit, transcript="Esa es Lola, mi prima. Yo tenía 17 años.", **photo):
    """The first photo of the visit, ready for its suggestions."""
    row = visit.photos.first()
    for name, value in photo.items():
        setattr(row.photo, name, value)
    row.photo.save()
    row.transcript = transcript
    row.transcribed = True
    row.save()
    return row


def test_no_name_is_sent(visit, engine, alice, papa):
    fake = engine([])
    rosario = Person.objects.get(display_name="Rosario Gil")
    place = Location.objects.create(name="Casa de Lola", name_key="casa de lola")
    row = _one(
        visit,
        "Esa es Lola, mi prima, con mamá Rosario y Rosario Gil. Papá soy yo, José García. "
        "Y vino Hermenegilda. Fue en Córdoba, en 1969.",
        location=place,
    )
    face = row.photo.faces.get(person=None)
    VisitMark.objects.create(visit=visit, at_seconds=1, photo=row.photo, face=face)
    boda = EventType.objects.get(name="Boda")
    add_event(row.photo, boda, "Boda de Rosario y Lola")
    visit_extraction.extract(row)
    (message,) = fake.sent
    for name in ("Lola", "Rosario", "Gil", "José", "García", "Papá", "Hermenegilda", "Alicia"):
        assert name.lower() not in message.lower(), name
    assert f"[P{rosario.pk}]" in message and "[YO]" in message
    assert "Esa es [N1], mi prima" in message and "Casa de [N1]" in message
    assert "Córdoba" in message and "1969" in message and "nacimiento: 1952" in message
    assert "izquierda: [YO]; derecha: cara sin nombre" in message
    assert "acercaron estas caras: derecha (cara sin nombre)" in message
    row.refresh_from_db()
    assert row.extraction == "done" and row.mask_map["[N1]"] == "Lola"


def test_the_versions_on_screen_are_in_the_message(visit):
    row = visit.photos.select_related("photo", "visit").first()
    masker = visit_extraction.name_mask.Masker()
    assert not any("Versión" in line for line in visit_extraction.context(row, masker)[0])
    row.shown_kind = "color"
    VisitMark.objects.create(
        visit=visit, photo=row.photo, at_seconds=1, kind="version", shown_kind="original"
    )
    lines, _people = visit_extraction.context(row, masker)
    assert "Versión de la foto en pantalla: original, coloreada" in lines


def test_a_leak_stops_the_message(visit, engine, monkeypatch, caplog):
    fake = engine([])
    row = _one(visit)
    monkeypatch.setattr(name_mask.Masker, "finish", lambda self, text: text + " Rosario")
    with caplog.at_level(logging.INFO):
        visit_extraction.extract(row)
    assert fake.sent == [] and row.extraction == "blocked" and row.mask_map == {}
    assert f"event=visit_mask_leak visit={visit.pk}" in caplog.text
    assert "Rosario" not in caplog.text and "Lola" not in caplog.text


def test_without_the_recogniser_the_visit_fails_and_sends_nothing(
    visit, ffmpeg, speech, engine, settings
):
    fake = engine([])
    name_mask.use_recogniser(None)
    name_mask.release()
    settings.VISIT_NER_MODEL = "no_such_model"
    _segments(visit, [[0, 30]], [])
    visit_processing.process_pending()
    visit.refresh_from_db()
    assert visit.status == "failed" and fake.sent == []


# --- What comes back --------------------------------------------------------------------


def _suggestions(row):
    return {s.kind: s for s in row.suggestions.all()}


def test_tokens_become_people_again(visit, engine, papa):
    engine(
        [
            {
                "kind": "face_name",
                "payload": {"face_position": "derecha", "person": "[N1]"},
                "quote": "Esa es [N1], mi prima.",
                "confidence": 0.9,
            },
            {
                "kind": "relationship",
                "payload": {"a": "[N1]", "b": "[YO]", "kind": "cousin"},
                "quote": "Esa es [N1], mi prima.",
                "confidence": 0.9,
            },
            {
                "kind": "date",
                "payload": {"age": 17, "person": "[YO]"},
                "quote": "Yo tenía 17 años.",
                "confidence": 0.8,
            },
        ]
    )
    row = _one(visit)
    visit_extraction.extract(row)
    found = _suggestions(row)
    assert set(found) == {"new_person", "face_name", "relationship", "date"}
    assert found["new_person"].payload["name"] == "Lola"
    assert found["face_name"].quote == "Esa es Lola, mi prima."
    assert found["face_name"].payload == {
        "face": row.photo.faces.get(person=None).pk,
        "token": "[N1]",
        "person": None,
    }
    assert found["relationship"].payload["b"] == {"token": "[YO]", "person": papa.pk}
    # 17 years old, born in 1952.
    assert found["date"].payload["value"] == {"precision": "year", "year": 1969}


@pytest.mark.parametrize(
    "item",
    [
        {"kind": "face_name", "payload": {"face_position": "derecha", "person": "[N9]"}},
        {"kind": "face_name", "payload": {"face_position": "derecha", "person": "[P999]"}},
        {"kind": "face_name", "payload": {"face_position": "derecha", "person": "Lola"}},
        {"kind": "face_name", "payload": {"face_position": "arriba", "person": "[N1]"}},
        {"kind": "face_name", "payload": {"face_position": "izquierda", "person": "[YO]"}},
        {"kind": "relationship", "payload": {"a": "[N1]", "b": "[N1]", "kind": "cousin"}},
        {"kind": "relationship", "payload": {"a": "[N1]", "b": "[YO]", "kind": "boss"}},
        {"kind": "date", "payload": {"year": 3000}},
        {"kind": "date", "payload": {"age": 17, "person": "[N1]"}},
        {"kind": "date", "payload": {"year": "hace mucho"}},
        {"kind": "place", "payload": {"name": ""}},
        {"kind": "place", "payload": {"name": "Casa de [N9]"}},
        {"kind": "event", "payload": {"event_type_name": "Aterrizaje"}},
        {"kind": "event", "payload": {"event_type_name": "Boda", "persons": ["[N1]"]}},
        {"kind": "place", "payload": {"name": "Playa"}, "confidence": 0.1},
        {"kind": "secret", "payload": {}},
        {"kind": "date", "payload": "1969"},
        "nothing",
    ],
)
def test_what_does_not_add_up_is_dropped(visit, engine, item):
    engine([item])
    row = _one(visit)
    visit_extraction.extract(row)
    assert row.extraction == "done" and not row.suggestions.exists()


def test_what_is_known_is_not_suggested(visit, engine, papa):
    rosario = Person.objects.get(display_name="Rosario Gil")
    engine(
        [
            {
                "kind": "relationship",
                "payload": {"a": f"[P{rosario.pk}]", "b": "[YO]", "kind": "parent"},
            },
            {"kind": "date", "payload": {"year": 1969}},
            {"kind": "place", "payload": {"name": "la CASA"}},
        ]
    )
    import datetime

    row = _one(
        visit,
        "Rosario Gil estaba allí en 1969.",
        date_value=datetime.date(1969, 1, 1),
        date_precision="year",
        location=Location.objects.create(name="La casa", name_key="la casa"),
    )
    visit_extraction.extract(row)
    assert not row.suggestions.exists()
    assert Relationship.objects.count() == 1


def test_an_event_is_written_as_the_family_did(visit, engine):
    feria = EventType.objects.create(name="Romería del pueblo")
    add_event(make.photo(9), feria, "Romería de San Isidro")
    engine(
        [
            {
                "kind": "event",
                "payload": {
                    "event_type_name": "romería del pueblo",
                    "description": "ROMERÍA  de san isidro",
                },
            }
        ]
    )
    row = _one(visit, "Eso fue la romería de siempre.")
    visit_extraction.extract(row)
    assert _suggestions(row)["event"].payload["description"] == "Romería de San Isidro"


def test_a_wedding_needs_to_know_whose(visit, engine, papa):
    engine(
        [
            {
                "kind": "event",
                "payload": {"event_type_name": "Boda", "description": "Boda de [YO] y [N1]"},
                "quote": "",
            }
        ]
    )
    row = _one(visit, "Es mi boda con Lola.")
    visit_extraction.extract(row)
    found = _suggestions(row)
    assert [who["person"] for who in found["event"].payload["people"]] == [papa.pk, None]
    assert found["new_person"].payload["name"] == "Lola"


def test_an_answer_that_is_not_json_is_asked_again(visit, engine):
    fake = engine(
        "Claro, aquí tienes:", '```json\n[{"kind": "date", "payload": {"year": 1969}}]\n```'
    )
    row = _one(visit)
    visit_extraction.extract(row)
    assert len(fake.sent) == 2 and row.suggestions.count() == 1
    fake = engine("No sé.")
    visit_extraction.extract(row)
    assert row.extraction == "failed" and not row.suggestions.exists()


# --- The engine -------------------------------------------------------------------------


def test_off_skips_the_suggestions(visit, ffmpeg, speech, engine, settings):
    fake = engine([])
    settings.VISIT_EXTRACTION_ENGINE = "off"
    _segments(visit, [[0, 30]], [])
    assert visit_processing.process_pending() == 1
    assert fake.sent == [] and not VisitSuggestion.objects.exists()
    assert visit.photos.first().extraction == "off"


def test_the_free_engine_never_becomes_the_paid_one(settings):
    settings.VISIT_EXTRACTION_ENGINE = "free"
    settings.TEXT_AI_BASE_URL = ""
    settings.GEMINI_API_KEY = "paid"
    assert visit_extraction.engine() is None
    settings.TEXT_AI_BASE_URL, settings.TEXT_AI_API_KEY = "http://router.test/v1", "k"
    settings.TEXT_AI_MODEL = "m"
    assert visit_extraction.engine().name == "openai"


def test_a_paused_engine_leaves_the_visit_for_the_night(visit, ffmpeg, speech, engine, settings):
    settings.TEXT_AI_ENGINE = "openai"
    fake = engine([])
    row = text_ai.status_row()
    AiProviderStatus.objects.filter(pk=row.pk).update(paused_reason="auth", paused_message="x")
    _segments(visit, [[0, 30]], [])
    assert visit_processing.process_pending() == 0
    visit.refresh_from_db()
    assert visit.status == "processing" and fake.sent == []
    assert timezone.localtime(visit.retry_at).hour == 3
    assert visit.photos.first().transcribed  # what is done is done
    AiProviderStatus.objects.filter(pk=row.pk).update(paused_reason="")
    assert visit_processing.process_pending(now=visit.retry_at) == 1
    assert len(fake.sent) == 1


def test_the_daily_limit_waits_too(visit, ffmpeg, speech, engine, settings):
    settings.TEXT_AI_DAILY_MAX = 0
    fake = engine([])
    _segments(visit, [[0, 30]], [])
    assert visit_processing.process_pending() == 0
    visit.refresh_from_db()
    assert visit.status == "processing" and fake.sent == []
    assert timezone.localtime(visit.retry_at).hour == 3


def test_a_passing_problem_is_tried_again_soon_and_then_at_night(
    visit, ffmpeg, speech, engine, settings
):
    from scanner.services.ai_edit import base

    engine(base.Transient("busy"))
    _segments(visit, [[0, 30]], [])
    now = timezone.now()
    for attempt in range(1, 4):
        visit_processing.process_pending(now=now + timedelta(days=attempt))
        visit.refresh_from_db()
        assert visit.attempts == attempt
        assert visit.retry_at < timezone.now() + timedelta(minutes=11)
    visit_processing.process_pending(now=now + timedelta(days=5))
    visit.refresh_from_db()
    assert timezone.localtime(visit.retry_at).hour == 3 and visit.status == "processing"


# --- The notification -------------------------------------------------------------------


def test_the_creator_is_told_once(visit, alice, monkeypatch):
    from notifications.models import PushSubscription
    from notifications.services import push, visits

    sent = []
    monkeypatch.setattr(push, "is_enabled", lambda: True)
    monkeypatch.setattr(push, "send", lambda _s, payload: sent.append(payload) or True)
    PushSubscription.objects.create(
        user=alice, endpoint="https://push.test/1", p256dh="x", auth="y", language="es"
    )
    Visit.objects.filter(pk=visit.pk).update(status="review")
    noon = timezone.localtime().replace(hour=12)
    assert visits.notify_ready(noon.replace(hour=3)) == 0 and not sent  # quiet hours
    assert visits.notify_ready(noon) == 1
    assert visits.notify_ready(noon) == 0
    assert sent[0]["body"] == "La visita a José García está lista para revisar."
    assert sent[0]["url"] == f"/visits/{visit.pk}/review/"


# --- With the real ffmpeg ---------------------------------------------------------------


@needs_ffmpeg
@pytest.mark.video
def test_the_whole_recording_with_ffmpeg(visit, settings, tmp_path):
    settings.STT_URL = ""
    settings.VISIT_EXTRACTION_ENGINE = "off"
    visit_storage.clear_incoming(visit)
    for take, seconds in ((0, 4), (1, 6)):
        source = tmp_path / f"{take}.webm"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i"]
            + [f"sine=frequency=440:duration={seconds}", "-c:a", "libopus", str(source)],
            check=True,
        )
        data = source.read_bytes()  # one file in two pieces, as MediaRecorder sends it
        half = len(data) // 2
        visit_storage.save_chunk(visit, take * 2, take, ".webm", data[:half])
        visit_storage.save_chunk(visit, take * 2 + 1, take, ".webm", data[half:])
    visit.upload_info["takes"] = [
        {"index": 0, "start": 0, "end": 4},
        {"index": 1, "start": 4, "end": 10},
    ]
    visit.save()
    _segments(visit, [[0, 2], [7, 10]], [[2, 7]])
    with translation.override("es"):
        assert visit_processing.process_pending() == 1
    visit.refresh_from_db()
    assert visit.duration_seconds == pytest.approx(10, abs=0.3)
    first, second = visit.photos.all()
    # stories.convert trims up to 0.3 s at each end; the cut itself is exact.
    for row in (first, second):
        assert 4.3 <= row.story.duration_seconds <= 5.1
        clip = tmp_path / f"{row.pk}.wav"
        visit_processing.cut(visit_storage.path(visit.audio_key), row.segments, clip)
        assert stt.wav_seconds(clip) == pytest.approx(5, abs=0.05)
    assert PhotoStory.objects.filter(status="draft").count() == 2
