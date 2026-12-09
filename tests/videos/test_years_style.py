import shutil

import numpy as np
import pytest
from django.utils import translation

from catalog.models import EventType, Person, PhotoEvent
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
    PhotoEvent.objects.filter(photo_id=face.photo_id).update(description="")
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
@pytest.mark.video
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


# ---------------------------------------------------------------------------
# Morphing (6.2)
# ---------------------------------------------------------------------------


def _ring(canvas, shift=0.0):
    angles = np.linspace(0, 2 * np.pi, 30, endpoint=False)
    center = np.array([canvas.width / 2 + shift, canvas.height * 0.45])
    return center + 40 * np.stack([np.cos(angles), np.sin(angles)], axis=1)


def _morph_clips(carmen, monkeypatch, points=True, **options):
    from videos.services import mesh

    calls = iter(range(100))
    monkeypatch.setattr(
        mesh,
        "face_points",
        lambda frame, canvas: _ring(canvas, next(calls) * 3) if points else None,
    )
    return _clips(carmen, morph=True, **options)


def test_morph_sequence_and_length(carmen, three_faces, monkeypatch):
    selection, ctx, clips = _morph_clips(carmen, monkeypatch)
    assert [c.name.split("-")[0] for c in clips] == ["face", "morph", "face", "morph", "face"]
    style = years.YearsStyle()
    timeline = montage.build(selection, clips, ctx)
    expected = style.estimate(selection, 0.6, options={"morph": True})
    assert timeline.duration == pytest.approx(expected)
    assert expected == pytest.approx(2 + 3 + 3 * 0.6 + 2 * 1.2)


def test_faces_with_points_are_morphed(carmen, three_faces, monkeypatch):
    from videos.services import morph

    made = []
    original = morph.Morph
    monkeypatch.setattr(morph, "Morph", lambda *args: made.append(args) or original(*args))
    _, _, clips = _morph_clips(carmen, monkeypatch, highlight_face=False)
    middle = clips[1].render(0.6)
    assert middle.shape == (320, 320, 3) and len(made) == 1


def test_a_face_without_points_is_crossfaded(carmen, three_faces, monkeypatch):
    from videos.services import morph

    monkeypatch.setattr(morph, "Morph", lambda *args: pytest.fail("no morph without points"))
    _, _, clips = _morph_clips(carmen, monkeypatch, points=False, smooth_motion=False)
    start, end = clips[0].render(0.0), clips[2].render(0.0)
    middle = clips[1].render(0.6)  # halfway: a blend of both faces
    blend = (start.astype(int) + end.astype(int)) / 2
    assert np.abs(middle.astype(int) - blend).mean() < 30


def test_highlight_and_caption_go_on_top_of_the_morph(carmen, three_faces, monkeypatch):
    from videos.services import faces, morph

    marked = []

    def mark(frame, canvas):
        frame = frame.copy()
        frame[:4, :4] = (0, 0, 255)
        return frame

    monkeypatch.setattr(faces, "highlight", mark)
    original = morph.Morph
    monkeypatch.setattr(
        morph,
        "Morph",
        lambda a, pa, b, pb, canvas: (
            marked.append((a[:4, :4] == (0, 0, 255)).all()) or original(a, pa, b, pb, canvas)
        ),
    )
    _, _, clips = _morph_clips(carmen, monkeypatch)
    frame = clips[1].render(0.6)
    assert marked == [False]  # the morph works on unhighlighted frames
    assert (frame[:4, :4] == (0, 0, 255)).all()  # the highlight is applied to its result


def test_fit_to_music_with_morph(carmen, three_faces):
    from videos.services import timing

    selection = person_source.select(carmen).selection()
    style = years.YearsStyle()
    options = {"morph": True}
    assert timing.natural_seconds(style, selection, options) == pytest.approx(5 + 3 * 0.6 + 2.4)
    hold = timing.fit_hold(style, selection, 15, options=options)
    assert style.estimate(selection, hold, options=options) == pytest.approx(15)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
@pytest.mark.video
def test_full_morph_video(alice, carmen, three_faces, videos_dir, monkeypatch):
    from videos.services import mesh

    monkeypatch.setattr(mesh, "face_points", lambda frame, canvas: _ring(canvas))
    selection = person_source.select(carmen).selection()
    job = make_job(
        alice,
        person=carmen,
        style=VideoJob.Style.YEARS,
        items=engine.items_to_json(selection.items),
        options={"format": "square", "morph": True},
    )
    queue.claim_next()
    runner.run(job, load_image=load_synthetic)
    assert job.status == VideoJob.Status.DONE, job.error
    assert job.duration_seconds == pytest.approx(5 + 3 * 0.6 + 2 * 1.2, abs=0.1)
