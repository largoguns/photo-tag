"""The story-style anecdote video (docs/spec/anecdote-videos.md, 3; anecdotes.md story mode):
cover with the title, the narration with nothing hidden, the protagonists at the end and
the credits; and `anecdote_videos_restyle` for the riddle videos already made."""

import shutil
import subprocess

import numpy as np
import pytest
from django.core.management import call_command
from django.utils import translation

from catalog.models import Anecdote, Person
from catalog.services import anecdote_title, narration
from tests.conftest import make_user
from tests.videos.conftest import load_synthetic, make_photo, synthetic_image
from tests.videos.test_anecdote_video import TEXT, _tone, band_db, narrated, words_for
from videos.models import VideoJob
from videos.services import anecdote_jobs, anecdote_video, engine, runner
from videos.services.sources import anecdote as source

pytestmark = pytest.mark.django_db
FFMPEG = shutil.which("ffmpeg") and shutil.which("ffprobe")


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture
def aly(db):
    return Person.objects.create(display_name="Aly Gómez")


@pytest.fixture
def ready(aly):
    make_photo(year=1990, faces=[(10, 10, 50, 50, aly)])
    anecdote = narrated(make_user("autora"), [aly])
    Anecdote.objects.filter(pk=anecdote.pk).update(
        title="La empanada fugitiva", title_status=Anecdote.QuestionStatus.READY
    )
    anecdote.refresh_from_db()
    return anecdote


def test_the_style_is_story_without_the_game(ready, settings):
    job = anecdote_jobs.create(ready.author, ready, {"format": "landscape", "pause": 5})
    assert job.options["style"] == "story" and "pause" not in job.options
    assert job.title == "La empanada fugitiva"
    settings.ANECDOTE_GAME = True
    assert anecdote_jobs.clean_options({})["style"] == "riddle"


def test_the_structure_has_no_pause_nor_solution(ready):
    job = anecdote_jobs.create(ready.author, ready)
    plan = anecdote_video.make_plan(job)
    assert plan.story and plan.pause == 0 and plan.beeps == []
    marks = anecdote_video.marks_for(plan)
    assert marks.reveal_at == 0  # no «visto al llegar a la solución»
    expected = (
        anecdote_video.COVER_SECONDS
        + anecdote_video.FADE
        + plan.seconds
        + anecdote_video.NARRATION_TAIL
        + anecdote_video.ENDING_SECONDS
        + anecdote_video.CREDITS_SECONDS
        - 3 * anecdote_video.FADE
    )
    total = anecdote_video.total_seconds(plan.seconds, 1, 0, "story")
    assert total == pytest.approx(expected)
    assert total < anecdote_video.total_seconds(plan.seconds, 1, 5, "riddle")


def test_the_subtitles_keep_the_names(ready, aly):
    job = anecdote_jobs.create(ready.author, ready)
    plan = anecdote_video.make_plan(job)
    joined = " ".join(s.text for s in plan.subtitles)
    assert "Aly" in joined and "███" not in joined
    riddle = narration.subtitles(narration.align(words_for(TEXT), TEXT), TEXT, [aly])
    assert "███" in riddle[0].text


def test_the_cover_has_the_title_era_and_teller(ready, monkeypatch):
    job = anecdote_jobs.create(ready.author, ready)
    plan = anecdote_video.make_plan(job)
    seen = []
    real = anecdote_video.text.render

    def spy(lines, *args, **kwargs):
        seen.extend(line.text for line in lines)
        return real(lines, *args, **kwargs)

    monkeypatch.setattr(anecdote_video.text, "render", spy)
    ctx = engine.RenderContext(canvas=anecdote_video.canvases.Canvas(640, 360), options={})
    ctx.load_image = load_synthetic
    photos = anecdote_video._Photos(plan.items, ctx, [aly.pk for aly in plan.protagonists], False)
    anecdote_video.cover_clip(plan, photos, ctx)
    assert seen[0] == "La empanada fugitiva"
    assert any(line.startswith("Contada por ") for line in seen)


def test_the_faces_are_not_blurred(ready):
    job = anecdote_jobs.create(ready.author, ready)
    plan = anecdote_video.make_plan(job)
    ctx = engine.RenderContext(canvas=anecdote_video.canvases.Canvas(640, 360), options={})
    ctx.load_image = load_synthetic
    ids = [p.pk for p in plan.protagonists]
    story = anecdote_video._Photos(plan.items, ctx, ids, blur=False)
    riddle = anecdote_video._Photos(plan.items, ctx, ids, blur=True)
    original = synthetic_image(plan.items[0].pk)
    assert np.array_equal(story.image(0), original)
    assert not np.array_equal(riddle.image(0), original)


def test_the_style_enters_the_fingerprint(ready, settings):
    riddle = source.fingerprint(ready)
    story = source.fingerprint(ready, style="story")
    assert riddle != story
    # The title changes a story's; the question (unused) does not.
    Anecdote.objects.filter(pk=ready.pk).update(question="¿Otra?")
    ready.refresh_from_db()
    assert source.fingerprint(ready, style="story") == story
    Anecdote.objects.filter(pk=ready.pk).update(title="Otro título")
    ready.refresh_from_db()
    assert source.fingerprint(ready, style="story") != story


def test_a_riddle_video_is_outdated_in_story_mode(ready, settings):
    settings.ANECDOTE_GAME = True
    job = anecdote_jobs.create(ready.author, ready)
    _finish(job)
    ready.refresh_from_db()
    assert not anecdote_jobs.outdated(ready)
    settings.ANECDOTE_GAME = False
    assert anecdote_jobs.outdated(ready)


def test_a_story_never_waits_for_its_title(aly):
    make_photo(year=1990, faces=[(10, 10, 50, 50, aly)])
    anecdote = narrated(make_user("a"), [aly])
    Anecdote.objects.filter(pk=anecdote.pk).update(
        question_status=Anecdote.QuestionStatus.PENDING,
        title_status=Anecdote.QuestionStatus.PENDING,
    )
    anecdote.refresh_from_db()
    assert source.missing(anecdote) == ""
    assert source.question_for(anecdote) == anecdote_title.fallback(TEXT)
    assert anecdote in anecdote_jobs.waiting()


@pytest.mark.video
@pytest.mark.skipif(not FFMPEG, reason="ffmpeg not installed")
def test_a_real_story_video(aly, data_dirs, videos_dir, tmp_path):
    from catalog.services import story_storage

    photo = make_photo(year=1990, size=(640, 480), faces=[(200, 120, 120, 120, aly)])
    anecdote = narrated(make_user("a"), [aly], photo=photo, seconds=8.0)
    voice = story_storage.path(anecdote.narration_key)
    voice.parent.mkdir(parents=True, exist_ok=True)
    _tone(voice, 8.0)
    credits = {"title": "T", "artist": "A", "license": ""}
    song = runner.Music(path=_tone(tmp_path / "song.m4a", 60, 300), credits=credits)
    job = anecdote_jobs.create(anecdote.author, anecdote, {"format": "landscape"})
    job.refresh_from_db()
    video, thumbnail, marks = anecdote_video.render(job, tmp_path, load_synthetic, song=song)
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(video)],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    total = anecdote_video.total_seconds(8.0, 1, 0, "story")
    assert float(probe.stdout) == pytest.approx(total, abs=0.2)
    assert thumbnail.is_file() and marks.reveal_at == 0
    audio = anecdote_video.decode(video)
    rate = anecdote_video.SAMPLE_RATE
    # The first «Aly» sounds as it was told: the voice (440 Hz), no tone (520/780 Hz).
    first = narration.align(words_for(TEXT), TEXT, 8.0).tokens[0]
    name = audio[
        int((marks.voice_start + first.s) * rate) : int((marks.voice_start + first.e) * rate)
    ]
    assert band_db(name, 440) > band_db(name, 520) + 6
    assert band_db(name, 440) > band_db(name, 780) + 6


# ---------------------------------------------------------------------------
# anecdote_videos_restyle
# ---------------------------------------------------------------------------


def _finish(job, key="videos/a.mp4", music=None):
    from videos.services import auto

    VideoJob.objects.filter(pk=job.pk).update(
        status=VideoJob.Status.DONE,
        video_key=key,
        thumbnail_key=key + ".jpg",
        video_size=10,
        music=music,
    )
    job.refresh_from_db()
    auto.after_done(job)
    return job


@pytest.fixture
def riddle_video(ready, settings):
    settings.ANECDOTE_GAME = True
    job = anecdote_jobs.create(ready.author, ready, {"format": "vertical", "music": "auto"})
    _finish(job, music={"id": "song-7", "title": "T"})
    settings.ANECDOTE_GAME = False
    ready.refresh_from_db()
    return job


def test_restyle_dry_run_changes_nothing(riddle_video, ready, capsys):
    call_command("anecdote_videos_restyle", "--dry-run")
    assert "riddle → story" in capsys.readouterr().out
    assert VideoJob.objects.count() == 1


def test_restyle_asks_before(riddle_video, ready, monkeypatch, capsys):
    asked = []
    monkeypatch.setattr("builtins.input", lambda text: asked.append(text) or "n")
    call_command("anecdote_videos_restyle")
    assert "Se rehará el vídeo de 1 anécdotas" in asked[0]
    assert VideoJob.objects.count() == 1


def test_restyle_queues_only_the_other_style_keeping_format_and_song(riddle_video, ready, aly):
    other = narrated(make_user("b"), [aly])
    story_job = anecdote_jobs.create(other.author, other)
    _finish(story_job, key="videos/b.mp4")
    call_command("anecdote_videos_restyle", "--yes")
    new = VideoJob.objects.filter(anecdote=ready).exclude(pk=riddle_video.pk).get()
    assert new.origin == VideoJob.Origin.AUTO
    assert new.options["style"] == "story"
    assert new.options["format"] == "vertical" and new.options["music"] == "song-7"
    assert VideoJob.objects.filter(anecdote=other).count() == 1  # already a story
    # The old one stays until the new one is done.
    ready.refresh_from_db()
    assert ready.video_id == riddle_video.pk
    _finish(new, key="videos/c.mp4")
    ready.refresh_from_db()
    assert ready.video_id == new.pk
    assert not VideoJob.objects.filter(pk=riddle_video.pk).exists()


def test_restyled_videos_survive_the_day_clean_up(riddle_video, ready, settings):
    """The night's tick cancels waiting automatic jobs outside its hours; not these."""
    from videos.services import auto

    settings.VIDEO_AUTO_ENABLED = False  # as outside the night window
    job = anecdote_jobs.restyle(ready)
    night = VideoJob.objects.create(
        source_type=VideoJob.SourceType.EVENT_TYPE,
        style="ken_burns",
        title="noche",
        origin=VideoJob.Origin.AUTO,
    )
    auto.tick()
    job.refresh_from_db()
    night.refresh_from_db()
    assert job.status == VideoJob.Status.QUEUED and job.options["restyle"] is True
    assert night.status == VideoJob.Status.CANCELLED
