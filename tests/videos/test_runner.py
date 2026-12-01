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
        runner, "_music", lambda job, workdir: (song, {"title": "La", "artist": "Seno"})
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
