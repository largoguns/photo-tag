"""Where the variants of photos (colorized versions) and their thumbnails live.

There is no federated object storage yet (docs/spec/colorize.md, section 12): variants go
to the photos volume (worker read-write, web read-only) under keys such as
``colorized/<sha256>.jpg``, with thumbnails like a photo's. This module is the only one
that knows about paths, so moving to an object storage only has to change it.
"""

import hashlib
import json
from pathlib import Path

from django.conf import settings
from django.db.models import Sum

from catalog.services import archive
from scanner.services import images

PREFIX = "colorized"
# Restored versions and the previews of the restore sheet (docs/spec/restore.md).
PREFIXES = (PREFIX, "restored", "previews", "trials")  # trials: ai_edit_trial


def key_for(data, prefix=PREFIX):
    return f"{prefix}/{hashlib.sha256(data).hexdigest()}.jpg"


# Previews of the restore sheet are temporary: on the local SSD with the scan previews
# (PREVIEWS_DIR), never in the archive (docs/spec/drive-storage.md).
LOCAL_PREFIX = "previews"


def path(key):
    if not key.startswith(tuple(f"{p}/" for p in PREFIXES)) or ".." in key:
        raise ValueError(f"Invalid variant key: {key!r}")
    if key.startswith(f"{LOCAL_PREFIX}/"):
        return Path(settings.PREVIEWS_DIR) / key.split("/", 1)[1]
    return images.photo_path(key)


def thumb_path(key, size):
    path(key)  # validates the key
    return images.thumb_path(key, size)


def store(data, prefix=PREFIX):
    """Write the JPEG bytes atomically, make its thumbnails; return (key, total bytes)."""
    key = key_for(data, prefix)
    if prefix != LOCAL_PREFIX:
        archive.ensure_writable()
    target = path(key)
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(f".{target.name}.partial")
    try:
        partial.write_bytes(data)
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)
    images.make_thumbnails(key, source=target)
    size = target.stat().st_size + sum(
        thumb_path(key, s).stat().st_size for s in settings.THUMBNAIL_SIZES
    )
    return key, size


# The conversation with Google's AI that made a restored version (docs/spec/ai-editing-gemini.md,
# «Restaurar y colorear»): beside its image, with the same name. Colorizing that version later
# continues the same conversation, like step 2 of the chat. Removed with the image
# (images.delete_photo_files).
CHAT_SUFFIX = ".chat.json"


def chat_path(key):
    return path(key).with_suffix(CHAT_SUFFIX)


def write_chat(key, data):
    target = chat_path(key)
    partial = target.with_name(f".{target.name}.partial")
    try:
        partial.write_text(json.dumps(data))
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)


def read_chat(key):
    """The conversation of a version's image, or None."""
    try:
        return json.loads(chat_path(key).read_text())
    except (OSError, ValueError):
        return None


def used_bytes():
    from catalog.models import PhotoVariant

    return PhotoVariant.objects.aggregate(total=Sum("size"))["total"] or 0
