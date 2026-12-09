"""Colorizing: the engine guesses a and b, the photo keeps its own lightness (spec 3.2)."""

import cv2
import numpy as np
import pytest

from scanner.services import color, colorize
from tests.scanner.test_color import gray, picture, tint


class ConstantEngine(colorize.Colorizer):
    """Same a and b everywhere, at a low resolution of its own."""

    name = "constant"

    def __init__(self, a=20.0, b=-10.0, size=(56, 40)):
        self.a, self.b, self.size = a, b, size
        self.seen = None

    @classmethod
    def available(cls):
        return True

    def predict_ab(self, lightness):
        self.seen = lightness
        ab = np.empty((self.size[1], self.size[0], 2), np.float32)
        ab[..., 0], ab[..., 1] = self.a, self.b
        return ab


class LightnessEngine(colorize.Colorizer):
    """Deterministic and driven only by the lightness (like a real model)."""

    name = "lightness"

    @classmethod
    def available(cls):
        return True

    def predict_ab(self, lightness):
        small = cv2.resize(lightness, (56, 56), interpolation=cv2.INTER_AREA)
        return np.dstack([small * 0.4 - 20, 30 - small * 0.5]).astype(np.float32)


def lab_of(image):
    return cv2.cvtColor(image.astype(np.float32) / 255, cv2.COLOR_BGR2Lab)


def chroma(image):
    lab = lab_of(image)
    return float(np.hypot(lab[..., 1], lab[..., 2]).mean())


def test_the_original_lightness_is_kept_exactly_at_full_resolution():
    image = gray(picture(size=(613, 901)))  # odd sizes, not square
    engine = ConstantEngine()

    lab = colorize.colorize_lab(image, engine)

    assert lab.shape == (613, 901, 3)
    assert np.array_equal(lab[..., 0], lab_of(image)[..., 0])
    assert engine.seen.shape == (613, 901)  # the engine gets the full lightness
    assert np.allclose(lab[..., 1], 20, atol=1e-3) and np.allclose(lab[..., 2], -10, atol=1e-3)


def test_the_colorized_photo_has_the_size_and_lightness_of_the_original():
    image = gray(picture(size=(613, 901)))

    result = colorize.colorize(image, ConstantEngine())

    assert result.shape == image.shape and result.dtype == np.uint8
    difference = np.abs(lab_of(result)[..., 0] - lab_of(image)[..., 0])
    assert np.percentile(difference, 99) <= 1  # only 8-bit rounding (and rare clipping)
    assert chroma(result) > 15


def test_single_channel_images_are_accepted():
    image = cv2.cvtColor(picture(), cv2.COLOR_BGR2GRAY)

    assert colorize.colorize(image, ConstantEngine()).shape == (*image.shape, 3)


def test_the_tint_is_removed_before_colorizing():
    base = gray(picture(size=(240, 320)))
    sepia = tint(base, 8, 20)
    engine = LightnessEngine()

    from_gray = colorize.colorize(base, engine).astype(int)
    from_sepia = colorize.colorize(sepia, engine).astype(int)

    # The inputs are far apart; the results only by the 8-bit rounding of making the sepia:
    # its brown never reaches the result.
    assert np.abs(base.astype(int) - sepia.astype(int)).mean() > 15
    assert np.abs(from_gray - from_sepia).max() <= 6
    assert np.abs(from_gray - from_sepia).mean() < 0.5


def test_saturation_scales_the_colour():
    image = gray(picture())
    engine = ConstantEngine()

    muted = colorize.colorize_lab(image, engine, saturation=0.5)
    vivid = colorize.colorize_lab(image, engine, saturation=1.5)

    assert np.allclose(muted[..., 1], 10, atol=1e-3)
    assert np.allclose(vivid[..., 1], 30, atol=1e-3)


@pytest.mark.parametrize("saturation", [0.49, 1.51, 0, 3])
def test_saturation_out_of_range_is_refused(saturation):
    with pytest.raises(ValueError):
        colorize.colorize(gray(picture()), ConstantEngine(), saturation=saturation)


def test_the_result_is_encoded_as_jpeg():
    result = colorize.colorize(gray(picture()), ConstantEngine())

    data = colorize.encode_jpeg(result)

    assert data[:3] == b"\xff\xd8\xff"
    decoded = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    assert decoded.shape == result.shape


# --- Engines --------------------------------------------------------------------------


def test_engines_without_their_model_are_not_offered(settings, tmp_path):
    settings.COLORIZE_MODELS_DIR = settings.REMOTE_MODELS_DIR = tmp_path

    assert colorize.available_engines() == []
    with pytest.raises(colorize.EngineUnavailable):
        colorize.get_engine()


def test_unknown_engines_are_unavailable():
    with pytest.raises(colorize.EngineUnavailable):
        colorize.get_engine("scribbles")


def test_the_default_engine_comes_first(settings, monkeypatch):
    monkeypatch.setattr(colorize, "ENGINES", {"a": ConstantEngine, "b": LightnessEngine})
    settings.COLORIZE_ENGINE = "b"
    settings.COLORIZE_ENGINES = ["a"]  # the default one is always configured

    assert colorize.available_engines() == ["b", "a"]
    settings.COLORIZE_ENGINES = []
    assert colorize.available_engines() == ["b"]  # «a» is there but not configured
    assert isinstance(colorize.get_engine(), LightnessEngine)
    assert isinstance(colorize.get_engine("a"), ConstantEngine)


# --- The real model -------------------------------------------------------------------

needs_model = pytest.mark.skipif(
    not colorize.Zhang2016.available(), reason="models/colorization_zhang2016.onnx missing"
)


@pytest.mark.slow
@needs_model
def test_zhang2016_colorizes_a_black_and_white_photo():
    image = gray(picture(size=(480, 640)))

    result = colorize.colorize(image, colorize.get_engine("zhang2016"))

    assert result.shape == image.shape
    assert chroma(image) < 1 and chroma(result) > 5
    assert color.classify(result).mode != color.classify(image).mode
    difference = np.abs(lab_of(result)[..., 0] - lab_of(image)[..., 0])
    assert np.percentile(difference, 99) <= 1


@pytest.mark.slow
@needs_model
@pytest.mark.image
def test_zhang2016_gives_the_same_colours_to_a_sepia_and_its_grey_version():
    base = gray(picture(size=(240, 320)))
    engine = colorize.get_engine("zhang2016")

    from_gray = colorize.colorize(base, engine).astype(int)
    from_sepia = colorize.colorize(tint(base, 8, 20), engine).astype(int)

    assert np.abs(from_gray - from_sepia).mean() < 1


# --- DDColor -----------------------------------------------------------------------------


class RecordingNet:
    """Stands in for the DDColor network: keeps the input, answers constant a and b."""

    def __init__(self):
        self.blob = None

    def setInput(self, blob):  # noqa: N802 (OpenCV's name)
        self.blob = blob

    def forward(self):
        out = np.zeros((1, 2, 512, 512), np.float32)
        out[0, 0], out[0, 1] = 12, -7
        return out


def test_ddcolor_is_unavailable_without_its_model(settings, tmp_path):
    settings.COLORIZE_MODELS_DIR = tmp_path

    assert not colorize.DDColor.available()
    assert "ddcolor" not in colorize.available_engines()


def test_ddcolor_gets_the_lightness_as_a_grey_rgb_image(monkeypatch):
    net = RecordingNet()
    monkeypatch.setattr(colorize, "_network", lambda path: net)
    image = tint(picture(size=(300, 400)), 8, 20)  # sepia: the tint must not reach the model

    lab = colorize.colorize_lab(image, colorize.DDColor())

    assert net.blob.shape == (1, 3, 512, 512) and net.blob.dtype == np.float32
    red, green, blue = net.blob[0]
    assert np.abs(red - green).max() < 0.01 and np.abs(green - blue).max() < 0.01
    expected = cv2.resize(lab_of(image)[..., 0], (512, 512), interpolation=cv2.INTER_AREA)
    seen = cv2.cvtColor(net.blob[0].transpose(1, 2, 0), cv2.COLOR_RGB2Lab)[..., 0]
    assert np.abs(seen - expected).max() < 0.5
    assert lab.shape == (300, 400, 3)
    assert np.allclose(lab[..., 1], 12, atol=1e-3) and np.allclose(lab[..., 2], -7, atol=1e-3)


def test_engines_have_readable_labels():
    assert colorize.engine_choices(["zhang2016", "ddcolor", "nope"]) == [
        ("zhang2016", "Natural"),
        ("ddcolor", "Más vivo"),
    ]
    assert colorize.engine_label("nope") == "nope"


needs_ddcolor = pytest.mark.skipif(
    not colorize.DDColor.available(), reason="models/colorization_ddcolor_tiny.onnx missing"
)


@pytest.mark.slow
@needs_ddcolor
@pytest.mark.image
def test_ddcolor_colorizes_a_black_and_white_photo():
    image = gray(picture(size=(480, 640)))

    result = colorize.colorize(image, colorize.get_engine("ddcolor"))

    assert result.shape == image.shape
    assert chroma(image) < 1 and chroma(result) > 5
    # Its vivid colours fall out of the sRGB gamut more often: clipping moves L a little.
    difference = np.abs(lab_of(result)[..., 0] - lab_of(image)[..., 0])
    assert difference.mean() < 0.5 and np.percentile(difference, 99) <= 2


@pytest.mark.slow
@needs_ddcolor
@pytest.mark.image
def test_ddcolor_gives_the_same_colours_to_a_sepia_and_its_grey_version():
    base = gray(picture(size=(240, 320)))
    engine = colorize.get_engine("ddcolor")

    sepia = tint(base, 8, 20)
    from_gray = colorize.colorize(base, engine).astype(int)
    from_sepia = colorize.colorize(sepia, engine).astype(int)

    # DDColor reacts to the ±1 of L left by the 8-bit rounding of making the sepia, but the
    # results stay far closer than the inputs: the brown never reaches the model.
    inputs = np.abs(base.astype(int) - sepia.astype(int)).mean()
    assert np.abs(from_gray - from_sepia).mean() < min(4, inputs / 4)
