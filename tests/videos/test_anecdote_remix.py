"""Remixing the audio of existing anecdote videos (docs/spec/anecdote-videos.md, 4):
`anecdote_video_remix` with --dry-run, its confirmation and a real MP4 whose image is kept."""

import shutil
import subprocess

import pytest
from django.core.management import CommandError, call_command
from django.utils import translation

from catalog.models import Anecdote, FileCleanup
from tests.conftest import make_user
from tests.videos.conftest import load_synthetic, make_photo
from tests.videos.test_anecdote_video import _tone, band_db, narrated
from videos.models import VideoJob
from videos.services import anecdote_jobs, anecdote_remix, anecdote_video, music, runner, storage

pytestmark = pytest.mark.django_db
FFMPEG = shutil.which("ffmpeg") and shutil.which("ffprobe")


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture
def aly(db):
    from catalog.models import Person

    return Person.objects.create(display_name="Aly Gómez")


def with_video(anecdote, key="videos/a.mp4"):
    job = VideoJob.objects.create(
        source_type=VideoJob.SourceType.ANECDOTE,
        style=VideoJob.Style.ANECDOTE,
        anecdote=anecdote,
        title="t",
        status=VideoJob.Status.DONE,
        video_key=key,
        thumbnail_key="videos/a.jpg",
        options={"reveal_at": 20.0, "pause": 3},
    )
    Anecdote.objects.filter(pk=anecdote.pk).update(video=job)
    anecdote.refresh_from_db()
    return job


def test_the_old_beeps_last_until_the_next_word_and_the_new_ones_do_not(aly):
    anecdote = narrated(make_user("a"), [aly])
    words = anecdote.narration_words
    words[0]["e"] = words[1]["s"] = 4.0  # «Aly» followed by a long pause
    Anecdote.objects.filter(pk=anecdote.pk).update(narration_words=words)
    anecdote.refresh_from_db()
    with_video(anecdote)
    row = anecdote_remix.describe(anecdote)
    assert row.before > 3.5 and row.after < 1.5


def test_dry_run_changes_nothing(aly, capsys):
    anecdote = narrated(make_user("a"), [aly])
    job = with_video(anecdote)
    call_command("anecdote_video_remix", "--dry-run")
    output = capsys.readouterr().out
    assert f"anecdote {anecdote.pk} · job {job.pk} · beeps" in output
    job.refresh_from_db()
    assert job.video_key == "videos/a.mp4" and not FileCleanup.objects.exists()


def test_without_yes_it_asks_and_no_means_nothing(aly, monkeypatch, capsys):
    anecdote = narrated(make_user("a"), [aly])
    with_video(anecdote)
    asked = []
    monkeypatch.setattr("builtins.input", lambda prompt: asked.append(prompt) or "n")
    monkeypatch.setattr(anecdote_remix, "remix", lambda *a: pytest.fail("not without a yes"))
    call_command("anecdote_video_remix")
    assert asked == ["Se sustituirá el audio de 1 vídeos. ¿Seguir? [s/N] "]
    assert "Nothing changed." in capsys.readouterr().out


def test_no_video_to_remix_says_so(aly):
    narrated(make_user("a"), [aly])
    with pytest.raises(CommandError):
        call_command("anecdote_video_remix", "--dry-run")


def test_without_navidrome_the_video_is_left_as_it_is(aly, monkeypatch, tmp_path):
    anecdote = narrated(make_user("a"), [aly])
    with_video(anecdote)
    monkeypatch.setattr(music, "library", lambda *a, **k: music.Library(available=False))
    with pytest.raises(anecdote_remix.NavidromeDown):
        anecdote_remix.remix(anecdote, tmp_path)


def video_md5(path):
    result = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v", "-c", "copy", "-f", "md5", "-"],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return result.stdout.strip()


def frames(path):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-count_packets", "-select_streams", "v:0",
         "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return int(result.stdout.strip())


@pytest.mark.video
@pytest.mark.skipif(not FFMPEG, reason="ffmpeg not installed")
def test_a_real_video_keeps_its_image_with_the_new_audio(
    aly, data_dirs, videos_dir, tmp_path, settings, monkeypatch
):
    from catalog.services import story_storage

    settings.ANECDOTE_VIDEO_PAUSE_SECONDS = 3
    photo = make_photo(year=1990, size=(640, 480), faces=[(200, 120, 120, 120, aly)])
    anecdote = narrated(make_user("a"), [aly], photo=photo, seconds=8.0)
    voice = story_storage.path(anecdote.narration_key)
    voice.parent.mkdir(parents=True, exist_ok=True)
    _tone(voice, 8.0)
    job = anecdote_jobs.create(anecdote.author, anecdote, {"format": "landscape", "pause": 3})
    job.refresh_from_db()
    rendered = tmp_path / "render"
    rendered.mkdir()
    video, _thumbnail, marks = anecdote_video.render(job, rendered, load_synthetic)
    assert anecdote_video.marks_for(anecdote_video.make_plan(job)) == marks
    old_key = "videos/old.mp4"
    storage.store(video, old_key)
    VideoJob.objects.filter(pk=job.pk).update(status=VideoJob.Status.DONE, video_key=old_key)
    Anecdote.objects.filter(pk=anecdote.pk).update(video=job)
    anecdote.refresh_from_db()

    credits = {"title": "T", "artist": "A", "license": ""}
    song = _tone(tmp_path / "song.m4a", 60, 300)
    monkeypatch.setattr(music, "library", lambda *a, **k: music.Library(available=True))
    monkeypatch.setattr(
        runner, "_music", lambda *a: runner.Music(path=song, credits=credits, song_id="s1")
    )
    work = tmp_path / "remix"
    work.mkdir()
    job = anecdote_remix.remix(anecdote, work)
    assert job.video_key != old_key and job.music == {**credits, "id": "s1"}
    new, old = storage.path(job.video_key), storage.path(old_key)
    assert video_md5(new) == video_md5(old) and frames(new) == frames(old)
    assert FileCleanup.objects.filter(name=old_key).exists()
    assert old.is_file()  # removed later, by the cleanup
    audio = anecdote_video.decode(new)
    rate = anecdote_video.SAMPLE_RATE
    pause = audio[int((marks.pause_start + 0.5) * rate) : int((marks.pause_start + 2.5) * rate)]
    assert band_db(pause, 300) > band_db(pause, 440) + 10  # the song is there now
