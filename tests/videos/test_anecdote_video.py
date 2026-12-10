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

pytestmark = pytest.mark.django_db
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

    # The first «Aly» is a beep at 880 Hz; elsewhere in the narration, the voice (440 Hz).
    alignment = narration.align(words_for(TEXT), TEXT, 8.0)
    first = alignment.tokens[0]
    beep = window(marks.voice_start + first.s, marks.voice_start + first.e)
    assert band_db(beep, 880) > band_db(beep, 440)
    voice_part = window(marks.voice_start + 2.0, marks.voice_start + 2.6)
    assert band_db(voice_part, 440) > band_db(voice_part, 880)
    # The music ducks under the voice: at least 12 dB lower than in the pause.
    during = window(marks.voice_start + 3.0, marks.voice_start + 5.0)
    pause = window(marks.pause_start + 0.5, marks.pause_start + 2.5)
    assert band_db(pause, 300) - band_db(during, 300) >= 12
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
