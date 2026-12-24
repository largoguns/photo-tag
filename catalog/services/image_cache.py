"""Derived images that can be made again at any time, in /data/cache (fix-image-cache).

- ``faces/<face>-<version>[-u<user>k<vetoes>].jpg``: face avatars (240 px), cut from the
  version of the photo shown (its stamp is in the name, docs/spec/display.md). The suffix
  only when the user has vetoed someone in that photo (their faces are blurred).
- ``vetoed/<photo>-<image version>-<boxes>-u<user>k<vetoes>-<size>.jpg`` (``c<variant>-…``
  for colorized or restored versions): photos with the faces a user vetoed blurred.
- ``notify/<token hash>.jpg``: images of push notifications, deleted when their signed
  URL expires (notifications/services/images.py).

Files are written atomically (temporary file and rename), so two requests at once never
leave half a file. If the folder is deleted, or cannot be written, images are made on
demand as before. The worker deletes what no longer matches a current version and keeps
the folder under IMAGE_CACHE_MAX_MB, least recently used first.
"""

import hashlib
import logging
import os
import re
import threading
import time
from io import BytesIO
from pathlib import Path

from django.conf import settings
from PIL import Image

from catalog.services import display

logger = logging.getLogger("catalog")

AVATAR_SIZE = 240
AVATAR_MARGIN = 0.3  # around the face box, as a share of its larger side
TOUCH_AFTER_SECONDS = 24 * 3600  # how often a hit refreshes the date used by the cleanup
TEMP_MAX_AGE_SECONDS = 3600

FACE_NAME = re.compile(r"^(\d+)-(.+)\.(\d+)\.(\d+)\.(\d+)\.(\d+)(?:-u(\d+)k(\d+))?\.jpg$")
VETOED_NAME = re.compile(
    r"^(?:(?P<photo>\d+)-(?P<version>\d+)|(?P<stem>c(?P<variant>\d+)-\d+-.*))"
    r"-[0-9a-f]+-u(?P<user>\d+)k(?P<vetoes>\d+)-\w+\.jpg$"
)


def root():
    return Path(settings.CACHE_DIR)


def _write(target, data):
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{os.getpid()}-{threading.get_ident()}.tmp")
    try:
        temporary.write_bytes(data)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def _touch(target):
    try:
        if time.time() - target.stat().st_mtime > TOUCH_AFTER_SECONDS:
            os.utime(target)
    except OSError:
        pass


def get_or_create(relative, build):
    """The cached file at `relative`, made with `build()` (JPEG bytes) if missing.

    Returns its Path, or the bytes themselves when the cache cannot be written.
    """
    target = root() / relative
    if target.exists():
        _touch(target)
        return target
    data = build()
    try:
        _write(target, data)
    except OSError as exc:
        logger.warning("event=image_cache_write_failed path=%s error=%s", relative, exc)
        return data
    return target


# ---------------------------------------------------------------------------
# Face avatars
# ---------------------------------------------------------------------------


def face_version(face, stamp, user_key=""):
    """Version of a face avatar: changes when the photo or the face box changes, and
    with the user's vetoes (catalog.services.vetoes.image_key). `stamp`: the one of the
    version of the photo shown (display.stamp)."""
    return f"{stamp}.{face.x}.{face.y}.{face.w}.{face.h}{user_key}"


def _user_suffix(user, boxes):
    return f"-u{user.pk}k{user.veto_version}" if boxes else ""


def face_name(face, user=None, boxes=()):
    version = face_version(face, display.stamp(face.photo, user=user))
    return f"faces/{face.pk}-{version}{_user_suffix(user, boxes)}.jpg"


def render_face(face, boxes=(), user=None):
    """JPEG bytes of the square-ish crop around `face`, with `boxes` blurred. The box is
    relative to the photo: valid for any version that fits it."""
    from catalog.services import vetoes

    photo = face.photo
    with Image.open(display.path(photo, 1600, user=user)) as img:
        if boxes:
            img = vetoes.blur(img, boxes, photo.width)
        scale = img.width / photo.width
        margin = AVATAR_MARGIN * max(face.w, face.h)
        box = (
            max(0, (face.x - margin) * scale),
            max(0, (face.y - margin) * scale),
            min(img.width, (face.x + face.w + margin) * scale),
            min(img.height, (face.y + face.h + margin) * scale),
        )
        avatar = img.convert("RGB").crop(tuple(round(v) for v in box))
        avatar.thumbnail((AVATAR_SIZE, AVATAR_SIZE))
        buffer = BytesIO()
        avatar.save(buffer, "JPEG", quality=85)
    return buffer.getvalue()


def face_avatar(face, user=None, boxes=()):
    """The avatar of `face` as seen by `user` (Path in the cache, or bytes)."""
    return get_or_create(face_name(face, user, boxes), lambda: render_face(face, boxes, user))


def warm_faces(photo):
    """Worker: make the avatars of a photo's faces (without vetoes) after it is processed,
    rotated or cropped, so even the first visit is fast. Never fails the caller."""
    try:
        for face in photo.faces.all():
            face.photo = photo
            face_avatar(face)
    except Exception:
        logger.exception("event=image_cache_warm_failed photo=%s", photo.pk)


# ---------------------------------------------------------------------------
# Photos with vetoed faces blurred
# ---------------------------------------------------------------------------


def boxes_key(boxes):
    return hashlib.sha1(repr(sorted(map(tuple, boxes))).encode()).hexdigest()[:10]


def vetoed_name(stem, boxes, user, size):
    """stem: ``<photo>-<image version>`` or a version's stamp (display.Resolved.stem)."""
    return f"vetoed/{stem}-{boxes_key(boxes)}-u{user.pk}k{user.veto_version}-{size}.jpg"


def blurred(stem, path, boxes, photo_width, user, size):
    """`path` with `boxes` blurred, made once per user, vetoes and image version."""
    from catalog.services import vetoes

    return get_or_create(
        vetoed_name(stem, boxes, user, size),
        lambda: vetoes.blurred_jpeg(path, boxes, photo_width),
    )


# ---------------------------------------------------------------------------
# Cleanup (worker, daily)
# ---------------------------------------------------------------------------


def _files(folder):
    path = root() / folder
    return [entry for entry in path.iterdir() if entry.is_file()] if path.is_dir() else []


def _stale_faces(files, veto_versions):
    from catalog.models import Face

    parsed = {entry: FACE_NAME.match(entry.name) for entry in files}
    ids = {int(match[1]) for match in parsed.values() if match}
    current = {
        pk: ({str(version), stamp}, [str(value) for value in box])
        for pk, version, stamp, *box in Face.objects.filter(pk__in=ids).values_list(
            "pk", "photo__image_version", "photo__display_stamp", "x", "y", "w", "h"
        )
    }
    for entry, match in parsed.items():
        if not match:
            continue
        stamps, box = current.get(int(match[1]), ((), []))
        if match[2] not in stamps or list(match.groups()[2:6]) != box:
            yield entry
        elif match[7] and veto_versions.get(int(match[7])) != int(match[8]):
            yield entry


def _stale_vetoed(files, veto_versions):
    from catalog.models import Photo, PhotoVariant

    parsed = {entry: VETOED_NAME.match(entry.name) for entry in files}
    found = [match for match in parsed.values() if match]
    photos = dict(
        Photo.objects.filter(pk__in={int(m["photo"]) for m in found if m["photo"]}).values_list(
            "pk", "image_version"
        )
    )
    variants = {
        variant.pk: display.variant_stem(variant)
        for variant in PhotoVariant.objects.filter(
            pk__in={int(m["variant"]) for m in found if m["variant"]}
        )
    }
    for entry, match in parsed.items():
        if not match:
            continue
        if match["photo"]:
            current = photos.get(int(match["photo"])) == int(match["version"])
        else:
            current = variants.get(int(match["variant"])) == match["stem"]
        if not current or veto_versions.get(int(match["user"])) != int(match["vetoes"]):
            yield entry


def cleanup(now=None):
    """Delete entries that match no current version, leftovers of interrupted writes and,
    above IMAGE_CACHE_MAX_MB, the least recently used ones. Returns how many it deleted."""
    from accounts.models import User

    now = now or time.time()
    veto_versions = dict(User.objects.values_list("pk", "veto_version"))
    faces, vetoed, notify = _files("faces"), _files("vetoed"), _files("notify")
    doomed = set(_stale_faces(faces, veto_versions)) | set(_stale_vetoed(vetoed, veto_versions))
    # Images of push notifications: gone when their signed URL expires.
    ttl = settings.NOTIFY_IMAGE_TTL_HOURS * 3600
    doomed |= {entry for entry in notify if now - entry.stat().st_mtime > ttl}
    kept = []
    for entry in faces + vetoed + notify:
        if entry.name.startswith("."):
            if now - entry.stat().st_mtime > TEMP_MAX_AGE_SECONDS:
                doomed.add(entry)
        elif entry not in doomed:
            kept.append(entry)

    limit = settings.IMAGE_CACHE_MAX_MB * 1024 * 1024
    stats = sorted(((entry.stat(), entry) for entry in kept), key=lambda pair: pair[0].st_mtime)
    total = sum(stat.st_size for stat, _entry in stats)
    for stat, entry in stats:
        if total <= limit:
            break
        doomed.add(entry)
        total -= stat.st_size

    for entry in doomed:
        entry.unlink(missing_ok=True)
    if doomed:
        logger.info("event=image_cache_cleanup deleted=%d", len(doomed))
    return len(doomed)
