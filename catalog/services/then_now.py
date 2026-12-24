"""Then and now (docs/spec/then-and-now.md): a photo taken today from the same spot as an
old one, aligned with it to compare them with a slider.

The web receives the photo (reading its EXIF date and GPS) and leaves it in the incoming
folder; the worker straightens it, removes its EXIF (files are written again by OpenCV),
aligns it with the old photo (ORB features and a RANSAC homography) and makes the
image and the short video to share.
"""

import datetime
import logging
import math
import shutil
import tempfile
import uuid
from pathlib import Path

import cv2
import numpy as np
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone, translation
from django.utils.translation import gettext as _

from accounts.services import audit
from catalog.models import FileCleanup, NowPhoto
from scanner.services import images

logger = logging.getLogger("catalog")

MAX_SIDE = 2000  # the photo of today, reduced
WORK_SIDE = 1200  # images compared to find the alignment
RATIO = 0.8  # Lowe's ratio test for feature matches
ORB_FEATURES = 5000
RANSAC_PIXELS = 5.0
MAX_ROTATION = 30  # degrees: a bigger turn is no longer «the same spot»
MAX_SCALE = 3.0
POINTS = ("then_now", 15)  # once per old photo and user, for an aligned photo
IMAGE_TYPES = ("image/jpeg", "image/png", "image/webp", "image/heic", "image/heif")
VIDEO_SIDE = 1280
VIDEO_FPS = 25


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


def _new_key(suffix="jpg"):
    return f"now/{uuid.uuid4().hex}.{suffix}"


def incoming_path(name):
    root = Path(settings.NOW_INCOMING_DIR).resolve()
    target = (root / name).resolve()
    if not name or target.parent != root:
        raise ValueError(f"Invalid incoming name: {name!r}")
    return target


def path(key):
    root = (Path(settings.PHOTOS_DIR) / "now").resolve()
    target = (Path(settings.PHOTOS_DIR) / key).resolve()
    if not key.startswith("now/") or root not in target.parents:
        raise ValueError(f"Invalid now key: {key!r}")
    return target


def _keys(now):
    return [key for key in (now.original_key, now.aligned_key, now.share_key, now.video_key) if key]


def delete_files(key):
    """A stored file and its thumbnails (worker, from FileCleanup)."""
    path(key)  # validates
    if key.endswith(".jpg"):
        images.delete_photo_files(key)
    else:
        path(key).unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Web
# ---------------------------------------------------------------------------


def _exif(source):
    """(date taken or None, (latitude, longitude) or None) from the EXIF of an upload."""
    from PIL import Image

    def degrees(values, ref):
        d, m, s = (float(v) for v in values)
        value = d + m / 60 + s / 3600
        return -value if ref in ("S", "W") else value

    try:
        with Image.open(source) as image:
            exif = image.getexif()
            taken = exif.get_ifd(0x8769).get(36867) or exif.get(306)
            gps = exif.get_ifd(0x8825)
    except Exception:
        return None, None
    date = None
    if taken:
        try:
            date = datetime.datetime.strptime(str(taken)[:10], "%Y:%m:%d").date()
        except ValueError:
            date = None
    position = None
    try:
        if gps and 2 in gps and 4 in gps:
            position = (degrees(gps[2], gps.get(1, "N")), degrees(gps[4], gps.get(3, "E")))
    except (TypeError, ValueError, ZeroDivisionError):
        position = None
    return date, position


def receive(user, photo, uploaded):
    """A photo of today for `photo`: checked, left for the worker, recorded."""
    if uploaded is None:
        raise ValidationError(_("Haz o elige una foto."))
    if uploaded.size > settings.THEN_NOW_MAX_UPLOAD_MB * 1024 * 1024:
        raise ValidationError(
            _("La foto es demasiado grande: como mucho %(max)s MB.")
            % {"max": settings.THEN_NOW_MAX_UPLOAD_MB}
        )
    content_type = (uploaded.content_type or "").split(";")[0].lower()
    if not content_type.startswith("image/"):
        raise ValidationError(_("Ese fichero no es una foto."))
    suffix = Path(uploaded.name or "").suffix.lower() or ".jpg"
    name = f"{uuid.uuid4().hex}{suffix}"
    target = incoming_path(name)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("wb") as handle:
        for chunk in uploaded.chunks():
            handle.write(chunk)
    taken, position = _exif(target)
    try:
        with transaction.atomic():
            now = NowPhoto.objects.create(
                photo=photo,
                author=user,
                incoming_name=name,
                taken_at=taken or timezone.localdate(),
                latitude=position[0] if position else None,
                longitude=position[1] if position else None,
            )
            audit.log(user, "now_photo.create", photo, now_photo=now.pk)
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return now


def can_change(user, now):
    return user.is_catalog_admin or now.author_id == user.pk


def _check_points(points, width, height):
    if not isinstance(points, list) or len(points) != 4:
        raise ValidationError(_("Marca cuatro puntos en cada foto."))
    checked = []
    for x, y in points:
        x, y = float(x), float(y)
        if not (0 <= x <= width and 0 <= y <= height):
            raise ValidationError(_("Los puntos tienen que estar dentro de la foto."))
        checked.append([round(x, 1), round(y, 1)])
    return checked


def request_manual(user, now, then_points, now_points):
    """Align by hand with 4 points of the old photo and their 4 in the photo of today."""
    if not can_change(user, now):
        raise PermissionDenied
    if not now.original_key:
        raise ValidationError(_("La foto de hoy aún se está preparando."))
    original = cv2.imread(str(path(now.original_key)))
    if original is None:
        raise ValidationError(_("La foto de hoy aún se está preparando."))
    then = _check_points(then_points, now.photo.width, now.photo.height)
    today = _check_points(now_points, original.shape[1], original.shape[0])
    NowPhoto.objects.filter(pk=now.pk).update(
        manual_points={"then": then, "now": today}, status=NowPhoto.Status.PROCESSING, error=""
    )
    audit.log(user, "now_photo.align", now.photo, now_photo=now.pk)


def delete(user, now):
    if not can_change(user, now):
        raise PermissionDenied
    photo, author = now.photo, now.author
    with transaction.atomic():
        audit.log(user, "now_photo.delete", photo, now_photo=now.pk, author=now.author_id)
        FileCleanup.objects.bulk_create(
            [FileCleanup(kind=FileCleanup.Kind.NOW, name=key) for key in _keys(now)]
        )
        incoming = now.incoming_name
        now.delete()
    if incoming:
        incoming_path(incoming).unlink(missing_ok=True)
    _award_or_revoke(author, photo)


def queue_photo_files(photo):
    """The files of the photos of today of `photo`, when it is deleted."""
    tasks = []
    for now in NowPhoto.objects.filter(photo=photo):
        tasks += [FileCleanup(kind=FileCleanup.Kind.NOW, name=key) for key in _keys(now)]
        if now.incoming_name:
            incoming_path(now.incoming_name).unlink(missing_ok=True)
    return tasks


def locate(admin, now):
    """Put the old photo's location on the map with the GPS of the photo of today."""
    from catalog.services import locations

    location = now.photo.location
    if location is None or location.is_placed or now.latitude is None:
        raise ValidationError(_("No hay posición que usar."))
    locations.place_location(admin, location, now.latitude, now.longitude)


def ready_for(photo):
    return list(
        NowPhoto.objects.filter(photo=photo, status=NowPhoto.Status.READY).select_related("author")
    )


def labels(now):
    """(«Antes · 1979», «Ahora · 2026»)."""
    photo = now.photo
    then = (
        _("Antes · %(year)s") % {"year": photo.date_value.year} if photo.date_value else _("Antes")
    )
    today = _("Ahora · %(year)s") % {"year": (now.taken_at or now.created_at.date()).year}
    return then, today


def _award_or_revoke(author, photo):
    from gamification.models import ScoreEvent
    from gamification.services import scoring

    if author is None:
        return
    aligned = NowPhoto.objects.filter(
        photo=photo,
        author=author,
        status=NowPhoto.Status.READY,
        alignment__in=[NowPhoto.Alignment.AUTO, NowPhoto.Alignment.MANUAL],
    )
    if aligned.exists():
        scoring.safe(scoring.award)(author, POINTS[0], POINTS[1], photo)
    else:
        ScoreEvent.objects.filter(
            user=author, reason=POINTS[0], ref_type="catalog.photo", ref_id=str(photo.pk)
        ).delete()


# ---------------------------------------------------------------------------
# Alignment
# ---------------------------------------------------------------------------


def _reduce(image, side):
    scale = min(1.0, side / max(image.shape[:2]))
    if scale < 1:
        image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    return image, scale


def _features(image):
    """Equalized grey: an old photo may be sepia or faded."""
    grey = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    grey = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(grey)
    # ORB: AKAZE left OpenCV's main module in 5.x, and ORB needs nothing else.
    return cv2.ORB_create(nfeatures=ORB_FEATURES).detectAndCompute(grey, None)


def reasonable(matrix):
    """No turn of more than 30° nor change of scale of more than 3×."""
    if matrix is None or not np.isfinite(matrix).all() or abs(matrix[2, 2]) < 1e-9:
        return False
    matrix = matrix / matrix[2, 2]
    affine = matrix[:2, :2]
    scale = math.sqrt(abs(np.linalg.det(affine)))
    angle = math.degrees(math.atan2(affine[1, 0], affine[0, 0]))
    return 1 / MAX_SCALE <= scale <= MAX_SCALE and abs(angle) <= MAX_ROTATION


def find_alignment(then_image, now_image):
    """Homography (3×3) taking the photo of today onto the old one, or None."""
    then_small, then_scale = _reduce(then_image, WORK_SIDE)
    now_small, now_scale = _reduce(now_image, WORK_SIDE)
    then_points, then_descriptors = _features(then_small)
    now_points, now_descriptors = _features(now_small)
    if then_descriptors is None or now_descriptors is None:
        return None
    matcher = cv2.BFMatcher(cv2.NORM_HAMMING)
    pairs = matcher.knnMatch(now_descriptors, then_descriptors, k=2)
    good = [m for m, *rest in pairs if rest and m.distance < RATIO * rest[0].distance]
    if len(good) < settings.THEN_NOW_MIN_INLIERS:
        return None
    source = np.float32([now_points[m.queryIdx].pt for m in good])
    target = np.float32([then_points[m.trainIdx].pt for m in good])
    small, mask = cv2.findHomography(source, target, cv2.RANSAC, RANSAC_PIXELS)
    if small is None or mask is None or int(mask.sum()) < settings.THEN_NOW_MIN_INLIERS:
        return None
    full = (
        np.diag([1 / then_scale, 1 / then_scale, 1.0])
        @ small
        @ np.diag([now_scale, now_scale, 1.0])
    )
    full = full / full[2, 2]
    return full if reasonable(full) else None


def fit_matrix(now_size, then_size):
    """No alignment: the photo of today only scaled and centred in the old frame."""
    (nw, nh), (tw, th) = now_size, then_size
    scale = min(tw / nw, th / nh)
    return np.array(
        [[scale, 0, (tw - nw * scale) / 2], [0, scale, (th - nh * scale) / 2], [0, 0, 1.0]]
    )


def warp(now_image, matrix, then_size):
    """The photo of today in the old frame; what falls outside is a blur of itself."""
    width, height = then_size
    aligned = cv2.warpPerspective(now_image, matrix, (width, height), flags=cv2.INTER_LINEAR)
    covered = cv2.warpPerspective(
        np.full(now_image.shape[:2], 255, np.uint8), matrix, (width, height)
    )
    background = cv2.resize(now_image, (width, height), interpolation=cv2.INTER_AREA)
    background = cv2.GaussianBlur(background, (0, 0), max(width, height) / 40)
    mask = cv2.GaussianBlur(covered, (0, 0), 2)[..., None].astype(np.float32) / 255
    return (aligned * mask + background * (1 - mask)).astype(np.uint8)


# ---------------------------------------------------------------------------
# Sharing
# ---------------------------------------------------------------------------


def _font(size):
    from PIL import ImageFont

    try:
        return ImageFont.truetype(str(settings.VIDEO_FONT_PATH), size)
    except OSError:
        return ImageFont.load_default(size=size)


def _labelled(image, text):
    """The image with its label («Antes · 1979») on a dark band at the bottom."""
    from PIL import Image, ImageDraw

    picture = Image.fromarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB))
    size = max(18, picture.height // 18)
    band = int(size * 1.8)
    canvas = Image.new("RGB", (picture.width, picture.height + band), (17, 17, 17))
    canvas.paste(picture, (0, 0))
    draw = ImageDraw.Draw(canvas)
    font = _font(size)
    width = draw.textlength(text, font=font)
    draw.text(
        ((picture.width - width) / 2, picture.height + (band - size) / 2 - size * 0.1),
        text,
        font=font,
        fill=(255, 255, 255),
    )
    return cv2.cvtColor(np.array(canvas), cv2.COLOR_RGB2BGR)


def share_image(then_image, aligned, texts):
    """Both photos, side by side (one above the other when they are landscape)."""
    then_image, _s = _reduce(then_image, 1400)
    aligned = cv2.resize(aligned, (then_image.shape[1], then_image.shape[0]))
    first, second = _labelled(then_image, texts[0]), _labelled(aligned, texts[1])
    landscape = then_image.shape[1] > then_image.shape[0]
    gap = 12
    if landscape:
        spacer = np.full((gap, first.shape[1], 3), 17, np.uint8)
        return np.vstack([first, spacer, second])
    spacer = np.full((first.shape[0], gap, 3), 17, np.uint8)
    return np.hstack([first, spacer, second])


def share_video(then_image, aligned, target):
    """6.5 s: the old photo, a wipe to today's, a pause, a fade back to the old one."""
    from videos.services.canvas import Canvas
    from videos.services.encoder import Encoder

    then_image, _s = _reduce(then_image, VIDEO_SIDE)
    height, width = (then_image.shape[0] // 2) * 2, (then_image.shape[1] // 2) * 2
    then_image = cv2.resize(then_image, (width, height))
    aligned = cv2.resize(aligned, (width, height))
    frames = []
    hold, wipe, fade = VIDEO_FPS, int(VIDEO_FPS * 2), int(VIDEO_FPS * 1.5)
    frames += [then_image] * hold
    for index in range(wipe):
        x = int(width * (index + 1) / wipe)
        frame = then_image.copy()
        frame[:, :x] = aligned[:, :x]
        cv2.line(frame, (min(x, width - 1), 0), (min(x, width - 1), height), (255, 255, 255), 3)
        frames.append(frame)
    frames += [aligned] * hold
    for index in range(fade):
        alpha = (index + 1) / fade
        frames.append(cv2.addWeighted(then_image, alpha, aligned, 1 - alpha, 0))
    frames += [then_image] * hold
    with Encoder(target, Canvas(width, height), VIDEO_FPS, len(frames) / VIDEO_FPS) as encoder:
        for frame in frames:
            encoder.write(frame)
        encoder.finish(timeout=120)


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------


def _store(image, key):
    images.save_photo(image, key)
    images.make_thumbnails(key)


def _prepare(now):
    """The photo of today straightened (EXIF orientation), reduced and without EXIF."""
    from PIL import Image, ImageOps

    source = incoming_path(now.incoming_name)
    with Image.open(source) as picture:
        picture = ImageOps.exif_transpose(picture).convert("RGB")
        image = cv2.cvtColor(np.array(picture), cv2.COLOR_RGB2BGR)
    image, _s = _reduce(image, MAX_SIDE)
    key = _new_key()
    _store(image, key)  # written again by OpenCV: no EXIF, no GPS
    return image, key


def _process(now):
    photo = now.photo
    # original on purpose (best-version-everywhere.md)
    then_image = cv2.imread(str(images.photo_path(photo.file_name)))
    if then_image is None:
        raise ValueError("the old photo is missing")
    updates = {}
    if now.incoming_name:
        now_image, key = _prepare(now)
        updates["original_key"] = key
    else:
        now_image = cv2.imread(str(path(now.original_key)))
        if now_image is None:
            raise ValueError("the photo of today is missing")
    then_size = (then_image.shape[1], then_image.shape[0])
    if now.manual_points:
        matrix = cv2.getPerspectiveTransform(
            np.float32(now.manual_points["now"]), np.float32(now.manual_points["then"])
        )
        alignment = NowPhoto.Alignment.MANUAL
    else:
        matrix = find_alignment(then_image, now_image)
        alignment = NowPhoto.Alignment.AUTO if matrix is not None else NowPhoto.Alignment.NONE
        if matrix is None:
            matrix = fit_matrix((now_image.shape[1], now_image.shape[0]), then_size)
    aligned = warp(now_image, matrix, then_size)
    aligned_key, share_key, video_key = _new_key(), _new_key(), _new_key("mp4")
    _store(aligned, aligned_key)
    with translation.override(settings.LANGUAGE_CODE):
        texts = labels(now)
    _store(share_image(then_image, aligned, texts), share_key)
    with tempfile.TemporaryDirectory() as work:
        video = Path(work) / "then-now.mp4"
        try:
            share_video(then_image, aligned, video)
            target = path(video_key)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(video, target)
        except Exception:
            logger.exception("event=now_video_failed now=%s", now.pk)
            video_key = ""
    old = [key for key in (now.aligned_key, now.share_key, now.video_key) if key]
    updates.update(
        aligned_key=aligned_key,
        share_key=share_key,
        video_key=video_key,
        homography=[[round(float(v), 8) for v in row] for row in matrix],
        alignment=alignment,
        manual_points=None,
        incoming_name="",
        status=NowPhoto.Status.READY,
        error="",
    )
    return updates, old


def process_pending(limit=3):
    """Worker job: align the photos of today received or re-aligned by hand."""
    done = 0
    for now in NowPhoto.objects.filter(status=NowPhoto.Status.PROCESSING).select_related(
        "photo", "author"
    )[:limit]:
        try:
            updates, old = _process(now)
        except Exception:
            logger.exception("event=now_photo_failed now=%s", now.pk)
            with translation.override(settings.LANGUAGE_CODE):
                error = _("No se ha podido preparar la foto de hoy.")
            NowPhoto.objects.filter(pk=now.pk).update(status=NowPhoto.Status.FAILED, error=error)
            continue
        incoming = now.incoming_name
        NowPhoto.objects.filter(pk=now.pk).update(**updates)
        FileCleanup.objects.bulk_create(
            [FileCleanup(kind=FileCleanup.Kind.NOW, name=key) for key in old]
        )
        if incoming:
            incoming_path(incoming).unlink(missing_ok=True)
        _award_or_revoke(now.author, now.photo)
        done += 1
        logger.info("event=now_photo_ready now=%s alignment=%s", now.pk, updates["alignment"])
    return done


def ghost_edges(photo):
    """PNG of the old photo's edges (Canny), white on transparent, to frame with."""
    source = images.thumb_path(photo.file_name, 1600)
    if not source.exists():
        source = images.photo_path(photo.file_name)
    image = cv2.imread(str(source))
    if image is None:
        return None
    grey = cv2.GaussianBlur(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), (5, 5), 0)
    median = float(np.median(grey))
    edges = cv2.Canny(grey, int(max(0, 0.66 * median)), int(min(255, 1.33 * median)))
    edges = cv2.dilate(edges, np.ones((2, 2), np.uint8))
    rgba = np.zeros((*edges.shape, 4), np.uint8)
    rgba[..., :3] = 255
    rgba[..., 3] = edges
    ok, buffer = cv2.imencode(".png", rgba)
    return buffer.tobytes() if ok else None
