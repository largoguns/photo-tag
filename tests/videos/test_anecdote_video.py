"""The riddle video of a narrated anecdote (docs/spec/anecdote-videos.md, 3 and 4): its
photos, nothing given away before the answer, the sound, and one video per anecdote."""

import datetime
import shutil
import subprocess

import numpy as np
import pytest
from django.db import IntegrityError
from django.utils import timezone, translation

from catalog.models import Anecdote, Face, Person
from catalog.services import narration
from tests.conftest import make_user
from tests.videos.conftest import load_synthetic, make_photo, synthetic_image
from videos.models import VideoJob
from videos.services import anecdote_jobs, anecdote_video, auto, queue, runner, storage
from videos.services.sources import anecdote as source

# The game as it was: with ANECDOTE_GAME on (story mode: test_anecdote_story_mode.py).
pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("anecdote_game")]
FFMPEG = shutil.which("ffmpeg") and shutil.which("ffprobe")
TEXT = "Aly se comió la empanada entera. Luego Aly dijo que había sido el perro del vecino."
State = Anecdote.QuestionStatus


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


def words_for(text, start=0.3, step=0.35):
    found = []
    for index, token in enumerate(narration.tokens_of(text)):
        s = start + index * step
        found.append({"w": token.word.lower(), "s": round(s, 2), "e": round(s + step * 0.8, 2)})
    return found


@pytest.fixture
def aly(db):
    return Person.objects.create(display_name="Aly Gómez")


def narrated(author, protagonists, photo=None, seconds=6.0, key="stories/voice.m4a", **extra):
    anecdote = Anecdote.objects.create(
        author=author,
        text=TEXT,
        photo=photo,
        narration_key=key,
        narration_seconds=seconds,
        narration_status=Anecdote.NarrationStatus.READY,
        narration_words=words_for(TEXT),
        question="¿Quién se comió la empanada entera?",
        question_status=State.READY,
        **extra,
    )
    anecdote.protagonists.set(protagonists)
    return anecdote


# ---------------------------------------------------------------------------
# Photos (3.1)
# ---------------------------------------------------------------------------


def test_the_photos_order(aly):
    other = Person.objects.create(display_name="Luis")
    related = make_photo(year=1990, faces=[(10, 10, 50, 50, other)])
    one = make_photo(year=1991, faces=[(10, 10, 50, 50, aly)], sharpness=50)
    both = make_photo(year=1990, faces=[(10, 10, 50, 50, aly), (100, 10, 50, 50, other)])
    make_photo(year=1970, faces=[(10, 10, 50, 50, aly)])  # out of the era
    make_photo(year=1990)  # no protagonist
    anecdote = narrated(make_user("a"), [aly, other], photo=related, era_year=1990)
    assert [p.pk for p in source.candidate_photos(anecdote)] == [related.pk, both.pk, one.pk]


def test_duplicates_out_and_without_era_any_year(aly):
    first = make_photo(year=1970, phash="f" * 16, faces=[(10, 10, 50, 50, aly)], sharpness=90)
    make_photo(year=1971, phash="f" * 16, faces=[(10, 10, 50, 50, aly)], sharpness=10)
    anecdote = narrated(make_user("a"), [aly])
    assert [p.pk for p in source.candidate_photos(anecdote)] == [first.pk]


def test_at_least_one_photo_with_its_reason(aly):
    anecdote = narrated(make_user("a"), [aly])
    assert source.missing(anecdote) == source.NO_PHOTO
    assert "al menos una foto" in source.missing_message(source.NO_PHOTO)
    with pytest.raises(queue.VideoQueueError):
        anecdote_jobs.create(anecdote.author, anecdote)


def test_how_many_photos_and_how_long_each():
    assert source.needed_photos(30) == 5 and source.needed_photos(500) == 24
    assert source.needed_photos(2) == 1
    # Few photos: up to 12 s each, then they repeat (with another framing).
    plan = anecdote_video.photo_plan(2, 40)
    assert len(plan) == 4 and [p[0] for p in plan] == [0, 1, 0, 1]
    assert all(duration == pytest.approx(10) for _i, _s, duration in plan)
    plan = anecdote_video.photo_plan(5, 30)
    assert len(plan) == 5 and plan[0][2] == pytest.approx(6)


def test_no_video_without_a_question_yet(aly):
    make_photo(year=1990, faces=[(10, 10, 50, 50, aly)])
    anecdote = narrated(make_user("a"), [aly])
    Anecdote.objects.filter(pk=anecdote.pk).update(question_status=State.PENDING)
    anecdote.refresh_from_db()
    assert source.missing(anecdote) == source.NO_QUESTION
    Anecdote.objects.filter(pk=anecdote.pk).update(question_status=State.FAILED, question="")
    anecdote.refresh_from_db()
    assert source.question_for(anecdote) == "¿De quién es esta anécdota?"


# ---------------------------------------------------------------------------
# Nothing given away (3.3)
# ---------------------------------------------------------------------------


def test_only_the_protagonists_faces_are_blurred():
    image = synthetic_image(7, size=(600, 800))
    rng = np.random.default_rng(1)
    image[100:220, 100:220] = rng.integers(0, 255, (120, 120, 3), dtype=np.uint8)
    image[100:220, 500:620] = rng.integers(0, 255, (120, 120, 3), dtype=np.uint8)
    out = anecdote_video.blur_faces(image, [(100, 100, 120, 120)], 800)
    hidden, shown = out[110:210, 110:210], out[110:210, 510:610]
    assert hidden.std() < image[110:210, 110:210].std() / 3
    assert np.array_equal(shown, image[110:210, 510:610])


def test_subtitles_hide_and_beeps_cover_the_names(aly):
    alignment = narration.align(words_for(TEXT), TEXT)
    subs = narration.subtitles(alignment, TEXT, [aly])
    assert all("Aly" not in s.text for s in subs) and "███" in subs[0].text
    assert len(narration.beeps(alignment, TEXT, [aly])) == 2


def _tone(path, seconds, frequency=440):
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y", "-f", "lavfi",
            "-i", f"sine=frequency={frequency}:duration={seconds}",
            "-af", "volume=0.3", "-c:a", "aac", str(path),
        ],
        check=True,
        capture_output=True,
    )  # fmt: skip
    return path


def band_db(samples, frequency, rate=48000):
    spectrum = np.abs(np.fft.rfft(samples * np.hanning(len(samples))))
    freqs = np.fft.rfftfreq(len(samples), 1 / rate)
    near = (freqs > frequency - 15) & (freqs < frequency + 15)
    return 20 * np.log10(spectrum[near].max() + 1e-9)


def rms_db(samples):
    return 20 * np.log10(np.sqrt(np.mean(np.square(samples))) + 1e-12)


def test_the_name_tone_is_a_soft_fifth_without_880():
    rate = anecdote_video.SAMPLE_RATE
    tone = anecdote_video.name_tone(rate)  # one second
    assert rms_db(tone) == pytest.approx(-30, abs=1)
    assert band_db(tone, 520) > band_db(tone, 880) + 30
    assert band_db(tone, 780) > band_db(tone, 880) + 30


def test_the_voice_is_silenced_under_a_name_with_or_without_the_tone():
    rate = anecdote_video.SAMPLE_RATE
    voice = 0.1 * np.ones(3 * rate, np.float32)
    toned = anecdote_video.voice_track(voice, [(1.0, 2.0)], 0.0, 3.0, cover="tone")
    muted = anecdote_video.voice_track(voice, [(1.0, 2.0)], 0.0, 3.0, cover="mute")
    middle = slice(int(1.2 * rate), int(1.8 * rate))
    assert np.abs(muted[middle]).max() == 0
    assert rms_db(toned[middle]) == pytest.approx(-30, abs=1)
    assert muted[int(0.5 * rate)] == pytest.approx(0.1)


def test_the_music_goes_down_14_db_in_the_voice_zones_with_its_ramps():
    rate = anecdote_video.SAMPLE_RATE
    # Words at 10–12 s and 12.5–14 s (joined: closer than 0.8 s); the zone is 9.8–14.4 s.
    gain = anecdote_video.music_envelope([(10.0, 12.0), (12.5, 14.0)], 20.0, 0.0)

    def db(t):
        return 20 * np.log10(gain[int(t * rate)])

    assert db(5) == pytest.approx(0) and db(18) == pytest.approx(0)
    assert db(12.2) == pytest.approx(-14, abs=0.1)  # the gap between words stays down
    assert db(9.8 + 0.15) == pytest.approx(-7, abs=0.2)  # halfway down (0.3 s)
    assert db(14.4 + 0.3) == pytest.approx(-7, abs=0.2)  # halfway up (0.6 s)
    assert db(14.4 + 0.6) == pytest.approx(0, abs=0.01)


def test_a_synthetic_mix_keeps_the_music_audible_under_the_voice():
    rate = anecdote_video.SAMPLE_RATE
    rng = np.random.default_rng(3)
    white = rng.standard_normal(25 * rate)
    pink = np.fft.irfft(np.fft.rfft(white) / np.sqrt(np.arange(1, len(white) // 2 + 2)))
    music = (pink * 10 ** (anecdote_video.MUSIC_RMS_DBFS / 20) / pink.std()).astype(np.float32)
    voice = np.zeros(25 * rate, np.float32)
    voice[10 * rate : 20 * rate] = (
        0.1 * np.sqrt(2) * np.sin(2 * np.pi * 220 * np.arange(10 * rate) / rate)
    )  # −20 dBFS
    spans = anecdote_video.detected_voice(voice)
    assert spans[0][0] == pytest.approx(10, abs=0.05)
    assert spans[-1][1] == pytest.approx(20, abs=0.05)
    ducked = music * anecdote_video.music_envelope(spans, 25.0, 0.0)[: len(music)]
    quiet, loud = rms_db(ducked[12 * rate : 18 * rate]), rms_db(ducked[2 * rate : 8 * rate])
    assert 12 <= loud - quiet <= 16
    assert quiet > -40


def test_too_many_names_covered_reach_the_job_notice(ready, monkeypatch, tmp_path):
    job = anecdote_jobs.create(ready.author, ready)
    marks = anecdote_video.Marks(4.0, 15.0, 20.0, 30.0, notice="Hay muchos nombres tapados.")
    monkeypatch.setattr(runner, "_music", lambda *a: runner.Music(notice="Sin música."))
    monkeypatch.setattr(anecdote_video, "render", lambda *a, **k: (None, None, marks))
    _video, _thumbnail, song = runner.render(job, tmp_path)
    assert song.notice == "Sin música. Hay muchos nombres tapados."


def test_the_ticks_are_at_minus_24_dbfs():
    ticks = anecdote_video.tick_track(0.0, 3, 3.0)
    assert 20 * np.log10(np.abs(ticks).max()) == pytest.approx(-24, abs=0.1)


@pytest.mark.video
@pytest.mark.skipif(not FFMPEG, reason="ffmpeg not installed")
def test_a_real_riddle_video(aly, data_dirs, videos_dir, tmp_path, settings):
    from catalog.services import story_storage

    settings.ANECDOTE_VIDEO_PAUSE_SECONDS = 3
    photo = make_photo(year=1990, size=(640, 480), faces=[(200, 120, 120, 120, aly)])
    anecdote = narrated(make_user("a"), [aly], photo=photo, seconds=8.0)
    voice = story_storage.path(anecdote.narration_key)
    voice.parent.mkdir(parents=True, exist_ok=True)
    _tone(voice, 8.0)
    credits = {"title": "T", "artist": "A", "license": ""}
    song = runner.Music(path=_tone(tmp_path / "song.m4a", 60, 300), credits=credits)
    job = anecdote_jobs.create(anecdote.author, anecdote, {"format": "landscape", "pause": 3})
    job.refresh_from_db()
    video, thumbnail, marks = anecdote_video.render(job, tmp_path, load_synthetic, song=song)
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(video)],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    total = anecdote_video.total_seconds(8.0, 1, 3)
    assert float(probe.stdout) == pytest.approx(total, abs=0.2)
    assert thumbnail.is_file()
    audio = anecdote_video.decode(video)
    rate = anecdote_video.SAMPLE_RATE

    def window(start, end):
        return audio[int(start * rate) : int(end * rate)]

    # The first «Aly» is covered by the soft tone; elsewhere in the narration, the voice.
    alignment = narration.align(words_for(TEXT), TEXT, 8.0)
    first = alignment.tokens[0]
    beep = window(marks.voice_start + first.s, marks.voice_start + first.e)
    assert band_db(beep, 520) > band_db(beep, 440)
    voice_part = window(marks.voice_start + 2.0, marks.voice_start + 2.6)
    assert band_db(voice_part, 440) > band_db(voice_part, 520)
    # The music goes down about 14 dB under the voice, and is still heard.
    during = window(marks.voice_start + 3.0, marks.voice_start + 5.0)
    pause = window(marks.pause_start + 0.5, marks.pause_start + 2.5)
    assert 12 <= band_db(pause, 300) - band_db(during, 300) <= 16
    assert marks.reveal_at > marks.pause_start


# ---------------------------------------------------------------------------
# One video per anecdote (4)
# ---------------------------------------------------------------------------


@pytest.fixture
def ready(aly):
    make_photo(year=1990, faces=[(10, 10, 50, 50, aly)])
    return narrated(make_user("autora"), [aly])


def test_the_unique_index_keeps_a_second_job_out(ready):
    anecdote_jobs.create(ready.author, ready)
    with pytest.raises(queue.VideoQueueError):
        anecdote_jobs.create(ready.author, ready)
    with pytest.raises(IntegrityError):
        VideoJob.objects.create(source_type="anecdote", style="anecdote", anecdote=ready, title="x")


def finish(job, key="videos/a.mp4"):
    VideoJob.objects.filter(pk=job.pk).update(
        status=VideoJob.Status.DONE, video_key=key, thumbnail_key=key + ".jpg", video_size=10
    )
    job.refresh_from_db()
    auto.after_done(job)


def test_replacing_needs_confirmation_and_keeps_the_old_until_done(ready):
    first = anecdote_jobs.create(ready.author, ready)
    finish(first)
    ready.refresh_from_db()
    assert ready.video_id == first.pk
    with pytest.raises(anecdote_jobs.AlreadyHasVideo):
        anecdote_jobs.create(ready.author, ready)
    second = anecdote_jobs.create(ready.author, ready, replace=True)
    ready.refresh_from_db()
    assert ready.video_id == first.pk  # still the old one
    # A failed new one leaves the old one.
    VideoJob.objects.filter(pk=second.pk).update(status=VideoJob.Status.FAILED)
    ready.refresh_from_db()
    assert ready.video_id == first.pk
    third = anecdote_jobs.create(ready.author, ready, replace=True)
    finish(third, "videos/b.mp4")
    ready.refresh_from_db()
    assert ready.video_id == third.pk
    assert not VideoJob.objects.filter(pk=first.pk).exists()


def test_outdated_is_said_and_nothing_is_remade(ready):
    finish(anecdote_jobs.create(ready.author, ready))
    ready.refresh_from_db()
    assert not anecdote_jobs.outdated(ready)
    Anecdote.objects.filter(pk=ready.pk).update(question="¿Quién se comió la tarta?")
    ready.refresh_from_db()
    assert anecdote_jobs.outdated(ready)
    assert anecdote_jobs.queue_next(timezone.now() - datetime.timedelta(hours=1)) is None


def test_the_night_takes_only_anecdotes_without_a_video(ready, settings, aly):
    settings.VIDEO_ANECDOTE_AUTO_PER_NIGHT = 1
    night = timezone.now() - datetime.timedelta(hours=1)
    job = anecdote_jobs.queue_next(night)
    assert job is not None and job.origin == VideoJob.Origin.AUTO and job.anecdote_id == ready.pk
    second = narrated(make_user("otra"), [aly])
    finish(job)
    assert anecdote_jobs.queue_next(night) is None  # tonight's maximum
    settings.VIDEO_ANECDOTE_AUTO_PER_NIGHT = 3
    job = anecdote_jobs.queue_next(night)
    assert job.anecdote_id == second.pk


def test_anecdote_videos_are_never_cleaned_for_space(ready, videos_dir, settings):
    job = anecdote_jobs.create(None, ready, origin=VideoJob.Origin.AUTO)
    finish(job)
    VideoJob.objects.filter(pk=job.pk).update(video_size=10**9)
    settings.VIDEO_AUTO_MAX_BYTES = 10
    assert auto.make_room(5)
    assert VideoJob.objects.filter(pk=job.pk).exists()
    assert storage.used_bytes(source_type="anecdote") == 10**9


def test_the_face_box_of_another_person_is_kept(aly):
    other = Person.objects.create(display_name="Luis")
    photo = make_photo(year=1990, faces=[(10, 10, 50, 50, aly), (200, 10, 50, 50, other)])
    boxes = anecdote_video._boxes([photo.pk], [aly.pk])
    assert {box[4] for box in boxes[photo.pk]} == {aly.pk, other.pk}
    assert Face.objects.filter(photo=photo).count() == 2
