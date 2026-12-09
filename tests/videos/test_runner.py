"""Full video jobs with synthetic items, encoded with the real ffmpeg (Docker test image)."""

import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from tests.videos.conftest import load_synthetic, make_job
from videos.models import VideoJob
from videos.services import encoder, queue, runner, storage

pytestmark = [
    pytest.mark.video,
    pytest.mark.django_db,
    pytest.mark.skipif(
        not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg not installed"
    ),
]

Status = VideoJob.Status

# Cover 2 s + 3 items of 2 s + credits 3 s, minus four 0.8 s crossfades.
EXPECTED_SECONDS = 2.0 + 3 * 2.0 + 3.0 - 4 * 0.8


@pytest.fixture(autouse=True)
def isolated_tmp(monkeypatch, tmp_path):
    """Temporary folders of the job go to a known place, to check they are removed."""
    workdirs = tmp_path / "work"
    workdirs.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(workdirs))
    return workdirs


def _streams(path, kind):
    return [s for s in encoder.probe(path)["streams"] if s["codec_type"] == kind]


def test_job_produces_a_valid_mp4_and_thumbnail(alice, synthetic_style, videos_dir, isolated_tmp):
    job = make_job(alice, options={"format": "square"})
    assert queue.claim_next() == job
    runner.run(job, load_image=load_synthetic)

    assert job.status == Status.DONE, job.error
    assert job.progress == 100
    path = storage.path(job.video_key)
    video = _streams(path, "video")[0]
    assert video["codec_name"] == "h264"
    assert video["pix_fmt"] == "yuv420p"
    assert (video["width"], video["height"]) == (1080, 1080)
    assert video["r_frame_rate"] == "30/1"
    assert not _streams(path, "audio")
    assert job.duration_seconds == pytest.approx(EXPECTED_SECONDS, abs=0.1)
    assert job.video_size == path.stat().st_size
    assert storage.exists(job.thumbnail_key)
    assert not any(isolated_tmp.iterdir())  # temporary folder removed


def test_landscape_job_with_music(alice, synthetic_style, videos_dir, monkeypatch, tmp_path):
    song = tmp_path / "song.wav"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=20", str(song)],
        check=True,
    )
    monkeypatch.setattr(
        runner,
        "_music",
        lambda job, workdir, style, selection: runner.Music(
            path=song, credits={"title": "La", "artist": "Seno"}, song_id="s1"
        ),
    )
    job = make_job(alice, options={"format": "landscape"})
    queue.claim_next()
    runner.run(job, load_image=load_synthetic)

    assert job.status == Status.DONE, job.error
    path = storage.path(job.video_key)
    video = _streams(path, "video")[0]
    assert (video["width"], video["height"]) == (1920, 1080)
    audio = _streams(path, "audio")
    assert audio and audio[0]["codec_name"] == "aac"
    # The 20 s song is cut to the length of the video.
    assert job.duration_seconds == pytest.approx(EXPECTED_SECONDS, abs=0.15)


def test_cancelled_while_running_leaves_no_files(
    alice, synthetic_style, videos_dir, monkeypatch, isolated_tmp
):
    job = make_job(alice)
    queue.claim_next()
    original_check = runner._Watch.check

    def cancel_midway(watch, index=None):
        if index == 60:
            queue.cancel(job, alice)
        return original_check(watch, index)

    monkeypatch.setattr(runner._Watch, "check", cancel_midway)
    runner.run(job, load_image=load_synthetic)

    assert job.status == Status.CANCELLED
    assert not job.video_key
    assert not Path(videos_dir).exists() or not any(Path(videos_dir).rglob("*.*"))
    assert not any(isolated_tmp.iterdir())


def test_timeout_fails_the_job(alice, synthetic_style, videos_dir, settings, isolated_tmp):
    settings.VIDEO_JOB_TIMEOUT_SECONDS = -1
    job = make_job(alice)
    queue.claim_next()
    runner.run(job, load_image=load_synthetic)
    assert job.status == Status.FAILED
    assert "tiempo máximo" in job.error
    assert not any(isolated_tmp.iterdir())


def test_unknown_style_or_missing_images_fail_cleanly(alice, videos_dir, isolated_tmp):
    job = make_job(alice, style="nope")
    queue.claim_next()
    runner.run(job)
    assert job.status == Status.FAILED and job.error
    assert not any(isolated_tmp.iterdir())


def test_run_next_runs_one_job(alice, bob, synthetic_style, videos_dir, monkeypatch):
    monkeypatch.setattr(runner.engine, "load_item_image", load_synthetic)
    first, second = make_job(alice), make_job(bob)
    assert queue.run_next() == first
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.status == Status.DONE, first.error
    assert second.status == Status.QUEUED


# ---------------------------------------------------------------------------
# Music from Navidrome (fake server, real ffmpeg)
# ---------------------------------------------------------------------------


def _tone(seconds, comment=""):
    """An MP3 tone of `seconds`, optionally with a comment tag (a licence)."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "tone.mp3"
        command = [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=330:duration={seconds}",
        ]
        if comment:
            command += ["-metadata", f"comment={comment}"]
        subprocess.run([*command, "-c:a", "libmp3lame", str(path)], check=True)
        return path.read_bytes()


def _music_job(user, music, fit=True, items=6, **fields):
    return make_job(
        user,
        options={"format": "square", "music": music, "fit_to_music": fit},
        items=items,
        **fields,
    )


def test_a_chosen_song_sets_the_length_and_the_credits(
    alice, synthetic_style, videos_dir, navidrome, monkeypatch, isolated_tmp
):
    from tests.videos.fake_navidrome import song

    navidrome.playlists = {"PhotoTag": [song("s1", "Vals", "Orquesta", duration=24)]}
    navidrome.files = {"s1": _tone(24)}
    credits = []
    original = runner.montage.credits
    monkeypatch.setattr(
        runner.montage,
        "credits",
        lambda selection, ctx, music=None, background=None: (
            credits.append(music) or original(selection, ctx, music, background)
        ),
    )
    synthetic_style.estimate = lambda selection, hold, **_: 5 + len(selection.items) * hold
    synthetic_style.HOLD_SECONDS, synthetic_style.HOLD_LIMITS = 2.0, (0.8, 4.0)

    job = _music_job(alice, "s1")
    queue.claim_next()
    runner.run(job, load_image=load_synthetic)

    assert job.status == Status.DONE, job.error
    assert job.music == {"id": "s1", "title": "Vals", "artist": "Orquesta", "license": ""}
    assert credits == [{"title": "Vals", "artist": "Orquesta", "license": ""}]
    assert _streams(storage.path(job.video_key), "audio")
    assert not job.notice
    # The song is never stored: only the video and its thumbnail, and no temporary files.
    stored = sorted(p.suffix for p in Path(videos_dir).rglob("*.*"))
    assert stored == [".jpg", ".mp4"]
    assert not any(isolated_tmp.iterdir())


def test_fit_to_music_changes_how_long_each_element_is_shown(
    alice, synthetic_style, videos_dir, navidrome
):
    from tests.videos.fake_navidrome import song

    navidrome.playlists = {"PhotoTag": [song("s1", duration=20)]}
    navidrome.files = {"s1": _tone(20)}
    seen = []
    original = synthetic_style.clips

    def clips(selection, ctx):
        seen.append(ctx.option("hold_seconds"))
        return original(selection, ctx)

    synthetic_style.clips = clips
    synthetic_style.estimate = lambda selection, hold, **_: 5 + len(selection.items) * hold
    synthetic_style.HOLD_SECONDS, synthetic_style.HOLD_LIMITS = 2.0, (0.8, 4.0)
    job = _music_job(alice, "s1")
    queue.claim_next()
    runner.run(job, load_image=load_synthetic)
    assert job.status == Status.DONE, job.error
    assert seen == [pytest.approx((20 - 5) / 6, rel=0.02)]  # 2.5 s, within 0.8–4 s

    seen.clear()
    job = _music_job(alice, "s1", fit=False)
    queue.claim_next()
    runner.run(job, load_image=load_synthetic)
    assert seen == [None]


def test_automatic_music_and_shareable_licence(
    alice, synthetic_style, videos_dir, navidrome, settings
):
    from tests.videos.fake_navidrome import song

    settings.NAVIDROME_PLAYLIST_SHAREABLE = "PhotoTag CC"
    navidrome.playlists = {"PhotoTag CC": [song("cc", "Libre", "Autora", duration=20)]}
    navidrome.files = {"cc": _tone(20, comment="CC BY 4.0")}
    synthetic_style.estimate = lambda selection, hold, **_: 5 + len(selection.items) * hold
    synthetic_style.HOLD_SECONDS, synthetic_style.HOLD_LIMITS = 2.0, (0.8, 4.0)
    job = _music_job(alice, "auto")
    queue.claim_next()
    runner.run(job, load_image=load_synthetic)
    assert job.status == Status.DONE, job.error
    assert job.music["id"] == "cc" and job.music["license"] == "CC BY 4.0"


def test_navidrome_down_or_a_failed_download_gives_a_video_without_music(
    alice, synthetic_style, videos_dir, navidrome
):
    from tests.videos.fake_navidrome import song

    navidrome.playlists = {"PhotoTag": [song("s1")]}  # listed, but its file is missing
    job = _music_job(alice, "s1")
    queue.claim_next()
    runner.run(job, load_image=load_synthetic)
    assert job.status == Status.DONE, job.error
    assert job.music is None and "sin música" in job.notice
    assert not _streams(storage.path(job.video_key), "audio")

    from django.core.cache import cache

    cache.clear()
    navidrome.down = True
    job = _music_job(alice, "auto")
    queue.claim_next()
    runner.run(job, load_image=load_synthetic)
    assert job.status == Status.DONE and "Navidrome" in job.notice
