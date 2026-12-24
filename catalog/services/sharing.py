"""Download/share several photos: a ZIP streamed with the standard library."""

import io
import zipfile

from django.conf import settings
from django.utils.translation import gettext

from catalog.models import Photo
from catalog.services import display
from scanner.services.images import photo_path

MAX_REQUESTED_IDS = 500


def parse_ids(raw):
    """'3,1,3,x' → [3, 1] (unique, in order)."""
    ids = []
    for part in str(raw or "").split(","):
        part = part.strip()
        if part.isdigit() and int(part) not in ids:
            ids.append(int(part))
    return ids[:MAX_REQUESTED_IDS]


def photos_for(ids):
    """Visible photos with their file on disk, in the requested order, at most SHARE_MAX_PHOTOS."""
    rows = Photo.objects.visible().filter(pk__in=ids).select_related("display_variant")
    found = {photo.pk: photo for photo in rows}
    photos = [found[pk] for pk in ids if pk in found and photo_path(found[pk].file_name).exists()]
    return photos[: settings.SHARE_MAX_PHOTOS]


def download_name(photo):
    """Readable file name: PhotoTag-1985-123.jpg (or with "sin-fecha")."""
    year = photo.date_value.year if photo.date_value else gettext("sin-fecha")
    return f"PhotoTag-{year}-{photo.pk}.jpg"


class _Sink(io.RawIOBase):
    """Write-only buffer that hands out what has been written so far."""

    def __init__(self):
        self.chunks = []

    def writable(self):
        return True

    def write(self, data):
        self.chunks.append(bytes(data))
        return len(data)

    def drain(self):
        chunks, self.chunks = self.chunks, []
        return b"".join(chunks)


def open_photo(photo, user=None, kind=None):
    """The JPEG of `photo` as `user` sees it, open for reading: its best version, or the one
    asked for (docs/spec/display.md), with the faces they vetoed blurred."""
    from catalog.services import vetoes

    source = display.path(photo, "full", kind, user=user)
    boxes = vetoes.faces_to_blur(user, photo) if user is not None else []
    if boxes:
        return io.BytesIO(vetoes.blurred_jpeg(source, boxes, photo.width, quality=95))
    return source.open("rb")


def zip_stream(photos, chunk_size=1024 * 1024, user=None):
    """Yield a ZIP of the photos piece by piece (JPEGs are stored, not recompressed).

    With `user`, photos with faces they vetoed go in blurred (docs/spec/vetoes.md).
    """
    sink = _Sink()
    with zipfile.ZipFile(sink, "w", compression=zipfile.ZIP_STORED) as archive:
        for photo in photos:
            with (
                open_photo(photo, user) as source,
                archive.open(download_name(photo), "w", force_zip64=True) as target,
            ):
                while chunk := source.read(chunk_size):
                    target.write(chunk)
                    yield sink.drain()
    yield sink.drain()
