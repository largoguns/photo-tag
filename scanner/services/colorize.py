"""Colorize a monochrome photo: a model guesses the colour, the photo keeps its detail.

The model only sees the lightness (the tint of a sepia is dropped first) and returns the
colour channels at low resolution; they are scaled up and joined to the original,
full-resolution lightness (docs/spec/colorize.md, 3.1 and 3.2).
"""

from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from django.conf import settings
from django.utils.translation import gettext_lazy as _

SATURATION_MIN, SATURATION_MAX = 0.5, 1.5
JPEG_QUALITY = 92


class EngineUnavailable(Exception):
    pass


class Colorizer:
    """An engine: from the lightness of a photo, its colour channels."""

    name = ""
    label = ""  # shown to people choosing an engine

    @classmethod
    def available(cls):
        """Are the model files and dependencies there? Unavailable engines are not offered."""
        raise NotImplementedError

    def predict_ab(self, lightness):
        """`lightness`: float32 H×W in 0–100 (full resolution). Returns float32 h×w×2 (a, b)
        at whatever resolution the model works; resizing and normalizing happen inside."""
        raise NotImplementedError


class Zhang2016(Colorizer):
    """«Colorful Image Colorization» (Zhang, Isola and Efros, 2016): natural but somewhat
    muted colours. The authors' weights converted to ONNX (float16 weights, float32 maths)
    by scripts/agents/convert_zhang2016.py, with the interface of their Caffe model."""

    name = "zhang2016"
    label = _("Natural")  # a style, not the authors: users do not know them
    MODEL = "colorization_zhang2016.onnx"
    INPUT = 224

    @classmethod
    def path(cls):
        return Path(settings.COLORIZE_MODELS_DIR) / cls.MODEL

    @classmethod
    def available(cls):
        return cls.path().is_file()

    def predict_ab(self, lightness):
        net = _network(str(self.path()))
        small = cv2.resize(lightness, (self.INPUT, self.INPUT), interpolation=cv2.INTER_AREA)
        net.setInput(cv2.dnn.blobFromImage(small - 50))  # the model wants L - 50
        return net.forward()[0].transpose(1, 2, 0)  # 56×56×2


@lru_cache(maxsize=2)
def _network(model_path):
    return cv2.dnn.readNetFromONNX(model_path)


class DDColor(Colorizer):
    """DDColor tiny (Kang et al., 2023): more vivid and realistic colours, a few seconds per
    photo. The authors' weights converted to mixed-precision ONNX (int8 and float16 weights,
    float32 maths) by scripts/agents/convert_ddcolor.py."""

    name = "ddcolor"
    label = _("Más vivo")
    MODEL = "colorization_ddcolor_tiny.onnx"
    INPUT = 512

    @classmethod
    def path(cls):
        return Path(settings.COLORIZE_MODELS_DIR) / cls.MODEL

    @classmethod
    def available(cls):
        return cls.path().is_file()

    def predict_ab(self, lightness):
        """As ddcolor/pipeline.py: the lightness as a grey RGB image (0–1) at 512×512."""
        small = cv2.resize(lightness, (self.INPUT, self.INPUT), interpolation=cv2.INTER_AREA)
        zeros = np.zeros_like(small)
        grey = cv2.cvtColor(np.dstack([small, zeros, zeros]), cv2.COLOR_Lab2RGB)
        net = _network(str(self.path()))
        net.setInput(np.ascontiguousarray(grey.transpose(2, 0, 1)[np.newaxis], np.float32))
        return net.forward()[0].transpose(1, 2, 0)  # 512×512×2


ENGINES = {engine.name: engine for engine in (Zhang2016, DDColor)}


def engine_choices(names):
    """[(name, label)] for a form, from engine names."""
    return [(name, str(ENGINES[name].label or name)) for name in names if name in ENGINES]


def engine_label(name):
    engine = ENGINES.get(name)
    return str(engine.label) if engine is not None and engine.label else name


def available_engines():
    """Names of the engines that can run here, the default one first."""
    names = [name for name, engine in ENGINES.items() if engine.available()]
    default = settings.COLORIZE_ENGINE
    return sorted(names, key=lambda name: name != default)


def get_engine(name=None):
    name = name or settings.COLORIZE_ENGINE
    engine = ENGINES.get(name)
    if engine is None or not engine.available():
        raise EngineUnavailable(name)
    return engine()


def _check_saturation(saturation):
    if not SATURATION_MIN <= saturation <= SATURATION_MAX:
        raise ValueError(f"saturation must be within {SATURATION_MIN}–{SATURATION_MAX}")


def colorize_lab(image, engine, saturation=1.0):
    """Lab (float32: L 0–100, a and b) of the colorized BGR `image`, same size, its L intact."""
    _check_saturation(saturation)
    if image.ndim == 2:
        image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    lab = cv2.cvtColor(image.astype(np.float32) / 255, cv2.COLOR_BGR2Lab)
    lightness = lab[..., 0]  # without the tint: a sepia's brown never reaches the model
    ab = np.asarray(engine.predict_ab(lightness), np.float32)
    height, width = lightness.shape
    ab = cv2.resize(ab, (width, height), interpolation=cv2.INTER_CUBIC) * saturation
    return np.dstack([lightness, ab])


def colorize(image, engine, saturation=1.0):
    """The colorized photo as a BGR uint8 image of the same size."""
    bgr = cv2.cvtColor(colorize_lab(image, engine, saturation), cv2.COLOR_Lab2BGR)
    return (np.clip(bgr, 0, 1) * 255).round().astype(np.uint8)


def encode_jpeg(image):
    ok, buffer = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
    if not ok:
        raise OSError("Could not encode the colorized photo")
    return buffer.tobytes()
