"""Narrated anecdotes (docs/spec/anecdote-videos.md, section 1): stt's word times, aligning
the corrected text, subtitles and beeps, the upload, the worker and the +15."""

import datetime
import importlib.util
import shutil
import subprocess
from pathlib import Path

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone, translation

from catalog.models import Anecdote, AnecdoteNarrationUpload, FileCleanup, Person
from catalog.services import anecdotes, narration, story_storage, stt
from tests.conftest import make_user

ROOT = Path(__file__).resolve().parents[2]
FFMPEG = shutil.which("ffmpeg") and shutil.which("ffprobe")
needs_ffmpeg = pytest.mark.skipif(not FFMPEG, reason="ffmpeg not installed")
Status = Anecdote.NarrationStatus

TOLD = (
    "Volvíamos de fiesta Aly, María y yo. En la cocina había una empanada gigante. "
    "Mamá la había hecho para Sonia, pero no llegó viva al día siguiente."
)


def words_for(text, start=0.5, step=0.4):
    """The recorded words of `text`: one every `step` seconds."""
    found = []
    for index, token in enumerate(narration.tokens_of(text)):
        s = start + index * step
        found.append({"w": token.word.lower(), "s": round(s, 2), "e": round(s + step * 0.8, 2)})
    return found


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


# ---------------------------------------------------------------------------
# stt: words with times (1.5)
# ---------------------------------------------------------------------------


def server_module():
    spec = importlib.util.spec_from_file_location("stt_server", ROOT / "scripts/stt_server.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_tokens_become_words_with_growing_times():
    module = server_module()
    tokens = ["▁Vol", "ví", "amos", "▁de", "▁fi", "esta", "▁Aly", "."]
    times = [0.40, 0.52, 0.60, 0.90, 1.10, 1.25, 1.60, 1.95]
    words = module.words_from_tokens(tokens, times, 2.5)
    assert [w["w"] for w in words] == ["Volvíamos", "de", "fiesta", "Aly."]
    assert [w["s"] for w in words] == [0.4, 0.9, 1.1, 1.6]
    # Without durations: an estimate by the letters, never past the next word. «Aly.»
    # (3 letters) does not last until the end of the audio.
    assert [w["e"] for w in words] == [0.9, 1.1, 1.6, 1.99]
    assert all(a["s"] < b["s"] for a, b in zip(words, words[1:], strict=False))


def test_with_durations_a_word_ends_with_its_last_token():
    module = server_module()
    tokens = ["▁Aly", "▁dijo", "▁que", "▁sí"]
    times = [0.50, 9.00, 9.40, 9.70]
    durations = [0.30, 0.25, 0.20, 0.30]
    words = module.words_from_tokens(tokens, times, 12.0, durations)
    assert [w["e"] for w in words] == [0.8, 9.25, 9.6, 10.0]


def test_a_word_followed_by_a_long_pause_lasts_at_most_1_2_s():
    module = server_module()
    words = module.words_from_tokens(["▁Constantinopla", "▁vino"], [1.0, 9.0], 10.0)
    assert words[0]["e"] == pytest.approx(2.2)  # not 9.0


def test_words_saved_the_old_way_are_shortened_when_read():
    saved = [{"w": "aly", "s": 1.0, "e": 9.0}, {"w": "vino", "s": 9.0, "e": 12.0}]
    assert narration.word_end(saved[0], 9.0) == pytest.approx(1.0 + 0.09 * 3 + 0.12)
    assert narration.word_end(saved[1]) == pytest.approx(9.0 + 0.09 * 4 + 0.12)
    alignment = narration.align(saved, "Aly vino", 12.0)
    assert alignment.tokens[0].e == pytest.approx(1.39)
    assert narration.word_end({"w": "x" * 30, "s": 2.0, "e": 9.0}) == pytest.approx(3.2)


# ---------------------------------------------------------------------------
# Alignment (1.3)
# ---------------------------------------------------------------------------


def test_the_same_text_pairs_every_word():
    result = narration.align(words_for(TOLD), TOLD)
    assert result.ratio == 1.0 and result.good
    assert result.tokens[0].s == 0.5


def test_a_corrected_word_is_interpolated():
    recorded = words_for(TOLD)
    recorded[3]["w"] = "ali"  # «Aly» understood as «ali»
    result = narration.align(recorded, TOLD)
    aly = result.tokens[3]
    assert aly.word == "Aly" and not aly.matched
    assert result.tokens[2].e <= aly.s <= aly.e <= result.tokens[4].s
    assert result.ratio > 0.9


def test_a_very_different_text_goes_by_sentences_and_warns(db):
    result = narration.align(words_for("Esto es otra cosa que no tiene nada que ver"), TOLD, 30)
    assert not result.good
    subs = narration.subtitles(result, TOLD, [])
    assert len(subs) == 3  # the three sentences
    assert subs[0].start == 0 and subs[-1].end == pytest.approx(30, abs=0.01)


def test_changing_the_text_realigns_without_transcribing(db, monkeypatch):
    author = make_user("alicia")
    aly = Person.objects.create(display_name="Aly Gómez")
    anecdote = Anecdote.objects.create(
        author=author, text=TOLD, narration_key="stories/x.m4a", narration_words=words_for(TOLD)
    )
    anecdote.protagonists.set([aly])
    monkeypatch.setattr(stt, "transcribe_wav_words", lambda *a, **k: pytest.fail("no stt"))
    values = anecdotes.clean([aly.pk], TOLD.replace("gigante", "enorme"))
    anecdotes.edit(author, anecdote, **values)
    anecdote.refresh_from_db()
    assert anecdote.narration_text_hash == narration.text_hash(anecdote.text)
    assert not narration.far_from_told(anecdote)


# ---------------------------------------------------------------------------
# Subtitles and beeps (3.3, 3.4)
# ---------------------------------------------------------------------------


def test_subtitles_hide_the_protagonists_and_follow_the_words(db):
    aly = Person.objects.create(display_name="Aly Gómez")
    maria = Person.objects.create(display_name="María Ruiz")
    result = narration.align(words_for(TOLD), TOLD)
    subs = narration.subtitles(result, TOLD, [aly, maria])
    assert subs[0].text == "Volvíamos de fiesta ███, ███ y yo."
    assert all(len(s.text) <= narration.SUBTITLE_CHARS + 10 for s in subs)
    assert all(s.end - s.start >= narration.SUBTITLE_MIN_SECONDS - 1e-6 for s in subs)
    assert [s.start for s in subs] == sorted(s.start for s in subs)


def test_beeps_cover_each_name_with_a_margin(db):
    aly = Person.objects.create(display_name="Aly Gómez")
    result = narration.align(words_for(TOLD), TOLD)
    beeps = narration.beeps(result, TOLD, [aly])
    aly_token = result.tokens[3]
    assert beeps == [
        (pytest.approx(aly_token.s - 0.04), pytest.approx(aly_token.e + 0.04)),
    ]


def test_a_name_followed_by_a_long_pause_beeps_at_most_1_5_s(db):
    aly = Person.objects.create(display_name="Aly Gómez")
    recorded = [{"w": "aly", "s": 1.0, "e": 9.0}, {"w": "vino", "s": 9.0, "e": 9.4}]
    beeps = narration.beeps(narration.align(recorded, "Aly vino", 10), "Aly vino", [aly])
    assert len(beeps) == 1 and beeps[0][1] - beeps[0][0] <= narration.BEEP_MAX_SECONDS
    # A mention longer than 1.5 s keeps its beginning.
    assert narration._beep(1.0, 9.0) == (pytest.approx(0.96), pytest.approx(2.46))


def test_far_from_told_beeps_only_the_name_heard_never_the_sentence(db):
    aly = Person.objects.create(display_name="Aly Gómez")
    recorded = words_for("nada que ver con esto pero aly estaba allí")
    result = narration.align(recorded, TOLD, 30)
    assert not result.good
    beeps = narration.beeps(result, TOLD, [aly])
    heard = recorded[6]
    assert beeps == [(pytest.approx(heard["s"] - 0.04), pytest.approx(heard["e"] + 0.04))]


def test_a_corrected_name_beeps_where_it_was_heard(db):
    marivi = Person.objects.create(display_name="Mariví Sanz")
    text = "Aquel verano Mariví nos llevó al pueblo."
    recorded = words_for(text)
    recorded[2]["w"] = "maribí"  # what stt wrote
    result = narration.align(recorded, text)
    assert not result.tokens[2].matched
    beeps = narration.beeps(result, text, [marivi])
    assert beeps == [
        (pytest.approx(recorded[2]["s"] - 0.04), pytest.approx(recorded[2]["e"] + 0.04))
    ]


def test_ali_is_not_aly_and_a_name_not_heard_is_not_beeped(db, caplog):
    aly = Person.objects.create(display_name="Aly")
    recorded = words_for(TOLD)
    recorded[3]["w"] = "ali"
    result = narration.align(recorded, TOLD)
    with caplog.at_level("INFO", logger="catalog"):
        assert narration.beeps(result, TOLD, [aly], anecdote_id=7) == []
    assert "event=anecdote_beep_missed anecdote=7 term_hash=" in caplog.text
    assert "aly" not in caplog.text.lower().split("term_hash=")[1]


def test_interpolated_words_give_no_times(db):
    aly = Person.objects.create(display_name="Aly")
    text = "Volvíamos de fiesta Aly y yo"
    recorded = words_for("volvíamos de fiesta otra vez y yo")
    result = narration.align(recorded, text, 10)
    assert not result.tokens[3].matched
    assert narration.beeps(result, text, [aly]) == []


def test_a_common_word_name_only_counts_with_a_capital(db):
    rosa = Person.objects.create(display_name="Rosa")
    words = [{"w": "una", "s": 0, "e": 0.3}, {"w": "rosa", "s": 0.4, "e": 0.8}]
    assert narration.find_terms_in_words(words, {"Rosa"}) == []
    words[1]["w"] = "Rosa"
    assert narration.find_terms_in_words(words, {"Rosa"}) == [(1, 1, "Rosa")]
    assert rosa


def test_names_of_several_words_go_as_consecutive_words():
    said = "la tía Mari Carmen vino".split()
    words = [{"w": w, "s": i, "e": i + 0.5} for i, w in enumerate(said)]
    found = narration.find_terms_in_words(words, {"Mari Carmen", "Carmen"})
    assert found == [(2, 3, "Mari Carmen")]


def test_too_many_beeps_leave_a_notice():
    assert narration.beeps_notice([(0, 1)], 20) == ""
    assert "muchos nombres tapados" in narration.beeps_notice([(0, 2), (5, 6.5)], 20)


# ---------------------------------------------------------------------------
# Uploading, publishing, the worker
# ---------------------------------------------------------------------------


def tone(path, seconds=12.0):
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
            "-c:a", "pcm_s16le", str(path),
        ],
        check=True,
        capture_output=True,
    )  # fmt: skip
    return path


def upload_file(path):
    return SimpleUploadedFile("narration.wav", path.read_bytes(), content_type="audio/wav")


@pytest.fixture
def fake_stt(monkeypatch):
    calls = []

    def transcribe(path, timeout=None):
        calls.append(Path(path))
        if transcribe.error:
            raise transcribe.error
        return TOLD, words_for(TOLD)

    transcribe.error = None
    transcribe.calls = calls
    monkeypatch.setattr(stt, "available", lambda: True)
    monkeypatch.setattr(stt, "transcribe_wav_words", transcribe)
    return transcribe


@needs_ffmpeg
def test_receiving_a_recording(data_dirs, db, fake_stt, tmp_path):
    user = make_user("alicia")
    upload = narration.receive(user, upload_file(tone(tmp_path / "n.wav")))
    assert upload.text == TOLD and len(upload.words) == len(narration.tokens_of(TOLD))
    assert upload.seconds == pytest.approx(12, abs=0.3)
    assert story_storage.incoming_path(upload.incoming_name).is_file()


@needs_ffmpeg
def test_too_short_is_refused(data_dirs, db, fake_stt, tmp_path):
    from django.core.exceptions import ValidationError

    with pytest.raises(ValidationError):
        narration.receive(make_user("alicia"), upload_file(tone(tmp_path / "n.wav", 3)))
    assert not AnecdoteNarrationUpload.objects.exists()
    assert not list(Path(story_storage.incoming_path("x").parent).glob("*.wav"))


@needs_ffmpeg
def test_without_stt_the_recording_is_kept_and_the_worker_gets_the_words(
    data_dirs, db, fake_stt, tmp_path, settings
):
    settings.STT_URL = "http://stt:8000"
    fake_stt.error = stt.Unavailable("down")
    user = make_user("alicia")
    upload = narration.receive(user, upload_file(tone(tmp_path / "n.wav")))
    assert upload.words is None and upload.text == ""
    aly = Person.objects.create(display_name="Aly Gómez")
    anecdote = anecdotes.create(user, **anecdotes.clean([aly.pk], TOLD))
    narration.attach(anecdote, upload)
    assert not AnecdoteNarrationUpload.objects.exists()
    fake_stt.error = None
    assert narration.process_pending() == 1
    anecdote.refresh_from_db()
    assert anecdote.narration_status == Status.READY
    assert anecdote.narration_key and anecdote.narration_words
    assert anecdote.narration_text_hash == narration.text_hash(anecdote.text)
    assert story_storage.path(anecdote.narration_key).is_file()
    assert not anecdote.narration_incoming


@needs_ffmpeg
def test_renarrating_deletes_the_old_one_only_when_ready(data_dirs, db, fake_stt, tmp_path):
    user = make_user("alicia")
    aly = Person.objects.create(display_name="Aly Gómez")
    anecdote = anecdotes.create(user, **anecdotes.clean([aly.pk], TOLD))
    narration.attach(anecdote, narration.receive(user, upload_file(tone(tmp_path / "a.wav"))))
    narration.process_pending()
    anecdote.refresh_from_db()
    old = anecdote.narration_key
    again = narration.receive(user, upload_file(tone(tmp_path / "b.wav")))
    narration.renarrate(user, anecdote, again)
    anecdote.refresh_from_db()
    assert anecdote.narration_key == old and anecdote.narration_status == Status.PROCESSING
    assert not FileCleanup.objects.exists()
    narration.process_pending()
    anecdote.refresh_from_db()
    assert anecdote.narration_key != old
    assert FileCleanup.objects.filter(kind=FileCleanup.Kind.STORY, name=old).exists()


def test_only_the_author_or_an_administrator_renarrates(data_dirs, db):
    from django.core.exceptions import PermissionDenied

    author, other = make_user("alicia"), make_user("bruno")
    anecdote = Anecdote.objects.create(author=author, text=TOLD)
    upload = AnecdoteNarrationUpload.objects.create(user=other, incoming_name="x.wav")
    with pytest.raises(PermissionDenied):
        narration.renarrate(other, anecdote, upload)


def test_unused_uploads_go_after_24_hours(data_dirs, db):
    user = make_user("alicia")
    name = "old.wav"
    path = story_storage.incoming_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    old = AnecdoteNarrationUpload.objects.create(
        user=user, incoming_name=name, created_at=timezone.now() - datetime.timedelta(hours=25)
    )
    fresh = AnecdoteNarrationUpload.objects.create(user=user, incoming_name="new.wav")
    assert narration.purge_uploads() == 1
    assert not path.exists()
    assert not AnecdoteNarrationUpload.objects.filter(pk=old.pk).exists()
    assert AnecdoteNarrationUpload.objects.filter(pk=fresh.pk).exists()


def test_narrated_is_worth_15_once(db):
    from gamification.models import ScoreEvent

    author = make_user("alicia")
    aly = Person.objects.create(display_name="Aly Gómez")
    anecdote = anecdotes.create(author, **anecdotes.clean([aly.pk], TOLD))
    Anecdote.objects.filter(pk=anecdote.pk).update(narration_key="stories/a.m4a")
    anecdote.refresh_from_db()
    narration.award(anecdote)
    narration.award(anecdote)
    points = ScoreEvent.objects.filter(user=author).values_list("points", flat=True)
    assert sum(points) == 15


def test_the_narration_is_only_for_whoever_has_it_complete(db):
    author, other = make_user("alicia"), make_user("bruno")
    anecdote = Anecdote.objects.create(author=author, text=TOLD, narration_key="stories/a.m4a")
    assert narration.can_listen(author, anecdote)
    assert not narration.can_listen(other, anecdote)
    anecdotes.mark_seen(other, [anecdote], "quiz", solved=True)
    assert narration.can_listen(other, anecdote)
