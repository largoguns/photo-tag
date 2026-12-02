import numpy as np
import pytest

from tests.videos.conftest import load_synthetic, synthetic_image
from videos.services import canvas, color, engine, montage, text
from videos.services.timeline import FPS, Clip, Timeline, still

SMALL = canvas.Canvas(160, 120)


def solid(value, canvas_=SMALL):
    return canvas_.blank(value)


# ---------------------------------------------------------------------------
# Timeline
# ---------------------------------------------------------------------------


def test_frame_count_matches_the_duration_and_fades_overlap():
    timeline = Timeline()
    timeline.add(still(solid(0), 2.0))
    timeline.add(still(solid(200), 1.5, fade_in=0.8))
    assert timeline.duration == pytest.approx(2.7)
    assert timeline.frame_count == round(2.7 * FPS)
    assert len(list(timeline.frames())) == timeline.frame_count


def test_crossfade_mixes_both_clips_halfway():
    timeline = Timeline()
    timeline.add(still(solid(0), 2.0))
    start = timeline.add(still(solid(200), 2.0, fade_in=1.0))
    assert start == pytest.approx(1.0)
    assert timeline.frame_at(0.5).mean() == 0
    assert timeline.frame_at(1.5).mean() == pytest.approx(100, abs=1)
    assert timeline.frame_at(2.5).mean() == 200


def test_fades_never_exceed_the_clips():
    timeline = Timeline()
    timeline.add(still(solid(0), 0.5))
    timeline.add(still(solid(10), 0.4, fade_in=2.0))
    assert timeline.entries[1][1].fade_in == pytest.approx(0.4)
    with pytest.raises(ValueError):
        timeline.add(Clip(0, lambda t: solid(0)))


def test_moving_clip_receives_local_time():
    times = []
    timeline = Timeline()
    timeline.add(still(solid(0), 1.0))
    timeline.add(Clip(1.0, lambda t: times.append(t) or solid(0)))
    timeline.frame_at(1.25)
    assert times == [pytest.approx(0.25)]


# ---------------------------------------------------------------------------
# Montage
# ---------------------------------------------------------------------------


def _selection(count=3):
    items = [engine.Item(engine.PHOTO, pk, year=1980 + pk) for pk in range(count)]
    return engine.Selection("Navidades", items, year_from=1980, year_to=1982)


def test_montage_adds_cover_and_credits():
    ctx = engine.RenderContext(canvas=SMALL, load_image=load_synthetic)
    clips = [still(solid(100), 2.0, fade_in=0.8) for _ in range(3)]
    timeline = montage.build(_selection(), clips, ctx)
    names = [clip.name for _, clip in timeline.entries]
    assert names[0] == "cover" and names[-1] == "credits"
    expected = 2.0 + 3 * 2.0 + 3.0 - 4 * 0.8
    assert timeline.duration == pytest.approx(expected)


def test_montage_refuses_videos_longer_than_the_maximum():
    ctx = engine.RenderContext(canvas=SMALL, load_image=load_synthetic)
    clips = [still(solid(100), 60.0) for _ in range(6)]
    with pytest.raises(montage.VideoTooLong):
        montage.build(_selection(), clips, ctx, max_duration=300)


def test_chapter_card_and_credits_with_music_render():
    ctx = engine.RenderContext(canvas=SMALL, load_image=load_synthetic)
    card = montage.chapter_card("Navidades de los 70", ctx, synthetic_image(1))
    credits = montage.credits(
        _selection(), ctx, music={"title": "Canción", "artist": "Artista", "license": "CC BY"}
    )
    assert card.render(0).shape == (120, 160, 3)
    assert credits.render(0).shape == (120, 160, 3)


def test_selection_groups_consecutive_chapters_and_round_trips():
    items = [
        engine.Item(engine.PHOTO, 1, 1985, chapter="Navidad 1985"),
        engine.Item(engine.PHOTO, 2, 1985, chapter="Navidad 1985"),
        engine.Item(engine.PHOTO, 3, 1986, chapter="Navidad 1986"),
    ]
    selection = engine.Selection("Navidades", items, 1985, 1986)
    assert [(title, len(group)) for title, group in selection.chapters()] == [
        ("Navidad 1985", 2),
        ("Navidad 1986", 1),
    ]
    assert selection.years_label == "1985–1986"
    data = engine.items_to_json(items)
    assert [engine.Item.from_json(entry) for entry in data] == items
    assert engine.fingerprint(data) == engine.fingerprint(items)
    assert engine.fingerprint(items[:2]) != engine.fingerprint(items)


# ---------------------------------------------------------------------------
# Canvas
# ---------------------------------------------------------------------------


def test_fit_with_blur_keeps_the_whole_photo_and_no_black_bars():
    photo = np.full((100, 400, 3), 220, np.uint8)  # very wide photo on a square canvas
    frame = canvas.fit_with_blur(photo, canvas.Canvas(200, 200))
    assert frame.shape == (200, 200, 3)
    assert frame[100, 100].tolist() == [220, 220, 220]  # the photo, centred
    assert frame[5, 100].min() > 100  # blurred copy above it, not black


# ---------------------------------------------------------------------------
# Colour
# ---------------------------------------------------------------------------


def test_gray_world_removes_a_colour_cast():
    neutral = color.black_and_white(synthetic_image(3))  # a scene with no dominant colour
    image = neutral.astype(np.float32)
    cast = np.clip(image * [0.85, 1.0, 1.25], 0, 255).astype(np.uint8)  # warm cast (BGR)
    before = cast.reshape(-1, 3).mean(axis=0)
    after = color.gray_world(cast).reshape(-1, 3).mean(axis=0)
    assert after.max() - after.min() < 0.5 * (before.max() - before.min())


def test_gray_world_does_not_turn_skin_or_coloured_backgrounds_grey():
    skin = np.full((50, 50, 3), (120, 160, 220), np.uint8)  # BGR, a close-up of a face
    assert np.array_equal(color.gray_world(skin), skin)
    # A face on a purple wall: neither of them is a neutral reference.
    portrait = np.full((60, 60, 3), (170, 70, 160), np.uint8)
    portrait[15:45, 15:45] = (120, 160, 220)
    assert np.array_equal(color.gray_world(portrait), portrait)


def test_luminance_moves_towards_the_mean_of_the_video():
    dark, bright = np.full((50, 50, 3), 40, np.uint8), np.full((50, 50, 3), 200, np.uint8)
    grader = color.Grader.fit(color.NATURAL, [dark, bright])
    before = abs(color.mean_luminance(dark) - grader.target_luminance)
    after = abs(color.mean_luminance(grader.apply(dark)) - grader.target_luminance)
    assert after < before / 2


def test_black_and_white_and_sepia():
    image = synthetic_image(5)
    gray = color.Grader(color.BW).apply(image)
    assert (gray[..., 0] == gray[..., 1]).all() and (gray[..., 1] == gray[..., 2]).all()
    toned = color.Grader(color.SEPIA).apply(image).reshape(-1, 3).mean(axis=0)
    blue, green, red = toned
    assert red > green > blue  # warm brown tones


# ---------------------------------------------------------------------------
# Text
# ---------------------------------------------------------------------------


def test_titles_with_accents_are_drawn():
    frame = solid(0, canvas.Canvas(640, 360))
    overlay = text.render(
        [text.Line("Navidades de los 70 · Peñíscola", 40, bold=True)], canvas.Canvas(640, 360)
    )
    drawn = overlay.apply(frame)
    assert drawn.shape == frame.shape
    assert drawn.max() > 200  # white text over black


def test_long_titles_wrap_inside_the_canvas():
    narrow = canvas.Canvas(320, 320)
    overlay = text.render([text.Line("Boda de Luis y Ana en la ermita de San Isidro", 40)], narrow)
    assert overlay.x >= 0 and overlay.x + overlay.alpha.shape[1] <= narrow.width


def test_caption_sits_in_the_bottom_left_corner():
    square = canvas.Canvas(400, 400)
    overlay = text.caption("años 80", square)
    assert overlay.x < square.width / 4
    assert overlay.y + overlay.alpha.shape[0] > square.height * 3 / 4


def test_vertical_videos_keep_the_size_of_titles_and_captions():
    assert canvas.for_format(canvas.VERTICAL).size == (1080, 1920)
    square, vertical = canvas.Canvas(360, 360), canvas.Canvas(360, 640)
    assert vertical.short_side == 360
    assert text.caption("1985", square).alpha.shape == text.caption("1985", vertical).alpha.shape
    ctx = engine.RenderContext(canvas=vertical, load_image=load_synthetic)
    frame = montage.cover(_selection(), ctx, synthetic_image(1)).render(0)
    assert frame.shape == (640, 360, 3)
