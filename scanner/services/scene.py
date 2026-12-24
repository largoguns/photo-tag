"""Scene fingerprints and print features of whole photos.

Used only to suggest an event, a year and a location from similar photos (spec 3.7, 5.18).
"""

import logging
from functools import lru_cache

import cv2
import numpy as np
from django.conf import settings
from django.db.models import Q

from catalog.models import Photo, Upload
from scanner.services.images import photo_path, thumb_path

logger = logging.getLogger("scanner")

SCENE_DIM = 1280
SCENE_INPUT = 224
# Output of the global average pool of MobileNetV2 (ONNX Model Zoo, opset 7).
SCENE_LAYER = "mobilenetv20_features_pool0_fwd"
IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)
# Print features are measured on a copy of this width (the 400 px thumbnail's size).
FEATURE_WIDTH = 400
BORDER_BAND = 0.03
A4_LONG_SIDE_CM = 29.7


@lru_cache(maxsize=2)
def _network(model_path):
    """The MobileNetV2 network and the name of its pooling layer.

    OpenCV 5's new DNN engine fuses the graph and only returns the network's final output
    (1000 ImageNet classes) whatever layer is asked for: there the classic engine is used,
    whose layers are named after the ONNX nodes («onnx_node!…»).
    """
    if hasattr(cv2.dnn, "ENGINE_CLASSIC"):
        net = cv2.dnn.readNetFromONNX(str(model_path), engine=cv2.dnn.ENGINE_CLASSIC)
    else:
        net = cv2.dnn.readNetFromONNX(str(model_path))
    names = set(net.getLayerNames())
    for layer in (SCENE_LAYER, f"onnx_node!{SCENE_LAYER}"):
        if layer in names:
            return net, layer
    raise RuntimeError(f"No layer {SCENE_LAYER} in {model_path}")


def to_bytes(vector):
    return np.asarray(vector, dtype=np.float16).tobytes()


def from_bytes(data):
    return np.frombuffer(bytes(data), dtype=np.float16).astype(np.float32)


def compute_scene_embedding(image):
    """L2-normalized 1280-d MobileNetV2 descriptor of a BGR image."""
    rgb = cv2.cvtColor(
        cv2.resize(image, (SCENE_INPUT, SCENE_INPUT), interpolation=cv2.INTER_AREA),
        cv2.COLOR_BGR2RGB,
    )
    tensor = (rgb.astype(np.float32) / 255.0 - IMAGENET_MEAN) / IMAGENET_STD
    net, layer = _network(str(settings.SCENE_MODEL_PATH))
    net.setInput(tensor.transpose(2, 0, 1)[np.newaxis])
    vector = net.forward(layer).astype(np.float32).ravel()
    if vector.shape != (SCENE_DIM,):  # never store another layer's output
        raise ValueError(f"Scene descriptor of {vector.size} values, expected {SCENE_DIM}")
    norm = float(np.linalg.norm(vector))
    return vector / norm if norm else vector


def _is_single_upload(scan):
    return scan.uploads.filter(kind=Upload.Kind.SINGLE).exists()


def compute_print_features(image, photo):
    """What the paper print looks like: colour, tone, shape, border and physical size."""
    # Shape and size come from the photo itself: `image` may be its thumbnail.
    width, height = photo.width, photo.height
    if image.shape[1] > FEATURE_WIDTH:
        image = cv2.resize(
            image,
            (FEATURE_WIDTH, round(image.shape[0] * FEATURE_WIDTH / image.shape[1])),
            interpolation=cv2.INTER_AREA,
        )
    pixels = image.astype(np.float32)
    blue, green, red = pixels[..., 0], pixels[..., 1], pixels[..., 2]
    # Hasler & Süsstrunk colourfulness: ~0 for black and white, 30-100 for colour prints.
    rg, yb = red - green, 0.5 * (red + green) - blue
    colorfulness = float(
        np.sqrt(rg.std() ** 2 + yb.std() ** 2) + 0.3 * np.sqrt(rg.mean() ** 2 + yb.mean() ** 2)
    )
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)
    lightness, a_channel, b_channel = lab[..., 0], lab[..., 1] - 128, lab[..., 2] - 128

    band_h = max(1, round(image.shape[0] * BORDER_BAND))
    band_w = max(1, round(image.shape[1] * BORDER_BAND))
    border = np.ones(lightness.shape, dtype=bool)
    border[band_h:-band_h, band_w:-band_w] = False
    chroma = np.hypot(a_channel, b_channel)
    white = (lightness > 200) & (chroma < 18)

    features = {
        "colorfulness": round(colorfulness, 2),
        "a": round(float(a_channel.mean()), 2),
        "b": round(float(b_channel.mean()), 2),
        "lightness": round(float(lightness.mean()), 2),
        "contrast": round(float(lightness.std()), 2),
        "aspect": round(max(width, height) / max(1, min(width, height)), 3),
        "border": round(float(white[border].mean()), 3),
    }
    scan = photo.scan
    if scan.width and scan.height and not _is_single_upload(scan):
        pixels_per_cm = max(scan.width, scan.height) / A4_LONG_SIDE_CM
        features["size_cm"] = round(max(width, height) / pixels_per_cm, 2)
    return features


def compute_sharpness(image):
    """Variance of the Laplacian on a FEATURE_WIDTH copy: comparable between photos."""
    if image.shape[1] != FEATURE_WIDTH:
        height = max(1, round(image.shape[0] * FEATURE_WIDTH / image.shape[1]))
        interpolation = cv2.INTER_AREA if image.shape[1] > FEATURE_WIDTH else cv2.INTER_LINEAR
        image = cv2.resize(image, (FEATURE_WIDTH, height), interpolation=interpolation)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def fingerprint(image, photo):
    """Compute and store both fingerprints and the sharpness of one photo."""
    try:
        vector = compute_scene_embedding(image)
        features = compute_print_features(image, photo)
        sharpness = compute_sharpness(image)
    except Exception:
        logger.exception("event=scene_failed photo=%s", photo.pk)
        return False
    photo.scene_embedding, photo.print_features = to_bytes(vector), features
    photo.sharpness = sharpness
    Photo.objects.filter(pk=photo.pk).update(
        scene_embedding=photo.scene_embedding, print_features=features, sharpness=sharpness
    )
    return True


def _read(photo):
    """The 400 px thumbnail (enough for both fingerprints), or the photo itself."""
    thumb = thumb_path(photo.file_name, settings.THUMBNAIL_SIZES[0])
    # original on purpose (best-version-everywhere.md)
    for path in (thumb, photo_path(photo.file_name)):
        image = cv2.imread(str(path))
        if image is not None:
            return image
    return None


def compute_missing(limit=200):
    """Worker job: fill the missing fingerprints (new, rotated, recropped). Returns how many."""
    pending = (
        Photo.objects.active()
        .filter(Q(scene_embedding__isnull=True) | Q(sharpness__isnull=True))
        .filter(pending_crop__isnull=True, pending_rotation=0)
        .select_related("scan")
        .order_by("id")[:limit]
    )
    done = 0
    for photo in pending:
        image = _read(photo)
        if image is None:
            logger.warning("event=scene_photo_missing photo=%s", photo.pk)
            continue
        done += fingerprint(image, photo)
    if done:
        logger.info("event=scene_fingerprints_computed count=%d", done)
    return done
