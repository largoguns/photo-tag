"""What an image shows while it loads (docs/spec/ui.md, «Imágenes»).

Every photo keeps the average colour of the image shown by default (`ph_color`) and a
16 px preview as a WebP data URI (`ph_hint`, ≤ 600 bytes). Both come from the 400 px
thumbnail, never from the original, and are made again by the worker whenever
`image_version` changes (`ph_version` remembers which version they belong to).

A photo with faces of a vetoed person keeps only the colour: a 16 px preview shows no
one, but this way no exception to the vetoes is needed.
"""

import base64
import colorsys
import io
import logging

from django.db.models import F, Q
from PIL import Image

from catalog.models import Face, Photo
from catalog.services import thumbnails
from scanner.services import images

logger = logging.getLogger("catalog")

HINT_SIZE = 16
HINT_QUALITY = 40
HINT_MAX_BYTES = 600
SATURATION = 0.8
BATCH = 50
NIGHTLY_LIMIT = 500


def average_color(image):
    """`#rrggbb` of the mean colour of a PIL image, with its saturation toned down."""
    r, g, b = image.convert("RGB").resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))
    h, s, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
    r, g, b = colorsys.hsv_to_rgb(h, s * SATURATION, v)
    return "#{:02x}{:02x}{:02x}".format(*(round(c * 255) for c in (r, g, b)))


def tiny_preview(image):
    """`data:image/webp;base64,…` of a 16 px (long side) copy, ≤ HINT_MAX_BYTES, or ""."""
    small = image.convert("RGB")
    small.thumbnail((HINT_SIZE, HINT_SIZE), Image.Resampling.LANCZOS)
    for quality in (HINT_QUALITY, 25, 10):
        buffer = io.BytesIO()
        small.save(buffer, "WEBP", quality=quality, method=6)
        uri = "data:image/webp;base64," + base64.b64encode(buffer.getvalue()).decode()
        if len(uri) <= HINT_MAX_BYTES:
            return uri
    return ""


def has_vetoed_faces(photo):
    """Whether some face of `photo` belongs to a person somebody vetoed."""
    return (
        Face.objects.filter(photo_id=photo.pk, person__vetoes__isnull=False)
        .exclude(status__in=[Face.Status.REMOVED, Face.Status.REJECTED])
        .exists()
    )


def compute(photo):
    """Make `photo`'s colour and preview from its 400 px thumbnail and save them.

    Returns False when the thumbnail is missing (it is queued for the worker, and the
    photo is left without placeholder until the nightly pass).
    """
    path = images.thumb_path(photo.file_name, 400)
    color, hint = "", ""
    if path.exists():
        with Image.open(path) as image:
            image.load()
            color = average_color(image)
            hint = "" if has_vetoed_faces(photo) else tiny_preview(image)
    else:
        thumbnails.queue(photo=photo)
    Photo.objects.filter(pk=photo.pk).update(
        ph_color=color, ph_hint=hint, ph_version=photo.image_version
    )
    photo.ph_color, photo.ph_hint, photo.ph_version = color, hint, photo.image_version
    return bool(color)


def _run(photos):
    made = 0
    for photo in photos:
        try:
            made += compute(photo)
        except Exception:
            logger.exception("event=placeholder_failed photo=%s", photo.pk)
            # Never stuck on one photo: mark it done for this version.
            Photo.objects.filter(pk=photo.pk).update(ph_version=photo.image_version)
    return made


def stale():
    """Photos whose placeholder is missing or belongs to an older image."""
    return Photo.objects.filter(Q(ph_version__isnull=True) | ~Q(ph_version=F("image_version")))


def refresh_stale(limit=BATCH):
    """Worker: new photos and photos whose image changed (rotation, crop, corners)."""
    photos = list(stale().only("pk", "file_name", "image_version").order_by("-pk")[:limit])
    made = _run(photos)
    if made:
        logger.info("event=placeholders_refreshed count=%d", made)
    return made


def backfill(missing=False, limit=None):
    """Make the placeholders of every photo, or only those without a colour (`missing`)."""
    photos = Photo.objects.only("pk", "file_name", "image_version").order_by("pk")
    if missing:
        photos = photos.filter(ph_color="")
    if limit:
        photos = photos[:limit]
    return _run(photos.iterator(chunk_size=200))


def nightly():
    return backfill(missing=True, limit=NIGHTLY_LIMIT)


def forget_hints(person):
    """`person` has just been vetoed: their photos keep only the colour."""
    return Photo.objects.filter(faces__person=person).exclude(ph_hint="").update(ph_hint="")
