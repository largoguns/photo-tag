import pytest

from catalog.models import FileCleanup
from scanner.services import deletion
from tests.videos.conftest import make_job
from videos.models import VideoJob
from videos.services import storage


@pytest.mark.parametrize("key", ["", "../escape.mp4", "videos/../../escape.mp4", "/etc/passwd"])
def test_keys_outside_the_videos_directory_are_rejected(videos_dir, key):
    with pytest.raises(ValueError):
        storage.path(key)


def test_store_and_delete(videos_dir, tmp_path):
    source = tmp_path / "video.mp4"
    source.write_bytes(b"x" * 1234)
    video_key, thumbnail_key = storage.new_keys()
    assert video_key.startswith("videos/") and video_key.endswith(".mp4")
    assert thumbnail_key == video_key.replace(".mp4", ".jpg")

    assert storage.store(source, video_key) == 1234
    assert storage.exists(video_key)
    assert list(storage.path(video_key).parent.iterdir()) == [storage.path(video_key)]

    storage.delete(video_key)
    assert not storage.exists(video_key)
    storage.delete(video_key)  # already gone: no error


@pytest.mark.django_db
def test_used_bytes_by_origin():
    make_job(video_key="videos/a.mp4", video_size=100)
    make_job(origin=VideoJob.Origin.AUTO, video_key="videos/b.mp4", video_size=50)
    make_job()  # not finished: no file
    assert storage.used_bytes() == 150
    assert storage.used_bytes(VideoJob.Origin.AUTO) == 50


@pytest.mark.django_db
def test_deleting_a_video_leaves_its_files_to_the_worker(videos_dir, tmp_path):
    source = tmp_path / "file"
    source.write_bytes(b"data")
    video_key, thumbnail_key = storage.new_keys()
    storage.store(source, video_key)
    storage.store(source, thumbnail_key)
    job = make_job(video_key=video_key, thumbnail_key=thumbnail_key, video_size=4)

    job.delete()
    assert set(FileCleanup.objects.values_list("kind", "name")) == {
        (FileCleanup.Kind.VIDEO, video_key),
        (FileCleanup.Kind.VIDEO, thumbnail_key),
    }
    assert storage.exists(video_key)  # the web does not touch the files

    assert deletion.run_cleanups() == 2
    assert not storage.exists(video_key) and not storage.exists(thumbnail_key)
    assert not FileCleanup.objects.exists()
