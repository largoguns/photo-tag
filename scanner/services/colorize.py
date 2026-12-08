"""Colorize a monochrome photo: a model guesses the colour, the photo keeps its detail.

The model only sees the lightness (the tint of a sepia is dropped first) and returns the
colour channels at low resolution; they are scaled up and joined to the original,
full-resolution lightness (docs/spec/colorize.md, 3.1 and 3.2). Optional retouches clean
the colour and keep skin natural (docs/spec/colorize-engines.md, «Retoques»).
"""

import ctypes
import gc
import hashlib
import math
from dataclasses import dataclass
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


@dataclass
class Box:
    """A face box of the photo, in pixels of the image being colorized."""

    x: int
    y: int
    w: int
    h: int


class Colorizer:
    """An engine: from the lightness of a photo, its colour channels."""

    name = ""
    label = ""  # shown to people choosing an engine
    heavy = False  # loaded per job and released, never beside a video (colorize-engines.md)
    hints = False  # takes colour hints (zhang2017)
    MODELS = ()  # files in COLORIZE_MODELS_DIR (REMOTE_MODELS_DIR for the big ones)
    REMOTE = False  # its model lives in the NAS folder of models (docs/spec/restore-ai.md)

    @classmethod
    def models_dir(cls):
        return Path(settings.REMOTE_MODELS_DIR if cls.REMOTE else settings.COLORIZE_MODELS_DIR)

    @classmethod
    def paths(cls):
        return [cls.models_dir() / name for name in cls.MODELS]

    @classmethod
    def available(cls):
        """Are the model files and dependencies there? Unavailable engines are not offered."""
        return bool(cls.MODELS) and all(path.is_file() for path in cls.paths())

    @classmethod
    def model_version(cls):
        """Changes with the model files: a new version is measured again."""
        return "-".join(_file_digest(str(path)) for path in cls.paths()) or "none"

    def predict_ab(self, lightness):
        """`lightness`: float32 H×W in 0–100 (full resolution). Returns float32 h×w×2 (a, b)
        at whatever resolution the model works; resizing and normalizing happen inside."""
        raise NotImplementedError

    def colorize_ab(self, lightness, faces=(), hints=()):
        """a and b at full resolution. Engines that use the faces or hints override it."""
        ab = np.asarray(self.predict_ab(lightness), np.float32)
        height, width = lightness.shape
        return cv2.resize(ab, (width, height), interpolation=cv2.INTER_CUBIC)


@lru_cache(maxsize=16)
def _file_digest(path):
    """sha256 (start) of a model file, once per process."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(1 << 22):
            digest.update(chunk)
    return digest.hexdigest()[:16]


class Zhang2016(Colorizer):
    """«Colorful Image Colorization» (Zhang, Isola and Efros, 2016): natural but somewhat
    muted colours. The authors' weights converted to ONNX (float16 weights, float32 maths)
    by scripts/agents/convert_zhang2016.py, with the interface of their Caffe model."""

    name = "zhang2016"
    label = _("Natural")  # a style, not the authors: users do not know them
    MODEL = "colorization_zhang2016.onnx"
    MODELS = (MODEL,)
    INPUT = 224

    @classmethod
    def path(cls):
        return Path(settings.COLORIZE_MODELS_DIR) / cls.MODEL

    def predict_ab(self, lightness):
        net = _network(str(self.path()))
        small = cv2.resize(lightness, (self.INPUT, self.INPUT), interpolation=cv2.INTER_AREA)
        net.setInput(cv2.dnn.blobFromImage(small - 50))  # the model wants L - 50
        return net.forward()[0].transpose(1, 2, 0)  # 56×56×2


@lru_cache(maxsize=3)
def _network(model_path):
    """Light models stay in memory between jobs (heavy ones do not: _load_heavy)."""
    return cv2.dnn.readNetFromONNX(model_path)


def _grey_rgb(lightness, size):
    """The lightness as a grey RGB image in 0–1 at size×size (DDColor and DeOldify)."""
    small = cv2.resize(lightness, (size, size), interpolation=cv2.INTER_AREA)
    zeros = np.zeros_like(small)
    grey = cv2.cvtColor(np.dstack([small, zeros, zeros]), cv2.COLOR_Lab2RGB)
    return np.ascontiguousarray(grey.transpose(2, 0, 1)[np.newaxis], np.float32)


def release_memory(drop_cached=False):
    """Give memory back to the system. With `drop_cached`, the light models kept between
    jobs go too: they hold about 2 GB, and with a heavy model on top the worker would go
    over its 4 GB limit and Docker would stop it (measured, colorize-engines.md)."""
    if drop_cached:
        _network.cache_clear()
    gc.collect()
    try:  # glibc keeps freed memory otherwise; elsewhere this is just skipped
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):
        pass


def _run_heavy(path, blob):
    """Load a heavy model for one prediction and let it go (colorize-engines.md, «Ejecución»):
    gigabytes are not kept between jobs, and the light models make room for it first."""
    release_memory(drop_cached=True)
    net = cv2.dnn.readNetFromONNX(str(path))
    try:
        net.setInput(blob)
        return net.forward()
    finally:
        del net
        release_memory()


class DDColor(Colorizer):
    """DDColor tiny (Kang et al., 2023): more vivid and realistic colours, a few seconds per
    photo. The authors' weights converted to mixed-precision ONNX (int8 and float16 weights,
    float32 maths) by scripts/agents/convert_ddcolor.py."""

    name = "ddcolor"
    label = _("Más vivo")
    MODEL = "colorization_ddcolor_tiny.onnx"
    MODELS = (MODEL,)
    INPUT = 512

    @classmethod
    def path(cls):
        return cls.models_dir() / cls.MODEL

    def predict_ab(self, lightness):
        """As ddcolor/pipeline.py: the lightness as a grey RGB image (0–1) at 512×512."""
        blob = _grey_rgb(lightness, self.INPUT)
        if self.heavy:
            return _run_heavy(self.path(), blob)[0].transpose(1, 2, 0)
        net = _network(str(self.path()))
        net.setInput(blob)
        return net.forward()[0].transpose(1, 2, 0)  # 512×512×2


class DDColorLarge(DDColor):
    """DDColor with the paper's large model (ConvNeXt-L): richer colours, much slower. Off
    unless listed in COLORIZE_ENGINES; its model comes from the models Release."""

    name = "ddcolor_large"
    label = _("Más vivo · alta calidad")
    heavy = True
    REMOTE = True
    MODEL = "colorization_ddcolor_large.onnx"
    MODELS = (MODEL,)


class Zhang2017(Colorizer):
    """«Real-Time User-Guided Image Colorization» (Zhang et al., SIGGRAPH 2017): automatic
    like zhang2016, and it follows colour hints (points with the colour they must have).
    The authors' weights converted to ONNX by scripts/agents/convert_zhang2017.py."""

    name = "zhang2017"
    label = _("Guiado")
    hints = True
    MODEL = "colorization_zhang2017.onnx"
    MODELS = (MODEL,)
    INPUT = 256
    HINT_RADIUS = 2  # a small disc at the model's resolution, as in the paper

    def predict_ab(self, lightness, hints=()):
        size = self.INPUT
        small = cv2.resize(lightness, (size, size), interpolation=cv2.INTER_AREA)
        ab = np.zeros((2, size, size), np.float32)
        mask = np.zeros((size, size), np.float32)
        for hint in list(hints)[:MAX_HINTS]:
            centre = (int(round(hint["x"] * (size - 1))), int(round(hint["y"] * (size - 1))))
            disc = np.zeros((size, size), np.uint8)
            cv2.circle(disc, centre, self.HINT_RADIUS, 1, -1)
            ab[0][disc > 0], ab[1][disc > 0] = float(hint["a"]), float(hint["b"])
            mask[disc > 0] = 1  # 1 where there is a hint, 0 elsewhere (checked: ±0.5 fails)
        net = _network(str(Path(settings.COLORIZE_MODELS_DIR) / self.MODEL))
        net.setInput(small[np.newaxis, np.newaxis].astype(np.float32), "l")
        net.setInput(ab[np.newaxis], "ab")
        net.setInput(mask[np.newaxis, np.newaxis], "mask")
        return net.forward()[0].transpose(1, 2, 0)  # 256×256×2

    def colorize_ab(self, lightness, faces=(), hints=()):
        ab = self.predict_ab(lightness, hints)
        height, width = lightness.shape
        return cv2.resize(ab, (width, height), interpolation=cv2.INTER_CUBIC)


class DeOldify(Colorizer):
    """DeOldify «stable» (Jason Antic): made for old photos and portraits, good skin tones.
    It gives an RGB image; only its a and b are kept. Heavy: its model comes from the
    models Release (scripts/agents/convert_deoldify.py)."""

    name = "deoldify"
    label = _("Fotos antiguas")
    heavy = True
    REMOTE = True
    MODEL = "colorization_deoldify.onnx"
    MODELS = (MODEL,)

    def predict_ab(self, lightness):
        size = 16 * max(8, int(settings.COLORIZE_DEOLDIFY_RENDER_FACTOR))
        model = self.models_dir() / self.MODEL
        rgb = _run_heavy(model, _grey_rgb(lightness, size))
        rgb = np.clip(rgb[0].transpose(1, 2, 0), 0, 1).astype(np.float32)
        return cv2.cvtColor(rgb, cv2.COLOR_RGB2Lab)[..., 1:]


class Blend(Colorizer):
    """«Equilibrado»: zhang2016 and ddcolor averaged (COLORIZE_BLEND_WEIGHT of ddcolor), and
    inside the faces only zhang2016, which is more careful with skin. No model of its own."""

    name = "blend"
    label = _("Equilibrado")
    PARTS = (Zhang2016, DDColor)

    @classmethod
    def paths(cls):
        return [path for part in cls.PARTS for path in part.paths()]

    @classmethod
    def available(cls):
        return all(part.available() for part in cls.PARTS)

    def colorize_ab(self, lightness, faces=(), hints=()):
        careful_engine, vivid_engine = self.PARTS
        careful = careful_engine().colorize_ab(lightness)
        vivid = vivid_engine().colorize_ab(lightness)
        weight = float(settings.COLORIZE_BLEND_WEIGHT)
        mixed = careful * (1 - weight) + vivid * weight
        if not faces:
            return mixed
        inside = face_mask(lightness.shape, faces, ellipse=False)[..., np.newaxis]
        return mixed * (1 - inside) + careful * inside


MAX_HINTS = 30
ENGINES = {
    engine.name: engine for engine in (Zhang2016, DDColor, Zhang2017, DeOldify, Blend, DDColorLarge)
}


def engine_choices(names):
    """[(name, label)] for a form, from engine names."""
    return [(name, str(ENGINES[name].label or name)) for name in names if name in ENGINES]


def engine_label(name):
    if name == "gemini":  # the paid AI engine (docs/spec/ai-editing-gemini.md)
        return str(_("IA de Google"))
    if name == "external":  # made outside PhotoTag (docs/spec/external-versions.md)
        return str(_("Hecha fuera"))
    engine = ENGINES.get(name)
    return str(engine.label) if engine is not None and engine.label else name


def configured():
    """COLORIZE_ENGINES: the engines that may be offered (docs/spec/colorize-engines.md)."""
    names = dict.fromkeys([settings.COLORIZE_ENGINE, *settings.COLORIZE_ENGINES])  # default first
    return [name for name in names if name in ENGINES]


def available_engines():
    """Names of the configured engines that can run here, the default one first."""
    names = [name for name in configured() if ENGINES[name].available()]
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


def colorize_lab(image, engine, saturation=1.0, *, faces=(), hints=(), clean=False, skin=False):
    """Lab (float32: L 0–100, a and b) of the colorized BGR `image`, same size, its L intact.

    `faces` are Box in pixels of `image`; `hints` dicts with x, y (0–1), a and b. The
    retouches: `clean` (guided filter of a and b on the lightness) and `skin` (natural skin
    inside the faces)."""
    _check_saturation(saturation)
    if image.ndim == 2:
        image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    lab = cv2.cvtColor(image.astype(np.float32) / 255, cv2.COLOR_BGR2Lab)
    lightness = lab[..., 0]  # without the tint: a sepia's brown never reaches the model
    if hasattr(engine, "colorize_ab"):
        ab = engine.colorize_ab(lightness, faces=faces, hints=hints)
    else:
        ab = np.asarray(engine.predict_ab(lightness), np.float32)
        ab = cv2.resize(ab, lightness.shape[::-1], interpolation=cv2.INTER_CUBIC)
    ab = np.asarray(ab, np.float32) * saturation
    if clean:
        ab = clean_color(lightness, ab)
    if skin and faces:
        ab = natural_skin(ab, faces)
    return np.dstack([lightness, ab])


def colorize(image, engine, saturation=1.0, **retouch):
    """The colorized photo as a BGR uint8 image of the same size."""
    bgr = cv2.cvtColor(colorize_lab(image, engine, saturation, **retouch), cv2.COLOR_Lab2BGR)
    return (np.clip(bgr, 0, 1) * 255).round().astype(np.uint8)


# ---------------------------------------------------------------------------
# Retouches (docs/spec/colorize-engines.md, «Retoques para todos los motores»)
# ---------------------------------------------------------------------------

# Of the shorter side, at least GUIDED_MIN_RADIUS: about the size of one cell of the model's
# colour (56 to 512 px across the photo), the width colour spills over an edge.
GUIDED_RADIUS_FRACTION = 1 / 60
GUIDED_MIN_RADIUS = 4
GUIDED_EPS = 1e-3  # regularization, with the guide in 0–1
SKIN_HUE = (25.0, 70.0)  # degrees of atan2(b, a) of natural skin in Lab
SKIN_CHROMA = (8.0, 35.0)
SKIN_MIX = 0.6
FACE_FEATHER = 0.15  # of the face size


def guided_filter(guide, source, radius, eps=GUIDED_EPS):
    """He et al.'s guided filter with box filters (no opencv-contrib): `source` follows the
    edges of `guide` (both float32 H×W)."""
    size = (2 * radius + 1, 2 * radius + 1)

    def box(x):
        return cv2.boxFilter(x, cv2.CV_32F, size, borderType=cv2.BORDER_REFLECT)

    mean_i, mean_p = box(guide), box(source)
    cov = box(guide * source) - mean_i * mean_p
    var = box(guide * guide) - mean_i * mean_i
    a = cov / (var + eps)
    b = mean_p - a * mean_i
    return box(a) * guide + box(b)


def clean_color(lightness, ab):
    """«Colores más limpios»: a and b smoothed along the lightness's edges, so colour does
    not spill over them and blotches go."""
    radius = max(GUIDED_MIN_RADIUS, int(min(lightness.shape) * GUIDED_RADIUS_FRACTION))
    guide = (lightness / 100).astype(np.float32)
    return np.dstack(
        [guided_filter(guide, np.ascontiguousarray(ab[..., i]), radius) for i in (0, 1)]
    ).astype(np.float32)


def face_mask(shape, faces, ellipse=True):
    """0–1 mask of the faces (ellipses inscribed in their boxes, or the boxes), feathered."""
    mask = np.zeros(shape[:2], np.float32)
    feather = 1
    for face in faces:
        if ellipse:
            centre = (int(face.x + face.w / 2), int(face.y + face.h / 2))
            cv2.ellipse(mask, centre, (max(1, face.w // 2), max(1, face.h // 2)), 0, 0, 360, 1, -1)
        else:
            cv2.rectangle(mask, (face.x, face.y), (face.x + face.w, face.y + face.h), 1, -1)
        feather = max(feather, int(min(face.w, face.h) * FACE_FEATHER))
    if faces:
        mask = cv2.GaussianBlur(mask, (0, 0), feather)
        mask[mask < 0.01] = 0  # nothing at all changes away from the faces
    return mask


def natural_skin(ab, faces):
    """«Tono de piel natural»: inside the faces, the hue and chroma are brought into a range
    of natural skin and mixed at SKIN_MIX with the model's colour. Nothing else changes."""
    a, b = ab[..., 0], ab[..., 1]
    hue = np.degrees(np.arctan2(b, a))
    chroma = np.hypot(a, b)
    hue = np.clip(hue, *SKIN_HUE)
    chroma = np.clip(chroma, *SKIN_CHROMA)
    skin = np.dstack([chroma * np.cos(np.radians(hue)), chroma * np.sin(np.radians(hue))])
    inside = face_mask(ab.shape, faces)[..., np.newaxis] * SKIN_MIX
    return (ab * (1 - inside) + skin.astype(np.float32) * inside).astype(np.float32)


def hint_from_hex(x, y, color):
    """A colour hint from a tap: position (0–1) and an #rrggbb colour, as Lab a and b."""
    color = color.lstrip("#")
    rgb = np.float32([[[int(color[i : i + 2], 16) / 255 for i in (0, 2, 4)]]])
    _l, a, b = cv2.cvtColor(rgb, cv2.COLOR_RGB2Lab)[0, 0]
    return {
        "x": round(min(1.0, max(0.0, float(x))), 4),
        "y": round(min(1.0, max(0.0, float(y))), 4),
        "a": round(float(a), 2),
        "b": round(float(b), 2),
        "color": f"#{color.lower()}",
    }


def math_ok(value):
    return isinstance(value, int | float) and math.isfinite(value)


def encode_jpeg(image):
    ok, buffer = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
    if not ok:
        raise OSError("Could not encode the colorized photo")
    return buffer.tobytes()
