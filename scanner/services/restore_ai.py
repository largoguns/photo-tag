"""Restoring with AI (docs/spec/restore-ai.md): LaMa fills the damage the classic detection
marks, Real-ESRGAN takes the grain away and gives detail back, CodeFormer (or GFPGAN)
rebuilds small, blurred faces. Local ONNX models on the NAS CPU, in the worker only.

The models invent plausible detail, not necessarily real: the result is a variant of the
photo, never the original, and faces, embeddings and suggestions keep using the original.
Each model is loaded when its step starts and released when it ends: the worker has 4 GB.

Every step takes the model as a function, so the tests run with stand-ins (identity or a
constant) and the image maths is checked without the real models.
"""

import logging
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from django.conf import settings

from scanner.services import restore

logger = logging.getLogger("scanner")

# --- Models -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Model:
    """An ONNX of the NAS folder of models (models/remote.json, models/NOTICE.md).

    runtime: «opencv» (cv2.dnn) or «onnxruntime», for what OpenCV cannot run well: Real-
    ESRGAN does not load in cv2.dnn (Resize layer) and LaMa takes 7× longer there.
    """

    step: str
    file: str
    runtime: str

    @property
    def path(self):
        return Path(settings.REMOTE_MODELS_DIR) / self.file

    def available(self):
        if self.runtime == "onnxruntime" and not _has_onnxruntime():
            return False
        return self.path.is_file()

    def version(self):
        """Short sha256 of the file: a new version is measured again. Remembered while the
        file does not change (hashing 377 MB on every page would be slow)."""
        stat = self.path.stat()
        key = (str(self.path), stat.st_size, stat.st_mtime_ns)
        if key not in _VERSIONS:
            import hashlib

            digest = hashlib.sha256()
            with self.path.open("rb") as handle:
                while chunk := handle.read(1 << 20):
                    digest.update(chunk)
            _VERSIONS[key] = digest.hexdigest()[:12]
        return _VERSIONS[key]


_VERSIONS = {}


LAMA = Model("damage", "restore_lama.onnx", "onnxruntime")
ESRGAN = Model("detail", "restore_real_esrgan_x2.onnx", "onnxruntime")
CODEFORMER = Model("faces", "restore_codeformer.onnx", "opencv")
GFPGAN = Model("faces", "restore_gfpgan_1.4.onnx", "opencv")
FACE_ENGINES = {"codeformer": CODEFORMER, "gfpgan": GFPGAN}
STEPS = ("damage", "detail", "faces")


def model_for(step):
    if step == "damage":
        return LAMA
    if step == "detail":
        return ESRGAN
    return FACE_ENGINES.get(settings.RESTORE_AI_FACE_ENGINE, CODEFORMER)


def _has_onnxruntime():
    try:
        import onnxruntime  # noqa: F401
    except ImportError:
        return False
    return True


class Runner:
    """One loaded model: run(feeds) → first output."""

    def __init__(self, model):
        self.model = model
        threads = max(1, int(settings.COLORIZE_THREADS))
        if model.runtime == "onnxruntime":
            import onnxruntime

            options = onnxruntime.SessionOptions()
            options.intra_op_num_threads = threads
            options.inter_op_num_threads = 1
            self.session = onnxruntime.InferenceSession(
                str(model.path), options, providers=["CPUExecutionProvider"]
            )
            self.net = None
        else:
            cv2.setNumThreads(threads)
            self.net = cv2.dnn.readNetFromONNX(str(model.path))
            self.session = None

    def run(self, feeds):
        if self.session is not None:
            return self.session.run(None, feeds)[0]
        for name, value in feeds.items():
            self.net.setInput(value, name)
        return self.net.forward()


@contextmanager
def loaded(model):
    """The model only while its step runs; memory given back afterwards (malloc_trim)."""
    from scanner.services.colorize import release_memory

    release_memory(drop_cached=True)
    runner = Runner(model)
    try:
        yield runner
    finally:
        del runner
        release_memory()


# --- 1. Damage: detect and fill ---------------------------------------------------------

MAX_DAMAGE = 0.25  # above this share of the photo, LaMa would invent half of it
GROUP_GAP = 31  # damage closer than this is filled in one crop
CONTEXT = 0.5  # margin around each damaged area, as a share of its size
# At least 256 px of context (spec); 512 is LaMa's own size, so small damage is filled
# without scaling and nearby specks share one crop (one model run instead of dozens).
MIN_CROP = 512
LAMA_SIDE = 512
FEATHER = 2
FACE_SCRATCH_ELONGATION = 4.0


# Tears: where the print lost its emulsion the white paper shows, wider than a scratch.
TEAR_MIN_RISE = 60  # lightness above the surroundings (top-hat)
TEAR_MIN_LIGHTNESS = 170  # paper white, not a grey highlight
TEAR_MIN_ELONGATION = 2.5  # earrings, buttons and catchlights are round
TEAR_MIN_WIDTH = 6  # thinner marks are scratches (restore.SCRATCH_MAX_WIDTH)
TEAR_MARGIN = 9  # their edges are frayed: a wider margin than the other marks


def tear_mask(image):
    """Wide, long marks of bare paper over a darker area (a tear across the hair, a chip in
    a dark coat): much lighter than what surrounds them, near paper white, longer than
    wide and wider than a scratch. The classic detection only finds thin lines and specks."""
    lightness = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)[..., 0]
    height, width = lightness.shape
    side = max(31, (min(height, width) // 25) | 1)
    rise = cv2.morphologyEx(
        lightness, cv2.MORPH_TOPHAT, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (side, side))
    )
    candidates = ((rise > TEAR_MIN_RISE) & (lightness > TEAR_MIN_LIGHTNESS)).astype(np.uint8)
    candidates = cv2.morphologyEx(candidates, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    count, labels, stats, _c = cv2.connectedComponentsWithStats(candidates, connectivity=8)
    distance = cv2.distanceTransform(candidates, cv2.DIST_L2, 5)
    min_area = max(60, height * width // 40000)
    mask = np.zeros((height, width), np.uint8)
    for label in range(1, count):
        x, y, w, h, area = stats[label]
        if area < min_area:
            continue
        component = labels[y : y + h, x : x + w] == label
        points = np.column_stack(np.nonzero(component))[:, ::-1].astype(np.float32)
        (_cx, _cy), (a, b), _angle = cv2.minAreaRect(points)
        elongation = max(a, b) / max(1.0, min(a, b))
        thickness = 2 * distance[y : y + h, x : x + w][component].max()
        if elongation >= TEAR_MIN_ELONGATION and thickness >= TEAR_MIN_WIDTH:
            mask[y : y + h, x : x + w][component] = 255
    if not mask.any():
        return mask
    margin = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (TEAR_MARGIN, TEAR_MARGIN))
    return cv2.dilate(mask, margin)


def damage_mask(image, faces=(), strength="medium"):
    """The classic dust and scratch masks and the wide tears together, a little wider.
    Inside faces only long marks (scratches, tears) stay: round ones may be eyes, mouths
    or moles."""
    mask = cv2.bitwise_or(restore.dust_mask(image, faces, strength), restore.scratch_mask(image))
    mask = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
    mask = cv2.bitwise_or(mask, tear_mask(image))
    if faces and mask.any():
        mask = _only_scratches_in_faces(mask, faces)
    return mask


def _only_scratches_in_faces(mask, faces):
    inside = restore._face_mask(mask.shape, faces) > 0
    in_faces = (mask > 0) & inside
    count, labels, stats, _c = cv2.connectedComponentsWithStats(
        in_faces.astype(np.uint8), connectivity=8
    )
    for label in range(1, count):
        x, y, w, h, _area = stats[label]
        component = labels[y : y + h, x : x + w] == label
        points = np.column_stack(np.nonzero(component))[:, ::-1].astype(np.float32)
        (_cx, _cy), (a, b), _angle = cv2.minAreaRect(points)
        if max(a, b) / max(1.0, min(a, b)) < FACE_SCRATCH_ELONGATION:
            mask[y : y + h, x : x + w][component] = 0
    return mask


def _groups(mask):
    """Bounding boxes (x, y, w, h) of the damage, nearby marks together."""
    joined = cv2.dilate(mask, np.ones((GROUP_GAP, GROUP_GAP), np.uint8))
    count, _labels, stats, _c = cv2.connectedComponentsWithStats(
        (joined > 0).astype(np.uint8), connectivity=8
    )
    return [tuple(int(v) for v in stats[label][:4]) for label in range(1, count)]


def _crop_box(group, shape):
    x, y, w, h = group
    height, width = shape[:2]
    side = max(MIN_CROP, int(max(w, h) * (1 + 2 * CONTEXT)))
    side = min(side, max(height, width))
    cx, cy = x + w / 2, y + h / 2
    x0 = int(min(max(0, cx - side / 2), max(0, width - side)))
    y0 = int(min(max(0, cy - side / 2), max(0, height - side)))
    return x0, y0, min(width, x0 + side), min(height, y0 + side)


def fill_damage(image, mask, inpaint):
    """(image, info): each damaged area filled by `inpaint(crop512, mask512)`; only the
    masked pixels change (with a 2 px soft edge). Too much damage: nothing changes."""
    share = float((mask > 0).mean())
    info = {"mask_percent": round(100 * share, 2)}
    if not mask.any():
        return image, info
    if share > MAX_DAMAGE:
        return image, {**info, "skipped": "too_much_damage"}
    result = image.copy()
    done = []  # crops already filled: the damage inside them is done
    for group in sorted(_groups(mask), key=lambda g: (g[1], g[0])):
        gx, gy, gw, gh = group
        if any(a <= gx and b <= gy and gx + gw <= c and gy + gh <= d for a, b, c, d in done):
            continue
        x0, y0, x1, y1 = _crop_box(group, image.shape)
        done.append((x0, y0, x1, y1))
        crop, crop_mask = result[y0:y1, x0:x1], mask[y0:y1, x0:x1]
        if not crop_mask.any():
            continue
        size = (LAMA_SIDE, LAMA_SIDE)
        filled = inpaint(
            cv2.resize(crop, size, interpolation=cv2.INTER_AREA),
            cv2.resize(crop_mask, size, interpolation=cv2.INTER_NEAREST),
        )
        filled = cv2.resize(filled, (x1 - x0, y1 - y0), interpolation=cv2.INTER_CUBIC)
        alpha = _soft(crop_mask)
        result[y0:y1, x0:x1] = (filled * alpha + crop * (1 - alpha)).round().astype(np.uint8)
    return result, info


def _soft(mask):
    """0–1 weight: 1 on the mask, fading to 0 within FEATHER pixels around it."""
    wider = cv2.dilate(mask, np.ones((2 * FEATHER + 1, 2 * FEATHER + 1), np.uint8))
    soft = cv2.GaussianBlur(wider.astype(np.float32) / 255, (0, 0), FEATHER / 2)
    soft = np.maximum(soft, (mask > 0).astype(np.float32)) * (wider > 0)
    return soft[..., np.newaxis]


def lama_inpaint(runner):
    """LaMa: RGB 0–1 image and 0/1 mask at 512 → RGB 0–255 (Carve/LaMa-ONNX)."""

    def inpaint(crop, mask):
        rgb = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB).astype(np.float32) / 255
        image = np.ascontiguousarray(rgb.transpose(2, 0, 1)[np.newaxis])
        holes = (mask > 0).astype(np.float32)[np.newaxis, np.newaxis]
        out = runner.run({"image": image, "mask": holes})[0].transpose(1, 2, 0)
        return cv2.cvtColor(np.clip(out, 0, 255).astype(np.uint8), cv2.COLOR_RGB2BGR)

    return inpaint


# --- 2. Contrast ----------------------------------------------------------------------------

CONTRAST_SMOOTHING = 400  # blur of min(width, height) / this before working the contrast out


def improve_contrast(image, monochrome=False):
    """The classic contrast (restore.improve_contrast), worked out on a smoothed copy and
    added as a change of lightness: shapes and tones gain contrast, but fine texture
    (grain, the lines of embossed paper) is not amplified, as the classic one does by
    stretching every pixel. Grain is the detail step's job."""
    height, width = image.shape[:2]
    sigma = max(3.0, min(height, width) / CONTRAST_SMOOTHING)
    smooth = cv2.GaussianBlur(image, (0, 0), sigma)
    better = restore.improve_contrast(smooth, monochrome=monochrome)

    def lightness(picture):
        return cv2.cvtColor(picture, cv2.COLOR_BGR2LAB)[..., 0].astype(np.float32)

    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    change = lightness(better) - lightness(smooth)
    lab[..., 0] = np.clip(lab[..., 0] + change, 0, 255).round().astype(np.uint8)
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


# --- 3. Detail and grain ------------------------------------------------------------------

TILE = 512
OVERLAP = 32
DETAIL_MIX = {"low": 0.4, "medium": 0.7, "high": 1.0}


def tiled(image, upscale, tile=TILE, overlap=OVERLAP, scale=2):
    """`upscale` (×scale) over tiles with `overlap` px of context each side: memory does not
    depend on the photo size, and only each tile's centre is kept (no seams)."""
    height, width = image.shape[:2]
    out = np.zeros((height * scale, width * scale, 3), np.uint8)
    for y in range(0, height, tile):
        for x in range(0, width, tile):
            x0, y0 = max(0, x - overlap), max(0, y - overlap)
            x1, y1 = min(width, x + tile + overlap), min(height, y + tile + overlap)
            big = upscale(image[y0:y1, x0:x1])
            cx0, cy0 = (x - x0) * scale, (y - y0) * scale
            cw, ch = (min(width, x + tile) - x) * scale, (min(height, y + tile) - y) * scale
            out[y * scale : y * scale + ch, x * scale : x * scale + cw] = big[
                cy0 : cy0 + ch, cx0 : cx0 + cw
            ]
    return out


def enhance_detail(image, upscale, strength="medium", monochrome=False):
    """Real-ESRGAN ×2 by tiles, back to the original size, mixed with the input by the
    strength (it tends to paint). Monochrome: only the lightness changes."""
    mix = DETAIL_MIX.get(strength, DETAIL_MIX["medium"])
    height, width = image.shape[:2]
    source = image
    if monochrome:
        grey = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        source = cv2.cvtColor(grey, cv2.COLOR_GRAY2BGR)
    big = tiled(source, upscale)
    sharp = cv2.resize(big, (width, height), interpolation=cv2.INTER_AREA)
    mixed = cv2.addWeighted(sharp, mix, source, 1 - mix, 0)
    if not monochrome:
        return mixed
    return _with_lightness(image, mixed)


def _with_lightness(original, other):
    """`original` with the lightness of `other` (the tone of sepia stays)."""
    lab = cv2.cvtColor(original, cv2.COLOR_BGR2LAB)
    lab[..., 0] = cv2.cvtColor(other, cv2.COLOR_BGR2LAB)[..., 0]
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


def esrgan_upscale(runner):
    """Real-ESRGAN x2plus: RGB 0–1 → RGB 0–1 at twice the size."""

    def upscale(tile):
        # x2plus folds 2×2 pixels into channels first: odd sides (the last tile of a photo
        # 1375 px wide) are padded by reflection and cut off again.
        height, width = tile.shape[:2]
        padded = cv2.copyMakeBorder(tile, 0, height % 2, 0, width % 2, cv2.BORDER_REFLECT_101)
        rgb = cv2.cvtColor(padded, cv2.COLOR_BGR2RGB).astype(np.float32) / 255
        out = runner.run({"input": np.ascontiguousarray(rgb.transpose(2, 0, 1)[np.newaxis])})
        out = np.clip(out[0].transpose(1, 2, 0) * 255, 0, 255).round().astype(np.uint8)
        return cv2.cvtColor(out[: height * 2, : width * 2], cv2.COLOR_RGB2BGR)

    return upscale


# --- 4. Faces -----------------------------------------------------------------------------

FACE_SIDE = 512
# The 5 points of FFHQ at 512 (eyes, nose tip, mouth corners), as in facexlib.
FFHQ_TEMPLATE = np.array(
    [
        [192.98138, 239.94708],
        [318.90277, 240.19360],
        [256.63416, 314.01935],
        [201.26117, 371.41043],
        [313.08905, 371.15118],
    ],
    np.float32,
)
FACE_MIX = 0.85
FACE_EXPAND = 0.3


def align(image, points):
    """(512×512 face, affine matrix) from the 5 landmarks."""
    matrix, _inliers = cv2.estimateAffinePartial2D(
        np.asarray(points, np.float32), FFHQ_TEMPLATE, method=cv2.LMEDS
    )
    face = cv2.warpAffine(
        image, matrix, (FACE_SIDE, FACE_SIDE), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT
    )
    return face, matrix


def paste_face(image, face, matrix, monochrome=False):
    """The 512 face back into `image` through the inverse transform, with a soft ellipse,
    mixed at 85 % with the face it replaces."""
    height, width = image.shape[:2]
    inverse = cv2.invertAffineTransform(matrix)
    back = cv2.warpAffine(face, inverse, (width, height), flags=cv2.INTER_LINEAR)
    ellipse = np.zeros((FACE_SIDE, FACE_SIDE), np.float32)
    cv2.ellipse(ellipse, (256, 272), (190, 230), 0, 0, 360, 1.0, -1)
    ellipse = cv2.GaussianBlur(ellipse, (0, 0), 18)
    alpha = cv2.warpAffine(ellipse, inverse, (width, height), flags=cv2.INTER_LINEAR)
    alpha = (alpha * FACE_MIX)[..., np.newaxis]
    mixed = (back * alpha + image * (1 - alpha)).round().astype(np.uint8)
    return _with_lightness(image, mixed) if monochrome else mixed


def restore_faces(image, faces, enhance, landmarks, fidelity=0.7, monochrome=False):
    """(image, faces restored): each face of the catalogue found again by YuNet (for its 5
    points), rebuilt by `enhance(face512, fidelity)` and pasted back. Too small faces are
    left as they are; at most RESTORE_AI_FACE_MAX, largest first."""
    minimum = int(settings.RESTORE_AI_FACE_MIN_PX)
    chosen = sorted((f for f in faces if f.h >= minimum), key=lambda f: -f.w * f.h)
    result, done = image.copy(), 0
    for face in chosen[: int(settings.RESTORE_AI_FACE_MAX)]:
        points = landmarks(result, face)
        if points is None:
            continue  # not found again: left as it is
        crop, matrix = align(result, points)
        rebuilt = enhance(crop, fidelity)
        result = paste_face(result, rebuilt, matrix, monochrome)
        done += 1
    return result, done


def face_enhancer(runner, engine):
    """CodeFormer (with its fidelity weight) or GFPGAN: RGB in −1…1 at 512."""

    def enhance(face, fidelity):
        rgb = cv2.cvtColor(face, cv2.COLOR_BGR2RGB).astype(np.float32) / 255
        blob = np.ascontiguousarray(((rgb - 0.5) / 0.5).transpose(2, 0, 1)[np.newaxis])
        feeds = {"input": blob}
        if engine == "codeformer":
            feeds["weight"] = np.array([float(fidelity)], dtype=np.float64)
        out = np.clip(runner.run(feeds)[0].transpose(1, 2, 0), -1, 1)
        out = ((out + 1) / 2 * 255).round().astype(np.uint8)
        return cv2.cvtColor(out, cv2.COLOR_RGB2BGR)

    return enhance


def yunet_landmarks(image, face):
    """The 5 points of the face in `image` (YuNet inside the box widened 30 %), or None."""
    from scanner.services.faces import landmarks_in

    return landmarks_in(image, (face.x, face.y, face.w, face.h), FACE_EXPAND)


# --- The whole restore ----------------------------------------------------------------------

DEFAULT_OPTIONS = {
    "damage": True,
    "color": True,
    "contrast": True,
    "detail": "medium",  # «no», «low», «medium», «high»
    "faces": True,
    "fidelity": 0.7,
}


def options_from(data, offered=STEPS):
    """Validated options; steps that are not offered are off."""
    options = dict(DEFAULT_OPTIONS)
    for key in ("damage", "color", "contrast", "faces"):
        if key in data:
            options[key] = bool(data[key])
    if data.get("detail") in ("no", *DETAIL_MIX):
        options["detail"] = data["detail"]
    try:
        options["fidelity"] = min(1.0, max(0.0, float(data.get("fidelity", options["fidelity"]))))
    except (TypeError, ValueError):
        pass
    if "damage" not in offered:
        options["damage"] = False
    if "detail" not in offered:
        options["detail"] = "no"
    if "faces" not in offered:
        options["faces"] = False
    return options


def restore_ai(image, options, faces=(), color_photo=True, runners=None, check=None):
    """(restored image, info) of a BGR image (same size).

    runners: {step: model function} for the tests; by default each model is loaded for
    its step and released after it. check: called between steps (deadline, cancelling).
    """
    check = check or (lambda: None)
    options = options_from(options or {}, STEPS)
    monochrome = not color_photo
    info = {"steps": [], "faces_restored": 0, "mask_percent": 0.0, "models": {}}
    result = image.copy()

    if options["damage"]:
        mask = damage_mask(result, faces)
        if mask.any():
            with _step(LAMA, runners, lama_inpaint, info) as inpaint:
                result, filled = fill_damage(result, mask, inpaint)
            info.update(filled)
        if info.get("skipped") != "too_much_damage":
            info["steps"].append("damage")
        check()
    if options["color"] and color_photo:
        result = restore.correct_color(result, faces)
        info["steps"].append("color")
    if options["contrast"]:
        result = improve_contrast(result, monochrome=monochrome)
        info["steps"].append("contrast")
    if options["detail"] != "no":
        with _step(ESRGAN, runners, esrgan_upscale, info) as upscale:
            result = enhance_detail(result, upscale, options["detail"], monochrome)
        info["steps"].append("detail")
        check()
    if options["faces"] and faces:
        model = model_for("faces")
        engine = "gfpgan" if model is GFPGAN else "codeformer"

        def make(runner):
            return face_enhancer(runner, engine)

        landmarks = (runners or {}).get("landmarks", yunet_landmarks)
        with _step(model, runners, make, info) as enhance:
            result, done = restore_faces(
                result, faces, enhance, landmarks, options["fidelity"], monochrome
            )
        info["faces_restored"] = done
        info["face_engine"] = engine
        info["steps"].append("faces")
    info["options"] = options
    return result, info


@contextmanager
def _step(model, runners, make, info):
    if runners is not None:
        yield runners[model.step]
        return
    info["models"][model.step] = model.version()
    with loaded(model) as runner:
        yield make(runner)


def preview_area(image, faces):
    """(x0, y0, x1, y1) of the 512 px preview: around the largest face, else around the
    most damaged area, else the centre."""
    height, width = image.shape[:2]
    side = min(FACE_SIDE, height, width)
    if faces:
        face = max(faces, key=lambda f: f.w * f.h)
        cx, cy = face.x + face.w / 2, face.y + face.h / 2
    else:
        groups = _groups(damage_mask(image))
        if groups:
            x, y, w, h = max(groups, key=lambda g: g[2] * g[3])
            cx, cy = x + w / 2, y + h / 2
        else:
            cx, cy = width / 2, height / 2
    x0 = int(min(max(0, cx - side / 2), width - side))
    y0 = int(min(max(0, cy - side / 2), height - side))
    return x0, y0, x0 + side, y0 + side
