import shutil

import numpy as np
import pytest
from django.utils import translation

from catalog.models import EventType, Person, Photo
from tests.videos.conftest import load_synthetic, make_face, make_job
from videos.models import VideoJob
from videos.services import canvas, encoder, engine, montage, queue, runner
from videos.services.sources import person as person_source
from videos.services.styles import years

pytestmark = pytest.mark.django_db

SMALL = canvas.Canvas(320, 320)


@pytest.fixture
def carmen(db):
    return Person.objects.create(display_name="Carmen")


@pytest.fixture
def three_faces(carmen):
    return [make_face(carmen, year) for year in (1960, 1980, 2000)]


def _clips(carmen, **options):
    selection = person_source.select(carmen).selection()
    ctx = engine.RenderContext(canvas=SMALL, options=options, load_image=load_synthetic)
    return selection, ctx, years.YearsStyle().clips(selection, ctx)


def test_each_face_is_fully_visible_for_hold_seconds(carmen, three_faces):
    selection, ctx, clips = _clips(carmen)
    assert len(clips) == 3
    assert all(clip.duration == pytest.approx(1.5 + 2 * 0.8) for clip in clips)
    timeline = montage.build(selection, clips, ctx)
    # Cover 2 s + 3 × 3.1 s + credits 3 s − 4 crossfades of 0.8 s.
    assert timeline.duration == pytest.approx(2 + 3 * 3.1 + 3 - 4 * 0.8)
    assert timeline.frame_at(5.0).shape == (320, 320, 3)


def test_smooth_motion_zooms_slowly(carmen, three_faces):
    _, _, moving = _clips(carmen, smooth_motion=True)
    start, end = moving[0].render(0.0), moving[0].render(moving[0].duration - 0.01)
    assert not np.array_equal(start, end)

    _, _, still = _clips(carmen, smooth_motion=False)
    assert np.array_equal(still[0].render(0.0), still[0].render(still[0].duration - 0.01))


def test_zoom_keeps_the_centre_and_grows_up_to_four_percent():
    frame = np.zeros((101, 101, 3), np.uint8)
    frame[50, 50] = 255
    frame[50, 90] = 255
    zoomed = years.zoom(frame, 1.04, (50, 50))
    assert zoomed[50, 50].max() == 255  # the centre does not move
    assert zoomed[50, 90].max() < 255  # a point 40 px away moves out by ~1.6 px


def test_frame_cache_is_bounded():
    built = []
    cache = years._FrameCache(lambda index: built.append(index) or index, size=3)
    for index in [0, 1, 0, 2, 3, 4, 3]:
        cache.get(index)
    assert len(cache.frames) == 3
    assert built == [0, 1, 2, 3, 4]  # 3 was still cached at the end


def test_caption_shows_the_year_and_optionally_the_event(carmen):
    boda = EventType.objects.get(name="Boda")
    face = make_face(carmen, 1975, event_type=boda, event_description="Boda de Luis y Ana")
    item = engine.Item(engine.FACE, face.pk, 1975, "1975")
    assert years._caption(face, item, show_event=False) == "1975"
    assert years._caption(face, item, show_event=True) == "1975 · Boda de Luis y Ana"
    Photo.objects.filter(pk=face.photo_id).update(event_description="")
    face.refresh_from_db()
    with translation.override("es"):
        assert years._caption(face, item, show_event=True) == "1975 · Boda"

    decade_item = engine.Item(engine.FACE, face.pk, 1975, decade=1970)
    with translation.override("es"):
        assert years._caption(face, decade_item, show_event=False) == "años 70"


def test_deleted_faces_fail_with_a_clear_error(carmen, three_faces):
    selection = person_source.select(carmen).selection()
    three_faces[1].delete()
    ctx = engine.RenderContext(canvas=SMALL, load_image=load_synthetic)
    with pytest.raises(ValueError, match="no longer exist"):
        years.YearsStyle().clips(selection, ctx)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_full_years_video(alice, carmen, three_faces, videos_dir):
    selection = person_source.select(carmen).selection()
    job = make_job(
        alice,
        person=carmen,
        style=VideoJob.Style.YEARS,
        items=engine.items_to_json(selection.items),
        options={"format": "square", "color": "sepia", "highlight_face": True},
    )
    queue.claim_next()
    runner.run(job, load_image=load_synthetic)
    assert job.status == VideoJob.Status.DONE, job.error
    assert job.duration_seconds == pytest.approx(2 + 3 * 3.1 + 3 - 4 * 0.8, abs=0.1)
    from videos.services import storage

    streams = encoder.probe(storage.path(job.video_key))["streams"]
    assert streams[0]["width"] == 1080
