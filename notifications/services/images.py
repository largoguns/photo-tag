"""Images of the push notifications (docs/spec/rich-notifications.md).

The browser downloads a notification's image without PhotoTag's session, so each one is
served at /n/<token>.jpg, where the token is a Django signature (TimestampSigner with its
own salt) of what it shows, for whom: it only opens that image, for that user, and stops
working after NOTIFY_IMAGE_TTL_HOURS. The URL only travels inside the push message,
which is encrypted end to end.

Landscape 2:1 (1024 × 512), JPEG under 150 KB, kept in the image cache (/data/cache/
notify/). The faces that user vetoed are blurred as everywhere else. Anything that goes
wrong leaves the notification without an image, never without the notification.
"""

import hashlib
import logging
import time
from io import BytesIO

from django.conf import settings
from django.core import signing
from PIL import Image, ImageDraw, ImageFilter, ImageOps

logger = logging.getLogger("notifications")

SALT = "phototag.notify-image"
WIDTH, HEIGHT = 1024, 512
QUALITY = 82
MAX_BYTES = 150 * 1024
VIDEO, FACES, PHOTOS = "video", "faces", "photos"
KINDS = (VIDEO, FACES, PHOTOS)
MOSAIC = 3


def _signer():
    return signing.TimestampSigner(salt=SALT)


def ttl_seconds():
    return settings.NOTIFY_IMAGE_TTL_HOURS * 3600


def token(kind, ids, user, gone=False):
    data = {"k": kind, "o": [int(pk) for pk in ids][:MOSAIC], "u": user.pk}
    if gone:
        data["g"] = 1
    return _signer().sign_object(data, compress=True)


def read(value):
    """(data, seconds left) of a valid token, or None if it is expired or tampered with."""
    try:
        data = _signer().unsign_object(value, max_age=ttl_seconds())
        timestamp = signing.b62_decode(value.rsplit(":", 2)[-2])
    except (signing.BadSignature, ValueError, IndexError):
        return None
    if data.get("k") not in KINDS or not data.get("o") or not data.get("u"):
        return None
    left = int(timestamp + ttl_seconds() - time.time())
    return data, max(0, left)


def cache_name(value):
    return f"notify/{hashlib.sha1(value.encode()).hexdigest()[:24]}.jpg"


def url_for(kind, ids, user, gone=False):
    """URL of the image (made now, in the worker) or None when it cannot be made."""
    from django.urls import reverse

    ids = [pk for pk in ids if pk]
    if not ids:
        return None
    value = token(kind, ids, user, gone)
    try:
        ensure(value, {"k": kind, "o": ids[:MOSAIC], "u": user.pk, "g": int(gone)})
    except Exception:
        logger.exception("event=notify_image_failed kind=%s ids=%s", kind, ids)
        return None
    return reverse("notify_image", args=[value])


def ensure(value, data):
    """The cached file of a token (made if missing): Path, or bytes if it cannot be kept."""
    from catalog.services import image_cache

    return image_cache.get_or_create(cache_name(value), lambda: render(data))


# ---------------------------------------------------------------------------
# Drawing
# ---------------------------------------------------------------------------


def _jpeg(image):
    quality = QUALITY
    while True:
        buffer = BytesIO()
        image.convert("RGB").save(buffer, "JPEG", quality=quality, optimize=True, progressive=True)
        if buffer.tell() <= MAX_BYTES or quality <= 40:
            return buffer.getvalue()
        quality -= 10


def _cover(image, width, height, center=(0.5, 0.5)):
    """`image` cropped and scaled to fill width × height, keeping `center` (0–1) in view."""
    scale = max(width / image.width, height / image.height)
    resized = image.resize(
        (max(width, round(image.width * scale)), max(height, round(image.height * scale)))
    )
    cx, cy = center[0] * resized.width, center[1] * resized.height
    left = min(max(0, round(cx - width / 2)), resized.width - width)
    top = min(max(0, round(cy - height / 2)), resized.height - height)
    return resized.crop((left, top, left + width, top + height))


def _photo_image(photo, user):
    """The photo (1600 px thumbnail) with the faces `user` vetoed blurred."""
    from catalog.services import vetoes
    from scanner.services.images import photo_path, thumb_path

    source = thumb_path(photo.file_name, 1600)
    if not source.exists():
        source = photo_path(photo.file_name)
    with Image.open(source) as opened:
        image = opened.convert("RGB")
    boxes = vetoes.faces_to_blur(user, photo)
    if boxes:
        image = vetoes.blur(image, boxes, photo.width).convert("RGB")
    return image


def _faces_center(photo):
    """Centre (0–1) of the photo's faces, or its middle."""
    faces = list(photo.faces.filter(status="active").values_list("x", "y", "w", "h"))
    if not faces or not photo.width or not photo.height:
        return 0.5, 0.5
    xs = [x + w / 2 for x, _y, w, _h in faces]
    ys = [y + h / 2 for _x, y, _w, h in faces]
    return sum(xs) / len(xs) / photo.width, sum(ys) / len(ys) / photo.height


def _render_photos(ids, user):
    from catalog.models import Photo

    # Administrators also get the photos still waiting in the review queue (scan notices).
    photos = Photo.objects.active() if user.is_catalog_admin else Photo.objects.visible()
    photos = photos.in_bulk(ids)
    chosen = [photos[pk] for pk in ids if pk in photos][:MOSAIC]
    if not chosen:
        raise ValueError("no photos")
    canvas = Image.new("RGB", (WIDTH, HEIGHT), (20, 20, 24))
    width = WIDTH // len(chosen)
    for index, photo in enumerate(chosen):
        tile_width = WIDTH - width * index if index == len(chosen) - 1 else width
        tile = _cover(_photo_image(photo, user), tile_width, HEIGHT, _faces_center(photo))
        canvas.paste(tile, (width * index, 0))
    return canvas


def _render_video(ids):
    from videos.models import VideoJob
    from videos.services import storage

    job = VideoJob.objects.get(pk=ids[0])
    with Image.open(storage.path(job.thumbnail_key)) as opened:
        image = _cover(opened.convert("RGB"), WIDTH, HEIGHT)
    overlay = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    radius = 72
    cx, cy = WIDTH // 2, HEIGHT // 2
    draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=(0, 0, 0, 110))
    draw.ellipse(
        (cx - radius, cy - radius, cx + radius, cy + radius), outline=(255, 255, 255, 220), width=6
    )
    side = 56
    draw.polygon(
        [
            (cx - side * 0.4, cy - side * 0.6),
            (cx - side * 0.4, cy + side * 0.6),
            (cx + side * 0.65, cy),
        ],
        fill=(255, 255, 255, 230),
    )
    return Image.alpha_composite(image.convert("RGBA"), overlay)


def _render_faces(ids, user, gone):
    """Birthdays: each face centred on a very blurred copy of the first one's photo."""
    from catalog.models import Face
    from catalog.services.avatars import avatar_faces

    avatars = avatar_faces(ids)
    faces = Face.objects.select_related("photo").in_bulk(
        [avatars[pk] for pk in ids if pk in avatars]
    )
    chosen = [faces[avatars[pk]] for pk in ids if pk in avatars and avatars[pk] in faces][:MOSAIC]
    if not chosen:
        raise ValueError("no faces")
    first = _photo_image(chosen[0].photo, user)
    canvas = _cover(first, WIDTH, HEIGHT, _faces_center(chosen[0].photo)).filter(
        ImageFilter.GaussianBlur(28)
    )
    canvas = Image.blend(canvas, Image.new("RGB", canvas.size, (0, 0, 0)), 0.25)
    size = 340 if len(chosen) == 1 else 280 if len(chosen) == 2 else 240
    gap = 40
    total = len(chosen) * size + (len(chosen) - 1) * gap
    left = (WIDTH - total) // 2
    for index, face in enumerate(chosen):
        photo = face.photo
        image = first if index == 0 else _photo_image(photo, user)
        scale = image.width / photo.width
        margin = 0.45 * max(face.w, face.h)
        cx, cy = (face.x + face.w / 2) * scale, (face.y + face.h / 2) * scale
        half = (max(face.w, face.h) / 2 + margin) * scale
        crop = image.crop((round(cx - half), round(cy - half), round(cx + half), round(cy + half)))
        crop = crop.resize((size, size))
        mask = Image.new("L", (size, size), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
        x, y = left + index * (size + gap), (HEIGHT - size) // 2
        ring = Image.new("L", (size + 16, size + 16), 0)
        ImageDraw.Draw(ring).ellipse((0, 0, size + 15, size + 15), fill=255)
        canvas.paste((255, 255, 255), (x - 8, y - 8), ring)
        canvas.paste(crop, (x, y), mask)
    if gone:
        canvas = ImageOps.grayscale(canvas).convert("RGB")
    return canvas


def render(data):
    """JPEG bytes of a token's image."""
    from accounts.models import User

    user = User.objects.get(pk=data["u"])
    kind, ids = data["k"], [int(pk) for pk in data["o"]]
    if kind == VIDEO:
        image = _render_video(ids)
    elif kind == FACES:
        image = _render_faces(ids, user, bool(data.get("g")))
    else:
        image = _render_photos(ids, user)
    return _jpeg(image)
