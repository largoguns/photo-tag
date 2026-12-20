"""DINOv2 fingerprints for event matching (docs/spec/event-matching.md, 1.1).

One pass of DINOv2-small (ONNX, onnxruntime, CPU) on the photo resized to 224 × 224 gives:

- the **scene**: the CLS token, 384 floats;
- the **background without people**: the mean of the 16 × 16 patch tokens that fall off the
  people (each face box, widened to the body: ×3 the width and ×6 the height below it),
  or None when fewer than 25 % of the patches are left.

And for each named face wider than 40 px, the **clothes**: the CLS token of the box under
the chin (×2.2 the face's width, ×2.5 its height) plus its mean Lab colour. Everything is
stored as float16, L2-normalised. Computed by the worker: for new photos and at night.
"""

import logging
import time
from functools import lru_cache

import cv2
import numpy as np
from django.conf import settings
from django.db.models import Q

from catalog.models import Face, Photo
from scanner.services.images import photo_path, thumb_path

logger = logging.getLogger("scanner")

DIM = 384
INPUT = 224
GRID = INPUT // 14  # 16 × 16 patches
MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)
BODY_WIDTH, BODY_HEIGHT = 3.0, 6.0  # a face widened to the body, below it
MIN_BACKGROUND = 0.25  # share of patches left off the people
CLOTHES_WIDTH, CLOTHES_HEIGHT = 2.2, 2.5  # the box under the chin
MIN_FACE = 40  # px: smaller faces' clothes are not reliable
READ_SIDE = 800  # the photo is read from its thumbnail of about this size


def available():
    return settings.DINO_MODEL_PATH.is_file()


@lru_cache(maxsize=1)
def _session(path):
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = 2  # the NAS's i3 also serves the web
    return ort.InferenceSession(path, options, providers=["CPUExecutionProvider"])


def _tensor(image):
    rgb = cv2.cvtColor(
        cv2.resize(image, (INPUT, INPUT), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB
    )
    return ((rgb.astype(np.float32) / 255.0 - MEAN) / STD).transpose(2, 0, 1)


def run(images):
    """DINOv2's `last_hidden_state` for BGR images: [n, 257, 384]."""
    session = _session(str(settings.DINO_MODEL_PATH))
    batch = np.stack([_tensor(image) for image in images]).astype(np.float32)
    return session.run(None, {session.get_inputs()[0].name: batch})[0]


def normalise(vector):
    vector = np.asarray(vector, dtype=np.float32)
    norm = float(np.linalg.norm(vector))
    return vector / norm if norm else vector


def to_bytes(vector):
    return np.asarray(vector, dtype=np.float16).tobytes()


def from_bytes(data):
    return np.frombuffer(bytes(data), dtype=np.float16).astype(np.float32)


def people_mask(shape, boxes):
    """GRID × GRID booleans: the patches whose centre falls on a person (`boxes`: face
    boxes (x, y, w, h) in pixels of an image of `shape`), widened to the body."""
    height, width = shape[:2]
    centres = (np.arange(GRID) + 0.5) / GRID
    xs, ys = np.meshgrid(centres * width, centres * height)
    mask = np.zeros((GRID, GRID), bool)
    for x, y, w, h in boxes:
        cx = x + w / 2
        for x0, y0, x1, y1 in (
            (x, y, x + w, y + h),  # the face
            (cx - BODY_WIDTH * w / 2, y + h, cx + BODY_WIDTH * w / 2, y + h + BODY_HEIGHT * h),
        ):
            x0, x1 = max(0.0, x0), min(float(width), x1)
            y0, y1 = max(0.0, y0), min(float(height), y1)
            mask |= (xs >= x0) & (xs < x1) & (ys >= y0) & (ys < y1)
    return mask


def background(tokens, shape, boxes):
    """The background fingerprint from one image's tokens [257, 384], or None."""
    patches = tokens[1:].reshape(GRID, GRID, DIM)
    keep = ~people_mask(shape, boxes)
    if keep.mean() < MIN_BACKGROUND:
        return None
    return normalise(patches[keep].mean(axis=0))


def clothes_box(shape, box):
    """The box under the chin of a face (x, y, w, h), clamped, or None if too small."""
    height, width = shape[:2]
    x, y, w, h = box
    cx = x + w / 2
    x0, x1 = (
        max(0, round(cx - CLOTHES_WIDTH * w / 2)),
        min(width, round(cx + CLOTHES_WIDTH * w / 2)),
    )
    y0, y1 = max(0, round(y + h)), min(height, round(y + h + CLOTHES_HEIGHT * h))
    if x1 - x0 < 16 or y1 - y0 < 16:
        return None
    return x0, y0, x1, y1


def compute(image, faces, min_face=MIN_FACE):
    """(scene, background or None, {face index: (clothing, Lab colour)}) of a BGR image;
    `faces`: [(x, y, w, h, named)] in pixels of `image`."""
    boxes = [(x, y, w, h) for x, y, w, h, _named in faces]
    crops, owners = [], []
    for index, (x, y, w, h, named) in enumerate(faces):
        if not named or w <= min_face:
            continue
        found = clothes_box(image.shape, (x, y, w, h))
        if found:
            x0, y0, x1, y1 = found
            crops.append(image[y0:y1, x0:x1])
            owners.append(index)
    tokens = run([image, *crops])
    scene = normalise(tokens[0, 0])
    back = background(tokens[0], image.shape, boxes)
    clothes = {}
    for crop, owner, crop_tokens in zip(crops, owners, tokens[1:], strict=True):
        lab = cv2.cvtColor(crop, cv2.COLOR_BGR2LAB).reshape(-1, 3).astype(np.float32).mean(axis=0)
        colour = [round(float(lab[0]) * 100 / 255, 1), round(float(lab[1]) - 128, 1)]
        colour.append(round(float(lab[2]) - 128, 1))
        clothes[owner] = (normalise(crop_tokens[0]), colour)
    return scene, back, clothes


def _read(photo):
    """The photo at about READ_SIDE px (its thumbnail), and the scale from the photo."""
    # The smallest thumbnail larger than READ_SIDE first (the 1600: never the 800, so the
    # fingerprints stay comparable with the ones made before it existed).
    sizes = sorted(
        settings.THUMBNAIL_SIZES, key=lambda size: (size <= READ_SIDE, abs(size - READ_SIDE))
    )
    for path in [
        *(thumb_path(photo.file_name, size) for size in sizes),
        photo_path(photo.file_name),
    ]:
        image = cv2.imread(str(path))
        if image is not None:
            return image, image.shape[1] / max(1, photo.width)
    return None, 1.0


def fingerprint(photo):
    """Compute and store the DINOv2 fingerprints of one photo and its named faces."""
    image, scale = _read(photo)
    if image is None:
        logger.warning("event=scene_v2_photo_missing photo=%s", photo.pk)
        return False
    faces = list(
        Face.objects.filter(photo=photo, status=Face.Status.ACTIVE).values_list(
            "pk", "x", "y", "w", "h", "person_id"
        )
    )
    boxes = [
        (x * scale, y * scale, w * scale, h * scale, bool(person))
        for _pk, x, y, w, h, person in faces
    ]
    # The 40 px rule is on the photo itself, not on its thumbnail.
    for i, (_pk, _x, _y, w, _h, _person) in enumerate(faces):
        if w <= MIN_FACE:
            boxes[i] = (*boxes[i][:4], False)
    try:
        scene, back, clothes = compute(image, boxes, min_face=0)
    except Exception:
        logger.exception("event=scene_v2_failed photo=%s", photo.pk)
        return False
    Photo.objects.filter(pk=photo.pk).update(
        scene_v2=to_bytes(scene), background_v2=to_bytes(back) if back is not None else None
    )
    for index, (vector, colour) in clothes.items():
        Face.objects.filter(pk=faces[index][0]).update(
            clothing_embedding=to_bytes(vector), clothing_color=colour
        )
    return True


def missing():
    return (
        Photo.objects.active()
        .filter(scene_v2__isnull=True, pending_crop__isnull=True, pending_rotation=0)
        .order_by("id")
    )


def compute_missing(limit=200):
    """Worker job: the photos without DINOv2 fingerprints (new ones, and at night the rest).
    Returns (photos done, seconds per photo)."""
    if not available():
        return 0, 0.0
    started = time.monotonic()
    done = 0
    photos = list(missing()[:limit])
    if len(photos) < limit:  # faces named since: their clothes too
        later = stale_faces().values_list("photo_id", flat=True).distinct()[: limit - len(photos)]
        photos += list(Photo.objects.filter(pk__in=list(later)))
    for photo in photos:
        done += fingerprint(photo)
    elapsed = time.monotonic() - started
    per_photo = elapsed / done if done else 0.0
    if done:
        logger.info("event=scene_v2_computed count=%d seconds_per_photo=%.2f", done, per_photo)
    return done, per_photo


def compute_new():
    """Every worker pass: a few photos, so new ones get theirs within minutes."""
    return compute_missing(limit=20)


def nightly():
    """At night: the rest, in a batch (`scene_v2 --missing --limit 2000`)."""
    return compute_missing(limit=2000)


def reset_for(photo_ids):
    """Recropped or rotated photos: their fingerprints (and their faces' looks,
    photo-date-estimate.md) are made again."""
    Photo.objects.filter(pk__in=photo_ids).update(scene_v2=None, background_v2=None)
    Face.objects.filter(photo_id__in=photo_ids).update(
        clothing_embedding=None, clothing_color=None, look_embedding=None, look_version=""
    )


def stale_faces():
    """Named faces without clothes yet, in photos that already have their fingerprints."""
    return Face.objects.filter(
        Q(clothing_embedding__isnull=True),
        person__isnull=False,
        status=Face.Status.ACTIVE,
        w__gt=MIN_FACE,
        photo__scene_v2__isnull=False,
    )
