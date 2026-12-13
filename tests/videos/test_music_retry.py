"""A song that fails to download now and then (docs/spec/videos.md, 10.5): its own timeout,
retries, another song of the same pool, the reason kept and `video_music_redo`.
Downloads come from the fake Navidrome and ffprobe is mocked: nothing is rendered."""

import logging
from pathlib import Path

import pytest
from django.core.management import call_command

from catalog.models import FileCleanup
from tests.videos.conftest import make_job
from tests.videos.fake_navidrome import song
from videos.models import VideoJob
from videos.services import music, runner, subsonic

pytestmark = pytest.mark.django_db

Status = VideoJob.Status
NOTICE = "No se pudo descargar la canción: el vídeo se generó sin música."


@pytest.fixture
def flaky(navidrome, monkeypatch):
    """Downloads of the ids in `failing` time out (`failing[id]` times, None = always)."""
    failing, downloads, waits = {}, [], []
    answer = navidrome.urlopen

    def urlopen(request, timeout=None):
        if "/rest/download.view" in request.full_url:
            song_id = request.full_url.split("&id=")[-1].split("&")[0]
            downloads.append(song_id)
            left = failing.get(song_id, 0)
            if left is None or left > 0:
                if left:
                    failing[song_id] = left - 1
                raise TimeoutError("timed out")
        return answer(request, timeout)

    monkeypatch.setattr(subsonic.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(runner.time, "sleep", waits.append)
    monkeypatch.setattr(runner, "MUSIC_RETRY_WAITS", (5, 15))
    monkeypatch.setattr(runner.encoder, "probe", lambda path: {"duration": 20.0, "comment": ""})
    monkeypatch.setattr(runner.timing, "natural_seconds", lambda *a, **k: 20)
    monkeypatch.setattr(music.random, "choice", lambda seq: seq[0])  # the closest one
    navidrome.playlists = {
        "PhotoTag": [song(f"s{n}", f"Canción {n}", duration=19 + n) for n in range(1, 5)]
    }
    navidrome.files = {f"s{n}": b"ID3" + b"x" * 100 for n in range(1, 5)}
    return failing, downloads, waits


def _music(job, tmp_path):
    return runner._music(job, tmp_path, object(), None)


def _job(user, choice="auto"):
    return make_job(user, options={"format": "square", "music": choice, "fit_to_music": False})


def test_a_timeout_twice_is_retried_with_the_same_song(alice, flaky, tmp_path, caplog):
    failing, downloads, waits = flaky
    failing["s1"] = 2
    with caplog.at_level(logging.WARNING, logger="videos"):
        song = _music(_job(alice, "s1"), tmp_path)
    assert song.path and song.song_id == "s1" and not song.notice and not song.error
    assert downloads == ["s1", "s1", "s1"]
    assert waits == [5, 15]
    retries = [r.getMessage() for r in caplog.records if "video_music_retry" in r.getMessage()]
    assert len(retries) == 2
    assert "song=s1 attempt=1 error=download: TimeoutError" in retries[0]
    assert not any("video_music_failed" in r.getMessage() for r in caplog.records)


def test_a_song_that_always_fails_is_swapped_for_another(alice, flaky, tmp_path):
    failing, downloads, _waits = flaky
    failing["s1"] = None
    song = _music(_job(alice), tmp_path)
    assert song.song_id == "s2" and song.path and not song.notice
    assert downloads == ["s1", "s1", "s1", "s2"]


def test_a_chosen_song_is_retried_but_never_swapped(alice, flaky, tmp_path):
    failing, downloads, _waits = flaky
    failing["s1"] = None
    song = _music(_job(alice, "s1"), tmp_path)
    assert song.path is None and song.notice == NOTICE
    assert downloads == ["s1"] * 3


def test_three_failing_songs_give_a_video_without_music(alice, flaky, tmp_path, caplog):
    failing, downloads, _waits = flaky
    failing.update({"s1": None, "s2": None, "s3": None})
    with caplog.at_level(logging.WARNING, logger="videos"):
        song = _music(_job(alice), tmp_path)
    assert song.path is None and song.credits is None
    assert song.notice == NOTICE and song.error == "download: TimeoutError"
    assert downloads == ["s1"] * 3 + ["s2"] * 3 + ["s3"] * 3  # s4 is never tried
    failed = [r.getMessage() for r in caplog.records if "video_music_failed" in r.getMessage()]
    assert len(failed) == 1 and "songs=3 attempts=9" in failed[0]
    assert not list(tmp_path.iterdir())  # no partial files left


def test_the_job_keeps_the_reason(alice, flaky, tmp_path, monkeypatch, videos_dir):
    failing, _downloads, _waits = flaky
    failing.update({"s1": None, "s2": None, "s3": None})
    job = _job(alice)
    job.style = "synthetic"

    def render(job, workdir, load_image=None):
        video, thumbnail = Path(workdir) / "video.mp4", Path(workdir) / "video.jpg"
        video.write_bytes(b"mp4")
        thumbnail.write_bytes(b"jpg")
        return video, thumbnail, runner._music(job, workdir, object(), None)

    monkeypatch.setattr(runner, "render", render)
    runner.run(job)
    assert job.status == Status.DONE and job.music is None
    assert job.notice == NOTICE and job.music_error == "download: TimeoutError"


def test_download_has_its_own_timeout(monkeypatch, settings, tmp_path):
    from tests.videos.fake_navidrome import FakeNavidrome

    settings.NAVIDROME_URL = "http://192.0.2.10:4533"
    settings.NAVIDROME_USER, settings.NAVIDROME_PASSWORD = "phototag", "secret"
    settings.NAVIDROME_DOWNLOAD_TIMEOUT_SECONDS = 60
    fake = FakeNavidrome(playlists={"PhotoTag": [song("1")]}, files={"1": b"ID3xx"})
    timeouts = {}

    def urlopen(request, timeout=None):
        endpoint = request.full_url.split("/rest/")[1].split(".view")[0]
        timeouts[endpoint] = timeout
        return fake.urlopen(request, timeout)

    monkeypatch.setattr(subsonic.urllib.request, "urlopen", urlopen)
    client = subsonic.Client.from_settings()
    client.playlists()
    client.download("1", tmp_path / "song.mp3", 1000)
    assert timeouts == {"getPlaylists": 10, "download": 60}


def test_a_read_that_times_out_is_a_subsonic_error(monkeypatch, tmp_path):
    class Slow:
        headers = {"Content-Type": "audio/mpeg"}

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, size):
            raise TimeoutError("timed out")

    monkeypatch.setattr(subsonic.urllib.request, "urlopen", lambda request, timeout: Slow())
    client = subsonic.Client("http://192.0.2.10:4533", "phototag", "secret", 10, 60)
    with pytest.raises(subsonic.SubsonicError, match="download: TimeoutError"):
        client.download("1", tmp_path / "song.mp3", 1000)


# --- video_music_redo ------------------------------------------------------------------


@pytest.fixture
def made(alice, videos_dir):
    def done(**fields):
        job = make_job(alice, origin=VideoJob.Origin.AUTO)
        values = {"status": Status.DONE, "video_key": f"v{job.pk}", "notice": NOTICE}
        VideoJob.objects.filter(pk=job.pk).update(**(values | fields))
        job.refresh_from_db()
        return job

    return {
        "target": done(music_error="download: TimeoutError"),
        "with_music": done(music={"id": "s1"}, notice=""),
        "other_notice": done(notice="Navidrome no respondió: el vídeo se generó sin música."),
        "failed": done(status=Status.FAILED),
    }


def _statuses():
    return dict(VideoJob.objects.values_list("pk", "status"))


def test_video_music_redo_dry_run_changes_nothing(made, capsys):
    before = _statuses()
    call_command("video_music_redo", "--dry-run")
    assert _statuses() == before
    out = capsys.readouterr().out
    assert f"job {made['target'].pk}" in out and "would queue again" in out
    assert f"job {made['with_music'].pk}" not in out


def test_video_music_redo_queues_only_the_videos_without_music(made, capsys):
    call_command("video_music_redo")
    statuses = _statuses()
    target = made["target"]
    assert statuses.pop(target.pk) == Status.QUEUED
    assert set(statuses.values()) == {Status.DONE, Status.FAILED}
    target.refresh_from_db()
    assert target.video_key == f"v{target.pk}" and not target.notice and not target.music_error
    assert f"job {target.pk}" in capsys.readouterr().out


def test_video_music_redo_filters_by_id_and_day(made):
    call_command("video_music_redo", "--ids", str(made["with_music"].pk))
    assert VideoJob.objects.filter(status=Status.QUEUED).count() == 0
    call_command("video_music_redo", "--since", "2999-01-01")
    assert VideoJob.objects.filter(status=Status.QUEUED).count() == 0


def test_a_video_made_again_replaces_its_old_files(alice, navidrome, videos_dir, monkeypatch):
    job = make_job(alice, options={"format": "square", "music": "none"})
    VideoJob.objects.filter(pk=job.pk).update(video_key="old-v", thumbnail_key="old-t")
    job.refresh_from_db()

    def render(job, workdir, load_image=None):
        video, thumbnail = Path(workdir) / "video.mp4", Path(workdir) / "video.jpg"
        video.write_bytes(b"mp4")
        thumbnail.write_bytes(b"jpg")
        return video, thumbnail, runner.Music()

    monkeypatch.setattr(runner, "render", render)
    monkeypatch.setattr(runner.encoder, "probe", lambda path: {"duration": 5.0})
    runner.run(job)
    assert job.status == Status.DONE and job.video_key not in ("", "old-v")
    names = set(FileCleanup.objects.values_list("name", flat=True))
    assert {"old-v", "old-t"} <= names
