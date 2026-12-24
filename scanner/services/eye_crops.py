"""Eye strips for the eye games (docs/spec/quiz-eyes.md, 1).

Each active face with a person gets one `EyeCrop`: the strip with both eyes and brows,
turned so the eyes are level, cut from the original (or a restored version without
invented colour, never a coloured one) and saved at 720 px wide in the local thumbnails.
Faces whose strip is no good for the game keep the reason, so they are not measured again.

Pure image work is in `cut` and `measure`; `run` brings the faces from the database (the
worker, at night, or `manage.py eye_crops`).
"""

import logging
import math
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from django.conf import settings
from django.db.models import F, Q

from scanner.services import eye_color, face_mesh

logger = logging.getLogger(__name__)

VERSION = 1
WIDTH = 720  # pixels of the saved strip
JPEG_QUALITY = 85
SIDE_MARGIN = 0.35  # eye distances beyond each outer eye corner
TOP_MARGIN = 0.15  # above the brows
BOTTOM_MARGIN = 0.30  # below the lower eyelids
RATIO = (2.8, 3.4)  # width / height of the strip
MIN_WIDTH = 120  # strip width in the original, below: too small
MIN_OPENING = eye_color.MIN_OPENING  # eye opening / iris diameter (eye-color.md)
MIN_VISIBLE = 0.40  # visible iris / its circle
COVERED_L = 18.0  # CIE L: an iris this dark …
COVERED_SPREAD = 6.0  # … and this even is behind sunglasses
BLUR_PERCENTILE = 25  # of the sharpness of the catalogue's faces
# Iris distance of a face looking ahead, as a share of YuNet's face width; in profile
# the eyes come closer than 70 % of it.
EXPECTED_EYES = 0.40
PROFILE = 0.70
CHILD_AGE = 12
AGE_MAX_SPREAD = 4  # years of doubt left by the precisions of both dates

# Reasons (EyeCrop.rejected_reason).
NO_MESH, TOO_SMALL, CLOSED, COVERED, BLURRY, PROFILE_REASON, DISCARDED, PET, NO_IMAGE = (
    "no_mesh",
    "too_small",
    "closed",
    "covered",
    "blurry",
    "profile",
    "discarded",
    "pet",
    "no_image",
)

# MediaPipe's brows (both, upper and lower edge).
BROWS = (70, 63, 105, 66, 107, 55, 65, 52, 53, 46, 300, 293, 334, 296, 336, 285, 295, 282, 283, 276)


@dataclass
class Strip:
    image: np.ndarray | None = None  # BGR, WIDTH wide
    box: list | None = None  # 4 corners in image pixels: top-left, top-right, bottom-right, -left
    width_px: float = 0.0
    openness: float = 0.0
    sharpness: float = 0.0
    reason: str = ""

    @property
    def usable(self):
        return not self.reason


def strips_dir():
    return Path(settings.THUMBS_DIR) / "eyes"


def strip_path(key):
    if not key or "/" in key or ".." in key:
        raise ValueError(f"Invalid eye strip key: {key!r}")
    return strips_dir() / key


# ---------------------------------------------------------------------------
# Image work
# ---------------------------------------------------------------------------


def _irises(points):
    """(left, right) iris centres and radii, left being the one more to the left."""
    eyes = []
    for center, border in face_mesh.IRISES:
        c = points[center]
        radius = float(np.linalg.norm(points[list(border)] - c, axis=1).mean())
        eyes.append((c, radius))
    eyes.sort(key=lambda eye: eye[0][0])
    return eyes


def strip_box(points):
    """The strip's 4 corners (image pixels) and its width, from the mesh points."""
    (left, _r1), (right, _r2) = _irises(points)
    along = right - left
    distance = float(np.hypot(*along))
    angle = math.atan2(along[1], along[0])
    rotation = np.array([[math.cos(angle), math.sin(angle)], [-math.sin(angle), math.cos(angle)]])
    middle = (left + right) / 2
    aligned = (points - middle) @ rotation.T  # eyes level, x to the right, y down
    contours = aligned[[i for contour in face_mesh.EYE_CONTOURS for i in contour]]
    brows = aligned[list(BROWS)]
    x0 = float(contours[:, 0].min()) - SIDE_MARGIN * distance
    x1 = float(contours[:, 0].max()) + SIDE_MARGIN * distance
    y0 = float(brows[:, 1].min()) - TOP_MARGIN * distance
    y1 = float(contours[:, 1].max()) + BOTTOM_MARGIN * distance
    width, height = x1 - x0, y1 - y0
    low, high = RATIO
    if width / height > high:
        grow = (width / high - height) / 2
        y0, y1 = y0 - grow, y1 + grow
    elif width / height < low:
        grow = (low * height - width) / 2
        x0, x1 = x0 - grow, x1 + grow
    corners = np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]]) @ rotation + middle
    return corners, x1 - x0


def _inside(corners, shape):
    """The corners moved (without turning) to fall inside the image, when they fit."""
    height, width = shape[:2]
    shift = np.zeros(2)
    for axis, size in ((0, width), (1, height)):
        low, high = corners[:, axis].min(), corners[:, axis].max()
        if high - low > size:
            continue  # bigger than the photo: the border is repeated
        if low < 0:
            shift[axis] = -low
        elif high > size - 1:
            shift[axis] = size - 1 - high
    return corners + shift


def warp(image, corners):
    top_left, top_right, _bottom_right, bottom_left = corners
    width = float(np.linalg.norm(top_right - top_left))
    height = float(np.linalg.norm(bottom_left - top_left))
    out_h = max(1, round(WIDTH * height / width))
    matrix = cv2.getAffineTransform(
        np.float32([top_left, top_right, bottom_left]),
        np.float32([[0, 0], [WIDTH, 0], [0, out_h]]),
    )
    return cv2.warpAffine(
        image, matrix, (WIDTH, out_h), flags=cv2.INTER_AREA, borderMode=cv2.BORDER_REPLICATE
    )


def _eye_checks(image, points):
    """(openness, reason): the mean opening of both eyes over their iris diameter, and
    «closed» or «covered» when one of them cannot be seen."""
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    contours = [points[list(indices)] for indices in face_mesh.EYE_CONTOURS]
    openings, dark, hidden = [], [], False
    for center, radius in _irises(points):
        contour = min(
            contours, key=lambda c, center=center: float(np.linalg.norm(c.mean(0) - center))
        )
        if radius <= 0 or not np.isfinite(radius):
            return 0.0, NO_MESH
        openings.append(eye_color._opening(contour) / (2 * radius))
        x0, y0, x1, y1 = eye_color._roi(center, radius, contour, lab.shape)
        if x1 <= x0 or y1 <= y0:
            return 0.0, NO_MESH
        local = (center[0] - x0, center[1] - y0)
        circle = eye_color._disk((y1 - y0, x1 - x0), local, radius)
        opening = np.zeros((y1 - y0, x1 - x0), np.uint8)
        polygon = np.round((contour - (x0, y0)) * 8).astype(np.int32)
        cv2.fillPoly(opening, [polygon], 1, lineType=cv2.LINE_8, shift=3)
        visible = circle & opening.astype(bool)
        if visible.sum() < MIN_VISIBLE * math.pi * radius * radius:
            hidden = True
        lightness = lab[y0:y1, x0:x1, 0][circle].astype(np.float64) * 100.0 / 255.0
        dark.append(
            lightness.size > 0 and lightness.mean() < COVERED_L and lightness.std() < COVERED_SPREAD
        )
    openness = float(np.mean(openings))
    if min(openings) < MIN_OPENING:
        return openness, CLOSED
    if all(dark) or hidden:
        return openness, COVERED
    return openness, ""


def sharpness(strip):
    grey = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(grey, cv2.CV_64F).var())


def measure(image, box, points, face_sharpness=None, blur_floor=None):
    """The Strip of one face: `box` is its eye_color.FaceBox in `image` pixels and `points`
    its mesh (None when there is none)."""
    if points is None or not np.isfinite(points).all():
        return Strip(reason=NO_MESH)
    (left, _r), (right, _r2) = _irises(points)
    margin_x, margin_y = box.w * 0.15, box.h * 0.15
    for center in (left, right):
        inside = (
            box.x - margin_x <= center[0] <= box.x + box.w + margin_x
            and box.y - margin_y <= center[1] <= box.y + box.h + margin_y
        )
        if not inside:
            return Strip(reason=NO_MESH)
    distance = float(np.hypot(*(right - left)))
    if distance < PROFILE * EXPECTED_EYES * box.w:
        return Strip(reason=PROFILE_REASON)
    corners, width = strip_box(points)
    corners = _inside(corners, image.shape)
    result = Strip(
        box=[[round(float(x), 1), round(float(y), 1)] for x, y in corners], width_px=width
    )
    if width < MIN_WIDTH:
        result.reason = TOO_SMALL
        return result
    result.openness, reason = _eye_checks(image, points)
    if reason:
        result.reason = reason
        return result
    if face_sharpness is not None and blur_floor is not None and face_sharpness < blur_floor:
        result.reason = BLURRY
        return result
    result.image = warp(image, corners)
    result.sharpness = sharpness(result.image)
    return result


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------


def age_of(person, photo):
    """(age, is_child) of `person` in `photo` when both dates are known well enough."""
    from catalog.services import life_dates

    ages = life_dates.age_range(person, life_dates.photo_period(photo)) if person else None
    if ages is None or ages[1] - ages[0] > AGE_MAX_SPREAD:
        return None, False
    age = round(sum(ages) / 2)
    return age, age < CHILD_AGE


def blur_floor():
    """Sharpness under which a face counts as blurry: the catalogue's 25th percentile."""
    from catalog.models import Face

    values = list(
        Face.objects.filter(status=Face.Status.ACTIVE, sharpness__isnull=False).values_list(
            "sharpness", flat=True
        )
    )
    return float(np.percentile(values, BLUR_PERCENTILE)) if values else None


def candidates():
    """Active faces with a person and no strip yet (or one of an older version, of another
    image of the photo, or discarded with the photo back in the catalogue)."""
    from catalog.models import Face

    return (
        Face.objects.filter(status=Face.Status.ACTIVE, person__isnull=False)
        .filter(
            Q(eye_crop__isnull=True)
            | Q(eye_crop__version__lt=VERSION)
            | ~Q(eye_crop__image_version=F("photo__image_version"))
            | Q(
                eye_crop__rejected_reason=DISCARDED,
                photo__discarded=False,
                photo__scan__reviewed=True,
            )
        )
        .select_related("photo", "person")
        .order_by("photo_id", "pk")
    )


def source_image(photo):
    """BGR image to cut strips from: a restored version without invented colour of the
    same size when there is one, else the original. None if missing."""
    from catalog.models import PhotoVariant
    from catalog.services import colorize_jobs, variant_storage
    from scanner.services import images

    restored = PhotoVariant.objects.filter(
        photo=photo,
        kind=PhotoVariant.Kind.RESTORED,
        engine__in=[colorize_jobs.AI_ENGINE, colorize_jobs.RESTORE_ENGINE],
    ).order_by("engine")  # «ai» before «classic»
    for variant in restored:
        try:
            image = cv2.imread(str(variant_storage.path(variant.image_key)), cv2.IMREAD_COLOR)
        except ValueError:
            image = None
        if image is not None and image.shape[:2] == (photo.height, photo.width):
            return image
    # original on purpose (best-version-everywhere.md)
    return cv2.imread(str(images.photo_path(photo.file_name)), cv2.IMREAD_COLOR)


def _save(face, strip, photo):
    key = f"{face.pk}-v{VERSION}-{photo.image_version}.jpg"
    path = strip_path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), strip.image, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
    return key


def _delete_file(key):
    if key:
        try:
            strip_path(key).unlink(missing_ok=True)
        except ValueError:
            pass


def _store(face, photo, strip, floor=None):
    from catalog.models import EyeCrop

    age, child = age_of(face.person, photo)
    previous = EyeCrop.objects.filter(face=face).first()
    values = {
        "person": face.person,
        "box": strip.box,
        "image_key": _save(face, strip, photo) if strip.usable and strip.image is not None else "",
        "width_px": round(strip.width_px),
        "openness": round(strip.openness, 3),
        "sharpness": round(strip.sharpness, 1),
        "age": age,
        "is_child": child,
        "usable": strip.usable and strip.image is not None,
        "rejected_reason": strip.reason,
        "version": VERSION,
        "image_version": photo.image_version,
    }
    if previous and previous.image_key and previous.image_key != values["image_key"]:
        _delete_file(previous.image_key)
    crop, _created = EyeCrop.objects.update_or_create(face=face, defaults=values)
    return crop


def crop_face(face, image, floor=None):
    """Cut and store the strip of one face (`image` the photo's source, or None)."""
    photo = face.photo
    if face.person.is_pet:
        return _store(face, photo, Strip(reason=PET))
    if photo.discarded or not photo.in_catalog:
        return _store(face, photo, Strip(reason=DISCARDED))
    if image is None:
        return _store(face, photo, Strip(reason=NO_IMAGE))
    box = eye_color.FaceBox.of(face)
    try:
        points = face_mesh.points_for_face(image, box)
        strip = measure(image, box, points, face.sharpness, floor)
    except Exception:
        logger.exception("event=eye_crop_failed face=%s", face.pk)
        strip = Strip(reason=NO_MESH)
    return _store(face, photo, strip)


def sync_people():
    """Strips whose face changed person: their person and age follow it (and a strip that
    becomes or stops being a pet's is cut again)."""
    from catalog.models import EyeCrop

    changed = (
        EyeCrop.objects.exclude(person_id=F("face__person_id"))
        .select_related("face__person", "face__photo")
        .order_by("pk")
    )
    count = 0
    for crop in changed:
        person = crop.face.person
        if person is None or person.is_pet or crop.rejected_reason == PET:
            _delete_file(crop.image_key)
            crop.delete()
        else:
            crop.person = person
            crop.age, crop.is_child = age_of(person, crop.face.photo)
            crop.save(update_fields=["person", "age", "is_child"])
        count += 1
    return count


def run(limit=None, redo_all=False):
    """Cut the strips missing (at most `limit` faces), reading each photo once. Returns
    (faces looked at, usable strips)."""
    from catalog.models import EyeCrop, Face

    sync_people()
    if redo_all:
        faces = (
            Face.objects.filter(status=Face.Status.ACTIVE, person__isnull=False)
            .select_related("photo", "person")
            .order_by("photo_id", "pk")
        )
    else:
        faces = candidates()
    faces = list(faces[:limit] if limit else faces)
    floor = blur_floor()
    by_photo = {}
    for face in faces:
        by_photo.setdefault(face.photo_id, []).append(face)
    usable = 0
    for photo_faces in by_photo.values():
        photo = photo_faces[0].photo
        needs_image = any(
            not face.person.is_pet and not photo.discarded and photo.in_catalog
            for face in photo_faces
        )
        image = source_image(photo) if needs_image else None
        for face in photo_faces:
            usable += int(crop_face(face, image, floor).usable)
    # Strips of faces no longer active or without a person are not kept.
    stale = EyeCrop.objects.filter(~Q(face__status=Face.Status.ACTIVE) | Q(face__person=None))
    for key in stale.exclude(image_key="").values_list("image_key", flat=True):
        _delete_file(key)
    stale.delete()
    if faces:
        logger.info("event=eye_crops faces=%s usable=%s", len(faces), usable)
    return len(faces), usable


def nightly():
    return run(limit=settings.EYE_CROPS_PER_NIGHT)
