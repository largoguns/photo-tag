"""More colorize engines and the retouches (docs/spec/colorize-engines.md, «Tests»)."""

import cv2
import numpy as np
import pytest

from scanner.services import colorize
from tests.scanner.test_color import gray, picture
from tests.scanner.test_colorize import ConstantEngine


def lab_of(image):
    return cv2.cvtColor(image.astype(np.float32) / 255, cv2.COLOR_BGR2Lab)


# --- Retouches ----------------------------------------------------------------------------


def test_the_guided_filter_leaves_a_uniform_colour_alone():
    lightness = np.full((120, 160), 55, np.float32)
    ab = np.dstack([np.full_like(lightness, 20), np.full_like(lightness, -12)])

    cleaned = colorize.clean_color(lightness, ab)

    assert np.abs(cleaned - ab).max() < 1e-3


def test_the_guided_filter_keeps_colour_inside_its_edges():
    """A dark object on a light background: the model's colour spills a few pixels over the
    edge; following the lightness, the filter pulls it back."""
    lightness = np.full((600, 600), 80, np.float32)
    lightness[:, 300:] = 30  # the edge at x = 300
    ab = np.zeros((600, 600, 2), np.float32)
    ab[:, 292:, 0] = 40  # red that starts 8 px too early (the spill)

    cleaned = colorize.clean_color(lightness, ab)

    spill_before = np.abs(ab[:, 292:300, 0]).mean()
    spill_after = np.abs(cleaned[:, 292:300, 0]).mean()
    assert spill_after < spill_before * 0.7
    assert cleaned[:, 330:, 0].mean() > 35  # the object keeps its colour


def test_natural_skin_changes_only_the_faces():
    ab = np.zeros((200, 300, 2), np.float32)
    ab[..., 0], ab[..., 1] = -30, 5  # greenish everywhere
    face = colorize.Box(100, 50, 80, 100)

    fixed = colorize.natural_skin(ab, [face])

    assert np.array_equal(fixed[:, :60], ab[:, :60]) and np.array_equal(fixed[:, 240:], ab[:, 240:])
    centre = fixed[100, 140]
    hue = np.degrees(np.arctan2(centre[1], centre[0]))
    assert hue < 120  # moved towards skin, mixed at 60 %
    assert np.hypot(*(centre - ab[100, 140])) > 10


def test_skin_already_natural_is_left_alone():
    ab = np.zeros((100, 100, 2), np.float32)
    ab[..., 0], ab[..., 1] = 18, 20  # a natural skin tone
    fixed = colorize.natural_skin(ab, [colorize.Box(20, 20, 60, 60)])
    assert np.abs(fixed - ab).max() < 1e-3


def test_retouches_keep_the_lightness():
    image = gray(picture(size=(300, 400)))
    lab = colorize.colorize_lab(
        image, ConstantEngine(), faces=[colorize.Box(50, 50, 80, 100)], clean=True, skin=True
    )
    assert np.abs(lab[..., 0] - lab_of(image)[..., 0]).max() < 1e-3


# --- Blend --------------------------------------------------------------------------------


class Careful(ConstantEngine):
    def __init__(self):
        super().__init__(a=10.0, b=10.0)


class Vivid(ConstantEngine):
    def __init__(self):
        super().__init__(a=50.0, b=-30.0)


def test_blend_mixes_outside_the_faces_and_keeps_the_careful_one_inside(settings, monkeypatch):
    monkeypatch.setattr(colorize.Blend, "PARTS", (Careful, Vivid))
    settings.COLORIZE_BLEND_WEIGHT = 0.5
    lightness = np.full((300, 400), 50, np.float32)
    face = colorize.Box(150, 100, 100, 120)

    ab = colorize.Blend().colorize_ab(lightness, faces=[face])

    assert np.allclose(ab[10, 10], [30, -10], atol=0.5)  # the average
    assert np.allclose(ab[160, 200], [10, 10], atol=0.5)  # zhang2016 inside the face
    row = ab[160, 100:260, 0]  # no jump at the edge of the face: a soft transition
    assert np.abs(np.diff(row)).max() < 5


def test_blend_needs_both_engines(monkeypatch):
    class Missing(ConstantEngine):
        @classmethod
        def available(cls):
            return False

    monkeypatch.setattr(colorize.Blend, "PARTS", (Careful, Missing))
    assert not colorize.Blend.available()


# --- Hints --------------------------------------------------------------------------------


def test_a_hint_from_a_tap():
    hint = colorize.hint_from_hex(0.25, 1.4, "#1565C0")
    assert hint["x"] == 0.25 and hint["y"] == 1.0 and hint["color"] == "#1565c0"
    assert hint["b"] < -30  # blue


# --- The real models (slow; skipped when the model file is missing) ----------------------


def real(engine):
    return pytest.mark.skipif(not engine.available(), reason=f"{engine.MODELS[0]} missing")


def scene():
    """A light background and a darker uniform «dress»."""
    image = np.full((300, 400, 3), 190, np.uint8)
    cv2.rectangle(image, (120, 80), (260, 260), (70, 70, 70), -1)
    return image


@pytest.mark.slow
@real(colorize.Zhang2017)
@pytest.mark.image
def test_guided_paints_the_dress_blue_and_works_without_hints():
    blue = colorize.hint_from_hex(190 / 400, 170 / 300, "#1565c0")
    engine = colorize.Zhang2017()

    guided = colorize.colorize_lab(scene(), engine, hints=[blue])
    automatic = colorize.colorize_lab(scene(), engine)

    dress = guided[100:240, 140:240]
    assert dress[..., 2].mean() < -15  # b < 0: blue
    assert automatic[100:240, 140:240, 2].mean() > dress[..., 2].mean() + 10
    assert guided.shape == (300, 400, 3)
    assert np.abs(guided[..., 0] - lab_of(scene())[..., 0]).max() < 1e-3


@pytest.mark.slow
@pytest.mark.parametrize("engine", [colorize.DeOldify, colorize.DDColorLarge])
def test_the_heavy_engines_give_colour_with_the_original_lightness(engine):
    if not engine.available():
        pytest.skip(f"{engine.MODELS[0]} missing")
    image = gray(picture(size=(240, 320)))

    lab = colorize.colorize_lab(image, engine())

    assert lab.shape == (240, 320, 3)
    assert np.abs(lab[..., 0] - lab_of(image)[..., 0]).max() < 1e-3
    assert np.hypot(lab[..., 1], lab[..., 2]).mean() > 2  # some colour
