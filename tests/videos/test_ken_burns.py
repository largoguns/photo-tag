import shutil

import numpy as np
import pytest

from catalog.models import EventType, Person
from tests.videos.conftest import load_synthetic, make_job, make_photo
from videos.models import VideoJob
from videos.services import canvas, encoder, engine, montage, queue, runner, storage
from videos.services.styles import ken_burns as kb

LANDSCAPE = canvas.Canvas(1920, 1080)


def _contains(outer, inner, tolerance=0.5):
    ox, oy, ow, oh = outer
    ix, iy, iw, ih = inner
    return (
        ix >= ox - tolerance
        and iy >= oy - tolerance
        and ix + iw <= ox + ow + tolerance
        and iy + ih <= oy + oh + tolerance
    )


def _inside_canvas(rect, c=LANDSCAPE):
    return _contains((0, 0, c.width, c.height), rect)


@pytest.mark.parametrize("index", [0, 1, 2, 3])
@pytest.mark.parametrize(
    "boxes",
    [
        [(100, 120, 60, 80)],  # one small face near a corner
        [(300, 200, 50, 60), (420, 210, 55, 65)],  # two people
        [(20, 20, 760, 560)],  # a face as big as the photo
    ],
)
def test_the_movement_ends_on_the_faces(index, boxes):
    target = kb.faces_rect(boxes, (800, 600), LANDSCAPE)
    movement = kb.plan(LANDSCAPE, target, index, seed=1)
    for s in (0.0, 0.5, 1.0):
        zoom, center = movement.at(s)
        assert 1.0 <= zoom <= kb.MAX_ZOOM + 1e-9
        assert _inside_canvas(kb.viewport(LANDSCAPE, zoom, center))
    end = kb.viewport(LANDSCAPE, movement.end_zoom, movement.end_center)
    assert _contains(end, target)  # spec 14: the final framing contains the faces


def test_it_alternates_closer_and_farther():
    target = kb.faces_rect([(300, 200, 80, 100)], (800, 600), LANDSCAPE)
    closer, farther = kb.plan(LANDSCAPE, target, 0, 1), kb.plan(LANDSCAPE, target, 1, 1)
    assert closer.start_zoom == 1.0 and closer.end_zoom == pytest.approx(kb.MAX_ZOOM)
    assert (
        farther.start_zoom == pytest.approx(kb.MAX_ZOOM) and farther.end_zoom < farther.start_zoom
    )


def test_small_faces_are_centred_at_the_end():
    target = kb.faces_rect([(380, 280, 40, 40)], (800, 600), LANDSCAPE)  # centre of the photo
    movement = kb.plan(LANDSCAPE, target, 0, 1)
    tx, ty, tw, th = target
    assert movement.end_center == pytest.approx((tx + tw / 2, ty + th / 2))


def test_photos_without_faces_pick_a_reproducible_point():
    first = kb.plan(LANDSCAPE, None, 0, seed=42)
    assert first == kb.plan(LANDSCAPE, None, 0, seed=42)
    ends = {kb.plan(LANDSCAPE, None, 0, seed=s).end_center for s in range(30)}
    assert len(ends) > 1
    for s in range(30):
        movement = kb.plan(LANDSCAPE, None, s % 2, seed=s)
        assert _inside_canvas(kb.viewport(LANDSCAPE, movement.end_zoom, movement.end_center))


def test_whole_photo_over_its_blurred_copy_never_black_bars():
    portrait = np.full((900, 600, 3), 150, np.uint8)
    prepared = kb.prepare(portrait, LANDSCAPE)
    for zoom, center in [(1.0, (960, 540)), (kb.MAX_ZOOM, (700, 400))]:
        frame = kb.compose(prepared, LANDSCAPE, zoom, center)
        assert frame.shape == (1080, 1920, 3)
        assert frame.min() > 60
    # At zoom 1 the photo is whole and centred.
    frame = kb.compose(prepared, LANDSCAPE, 1.0, (960, 540))
    x, y, w, h = canvas.contain_rect((600, 900), LANDSCAPE)
    assert frame[540, round(x + w / 2)].tolist() == [150, 150, 150]


@pytest.mark.django_db
def test_clips_aim_at_the_focus_face_and_render():
    ana, luis = (
        Person.objects.create(display_name="Ana"),
        Person.objects.create(display_name="Luis"),
    )
    photo = make_photo(faces=[(20, 20, 60, 60, ana), (500, 400, 60, 60, luis)])
    luis_face = photo.faces.get(person=luis)
    focused = engine.Item(engine.PHOTO, photo.pk, 1985, focus=luis_face.pk)
    selection = engine.Selection("Boda", [focused, engine.Item(engine.PHOTO, photo.pk, 1985)])
    ctx = engine.RenderContext(
        canvas=canvas.Canvas(480, 270), options={"show_year": True}, load_image=load_synthetic
    )
    clips = kb.KenBurnsStyle().clips(selection, ctx)
    assert [clip.duration for clip in clips] == [pytest.approx(3.0 + 1.6)] * 2
    assert clips[0].render(0.0).shape == (270, 480, 3)
    assert not np.array_equal(clips[0].render(0.0), clips[0].render(4.0))
    timeline = montage.build(selection, clips, ctx)
    assert timeline.duration == pytest.approx(2 + 2 * 4.6 + 3 - 3 * 0.8)


@pytest.mark.django_db
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
@pytest.mark.video
def test_full_ken_burns_video(alice, videos_dir):
    boda = EventType.objects.get(name="Boda")
    rows = [make_photo(boda, "Boda", year=1985, faces=[(100, 100, 80, 80, None)]) for _ in range(3)]
    job = make_job(
        alice,
        source_type=VideoJob.SourceType.EVENT,
        event_type=boda,
        event_description="Boda",
        style=VideoJob.Style.KEN_BURNS,
        items=[{"kind": "photo", "pk": r.pk, "year": 1985} for r in rows],
        options={"format": "landscape"},
    )
    queue.claim_next()
    runner.run(job, load_image=load_synthetic)
    assert job.status == VideoJob.Status.DONE, job.error
    assert job.duration_seconds == pytest.approx(2 + 3 * 4.6 + 3 - 4 * 0.8, abs=0.1)
    video = encoder.probe(storage.path(job.video_key))["streams"][0]
    assert (video["width"], video["height"]) == (1920, 1080)


def test_pace_goes_from_three_to_two_seconds_then_gives_up():
    assert kb.pace(10, 2, 300) == kb.HOLD_SECONDS
    hold = kb.pace(90, 0, 300)
    assert kb.FAST_HOLD_SECONDS <= hold < kb.HOLD_SECONDS
    assert kb.duration(90, 0, hold) <= 300 < kb.duration(90, 0, hold + 0.1)
    assert kb.pace(kb.max_photos(0, 300, kb.FAST_HOLD_SECONDS) + 1, 0, 300) is None
    assert kb.max_photos(0, 300, kb.FAST_HOLD_SECONDS) > kb.max_photos(0, 300)
    assert kb.KenBurnsStyle.default_hold({"hold_seconds": 2.4}) == 2.4
    assert kb.KenBurnsStyle.default_hold({}) == kb.HOLD_SECONDS


@pytest.mark.django_db
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
@pytest.mark.video
def test_full_vertical_video_with_its_pace(alice, videos_dir):
    rosa = Person.objects.create(display_name="Rosa")
    rows = [make_photo(year=1985, faces=[(100, 100, 80, 80, rosa)]) for _ in range(2)]
    job = make_job(
        alice,
        source_type=VideoJob.SourceType.PERSON_PHOTOS,
        person=rosa,
        style=VideoJob.Style.KEN_BURNS,
        items=[
            {"kind": "photo", "pk": rows[0].pk, "year": 1985, "chapter": "1985"},
            {"kind": "photo", "pk": rows[1].pk, "year": None, "chapter": "undated"},
        ],
        options={"format": "vertical", "hold_seconds": 2.0},
    )
    queue.claim_next()
    runner.run(job, load_image=load_synthetic)
    assert job.status == VideoJob.Status.DONE, job.error
    assert job.duration_seconds == pytest.approx(kb.duration(2, 2, 2.0), abs=0.1)
    video = encoder.probe(storage.path(job.video_key))["streams"][0]
    assert (video["width"], video["height"]) == (1080, 1920)


@pytest.mark.django_db
def test_a_card_before_each_chapter_in_the_site_language(monkeypatch):
    from django.utils import translation

    from videos.services import montage as montage_module

    navidad = EventType.objects.get(name="Navidad")
    EventType.objects.filter(pk=navidad.pk).update(name_en="Christmas")
    rows = [make_photo(navidad, year=1975) for _ in range(3)]
    items = [
        engine.Item(engine.PHOTO, rows[0].pk, 1975, decade=1970, chapter="1970s"),
        engine.Item(engine.PHOTO, rows[1].pk, 1985, chapter="1985"),
        engine.Item(engine.PHOTO, rows[2].pk, 1985, chapter="1985"),
    ]
    titles = []
    original = montage_module.chapter_card
    monkeypatch.setattr(
        montage_module,
        "chapter_card",
        lambda title, *args, **kwargs: titles.append(title) or original(title, *args, **kwargs),
    )
    ctx = engine.RenderContext(
        canvas=canvas.Canvas(480, 270),
        options={"chapter_type": navidad.pk},
        load_image=load_synthetic,
    )
    with translation.override("es"):
        clips = kb.KenBurnsStyle().clips(engine.Selection("Navidad", items), ctx)
    assert [c.name.split("-")[0] for c in clips] == [
        "chapter",
        "photo",
        "chapter",
        "photo",
        "photo",
    ]
    assert titles == ["Navidad · años 70", "Navidad 1985"]
    assert clips[0].duration == pytest.approx(1.5 + 1.6)

    timeline = montage.build(engine.Selection("Navidad", items), clips, ctx)
    assert timeline.duration == pytest.approx(kb.duration(3, 2))

    with translation.override("en"):
        titles.clear()
        kb.KenBurnsStyle().clips(engine.Selection("Navidad", items), ctx)
    assert titles == ["Christmas · the 70s", "Christmas 1985"]


def test_duration_budget():
    assert kb.duration(60, 30) > 300
    assert kb.duration(kb.max_photos(30, 300), 30) <= 300
    assert kb.duration(kb.max_photos(30, 300) + 1, 30) > 300


def test_thumbnail_is_a_photo_not_a_chapter_card():
    from videos.services.timeline import Timeline, still

    blank = canvas.Canvas(16, 16).blank()
    timeline = Timeline()
    timeline.add(still(blank, 2.0, name="cover"))
    timeline.add(still(blank, 3.1, fade_in=0.8, name="chapter"))
    timeline.add(still(blank, 4.6, fade_in=0.8, name="photo-1"))
    photo_start = timeline.start_of(2)
    assert runner.thumbnail_frame(timeline) == round((photo_start + 0.8) * 30)
