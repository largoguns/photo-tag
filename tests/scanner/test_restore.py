"""Restoring algorithms with synthetic images (docs/spec/restore.md, «Tests»)."""

import cv2
import numpy as np
import pytest

from catalog.models import Photo
from scanner.services import color, restore


def textured(size=(600, 800), seed=1):
    """A soft, real-looking image: smooth gradients and big shapes, no specks."""
    rng = np.random.default_rng(seed)
    height, width = size
    y, x = np.mgrid[0:height, 0:width].astype(np.float32)
    base = 120 + 50 * np.sin(x / 90) * np.cos(y / 70)
    image = np.dstack([base * 0.9, base, base * 1.1]).clip(0, 255).astype(np.uint8)
    for _ in range(8):
        centre = (int(rng.integers(80, width - 80)), int(rng.integers(80, height - 80)))
        colour = [int(c) for c in rng.integers(60, 200, 3)]
        cv2.circle(image, centre, int(rng.integers(30, 70)), colour, -1)
    return cv2.GaussianBlur(image, (0, 0), 2)


def specks(image, count=60, seed=2):
    rng = np.random.default_rng(seed)
    dirty = image.copy()
    points = []
    for _ in range(count):
        x, y = (
            int(rng.integers(20, image.shape[1] - 20)),
            int(rng.integers(20, image.shape[0] - 20)),
        )
        value = 255 if rng.random() < 0.5 else 10
        cv2.circle(dirty, (x, y), int(rng.integers(1, 3)), (value, value, value), -1)
        points.append((x, y))
    return dirty, points


def lab_ab_mean(image, mask=None):
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)
    a, b = lab[..., 1] - 128, lab[..., 2] - 128
    if mask is not None:
        a, b = a[mask], b[mask]
    return float(a.mean()), float(b.mean())


def chroma(image):
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)
    return np.hypot(lab[..., 1] - 128, lab[..., 2] - 128)


# --- Dust and specks ----------------------------------------------------------------------


def test_specks_go_away():
    clean = textured()
    dirty, points = specks(clean)

    restored = restore.remove_dust(dirty)

    for x, y in points:
        before = np.abs(dirty[y, x].astype(int) - clean[y, x].astype(int)).max()
        after = np.abs(restored[y, x].astype(int) - clean[y, x].astype(int)).max()
        assert after < max(25, before / 4), (x, y)


def test_fine_real_detail_is_kept():
    """A fine regular pattern (a fabric, a fence) is not dust."""
    pattern = np.full((400, 400, 3), 150, np.uint8)
    pattern[::4, :] = 60
    pattern[:, ::4] = 60

    restored = restore.remove_dust(pattern)

    assert np.abs(restored.astype(int) - pattern.astype(int)).mean() < 2


def test_the_eyes_of_a_face_are_kept():
    image = textured()
    face = restore.Box(300, 200, 120, 150)
    eyes = [(335, 255), (385, 255)]
    for x, y in eyes:
        cv2.circle(image, (x, y), 2, (25, 25, 25), -1)

    restored = restore.remove_dust(image, faces=[face])

    for x, y in eyes:
        assert restored[y, x].max() < 70  # still dark


# --- Scratches ----------------------------------------------------------------------------


def test_thin_scratches_go_and_a_real_edge_stays():
    clean = textured()
    clean[:, 600:620] = 230  # a real, wide, long edge (a window frame)
    scratched = clean.copy()
    cv2.line(scratched, (50, 40), (500, 520), (245, 245, 245), 1)
    cv2.line(scratched, (100, 500), (560, 80), (240, 240, 240), 2)

    restored = restore.remove_scratches(scratched)

    line = np.zeros(clean.shape[:2], np.uint8)
    cv2.line(line, (50, 40), (500, 520), 255, 1)
    cv2.line(line, (100, 500), (560, 80), 255, 2)
    on_line = line > 0
    error_before = np.abs(scratched.astype(int) - clean.astype(int))[on_line].mean()
    error_after = np.abs(restored.astype(int) - clean.astype(int))[on_line].mean()
    assert error_after < error_before / 3
    assert np.abs(restored[:, 600:620].astype(int) - clean[:, 600:620].astype(int)).mean() < 3


# --- Colour -------------------------------------------------------------------------------


def neutral_scene():
    """Greys of every lightness and a few coloured patches."""
    image = np.zeros((400, 600, 3), np.uint8)
    for i in range(12):
        image[:, i * 50 : (i + 1) * 50] = 30 + i * 18
    image[50:150, 50:200] = (40, 60, 180)
    image[250:350, 350:500] = (160, 120, 40)
    return image


def test_a_magenta_cast_goes_back_to_grey():
    scene = neutral_scene()
    cast = cv2.cvtColor(scene, cv2.COLOR_BGR2LAB).astype(np.int16)
    cast[..., 1] += 14  # magenta
    cast[..., 2] -= 4
    faded = cv2.cvtColor(cast.clip(0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR)
    greys = np.zeros(scene.shape[:2], bool)
    greys[160:240, :] = True  # only the grey bars there
    greys[:, 0:50] = greys[:, 550:] = False

    restored = restore.correct_color(faded)

    a_before, b_before = lab_ab_mean(faded, greys)
    a_after, b_after = lab_ab_mean(restored, greys)
    assert np.hypot(a_before, b_before) > 10
    assert np.hypot(a_after, b_after) < np.hypot(a_before, b_before) / 2.5


def test_a_warm_scene_is_not_fully_neutralized():
    """A sunset is warm for real: 70 % of the correction, so some warmth stays."""
    warm = np.zeros((300, 400, 3), np.uint8)
    warm[:] = (70, 140, 220)  # orange
    warm[100:200] = (90, 150, 200)
    lab = cv2.cvtColor(warm, cv2.COLOR_BGR2LAB).astype(np.float32)
    offset = restore.neutral_offset(lab.astype(np.uint8))

    restored = restore.correct_color(warm)

    _a, b = lab_ab_mean(restored)
    assert offset is not None
    assert b > 3  # still warm


def test_chroma_never_grows_more_than_the_limit(settings):
    settings.RESTORE_MAX_CHROMA_GAIN = 1.3
    dull = neutral_scene()
    dull = cv2.addWeighted(dull, 0.5, np.full_like(dull, 128), 0.5, 0)
    lab = cv2.cvtColor(dull, cv2.COLOR_BGR2LAB)

    boosted = restore.boost_chroma(lab)

    before = np.hypot(lab[..., 1].astype(np.float32) - 128, lab[..., 2].astype(np.float32) - 128)
    after = np.hypot(
        boosted[..., 1].astype(np.float32) - 128, boosted[..., 2].astype(np.float32) - 128
    )
    coloured = before > 4
    assert (after[coloured] <= before[coloured] * 1.3 + 1.5).all()


def test_the_restored_version_has_the_size_and_the_original_does_not_change():
    image, _points = specks(textured())
    original = image.copy()

    restored = restore.restore(image, {"grain": True, "sharpen": True})

    assert restored.shape == image.shape
    assert np.array_equal(image, original)


def test_options_are_validated():
    options = restore.options_from({"dust": False, "dust_strength": "huge", "grain": 1})
    assert options["dust"] is False and options["dust_strength"] == "medium"
    assert options["grain"] is True and options["scratches"] is True


# --- Detection ----------------------------------------------------------------------------


def colourful_scene():
    """A colour photo in good shape: neutral greys and plenty of saturated colours."""
    scene = neutral_scene()
    colours = [(40, 60, 190), (170, 110, 30), (40, 160, 60), (30, 170, 200), (150, 50, 140)]
    for i, colour in enumerate(colours):
        scene[:, 350 + i * 50 : 400 + i * 50] = colour
    return scene


def test_a_photo_with_a_cast_needs_restoring_and_a_neutral_one_does_not():
    scene = colourful_scene()
    cast = cv2.cvtColor(scene, cv2.COLOR_BGR2LAB).astype(np.int16)
    cast[..., 1] += 16
    faded = cv2.cvtColor(cast.clip(0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR)

    faded_result = color.classify(faded)
    neutral_result = color.classify(scene)

    assert color.needs_restore(Photo.ColorMode.COLOR, faded_result.metrics)
    assert not color.needs_restore(Photo.ColorMode.COLOR, neutral_result.metrics)
    assert faded_result.metrics["restore"]["cast"] > restore.CAST_MAX


def test_many_specks_need_restoring_in_any_photo():
    dirty, _points = specks(textured(), count=200)
    metrics = {"restore": restore.analyse(dirty)}
    assert metrics["restore"]["dust_per_mp"] > restore.DUST_MANY
    assert color.needs_restore(Photo.ColorMode.GRAYSCALE, metrics)


@pytest.mark.parametrize("metrics", [None, {}, {"restore": None}])
def test_without_metrics_nothing_is_marked(metrics):
    assert not color.needs_restore(Photo.ColorMode.COLOR, metrics)
