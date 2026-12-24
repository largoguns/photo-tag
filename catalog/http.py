"""Responses of the image views (docs/spec/security.md, images).

Images are always served by a view that requires a session, but the browser may keep
them: a URL that carries the current version (``?v=``) never changes its content, so it
is cached for a year (``immutable``); any other URL only for five minutes. Every image
has an ETag and a Last-Modified date so the browser can ask «has it changed?» and get
a 304 without the image being read or processed again.
"""

import hashlib
from pathlib import Path

from django.http import FileResponse, HttpResponse
from django.utils.cache import get_conditional_response
from django.utils.http import http_date

IMMUTABLE = "private, max-age=31536000, immutable"
SHORT = "private, max-age=300"


def etag(*parts):
    digest = hashlib.sha1("|".join(str(part) for part in parts).encode()).hexdigest()[:24]
    return f'"{digest}"'


def is_current(request, version):
    return request.GET.get("v") == version


def mark(response):
    """Image responses lose their Vary header (phototag.middleware.ImageVaryMiddleware)."""
    response.is_image = True
    return response


def image_response(
    request,
    *,
    version,
    tag_parts=(),
    path=None,
    body=None,
    mtime=None,
    short=False,
    content_type="image/jpeg",
):
    """Serve an image with its cache headers.

    version: the current version of the image; with it in ``?v=`` the response is
    immutable. path: the file to serve; body: a callable that returns the bytes (or a
    Path) and is only called when the browser does not have the image yet. mtime: the
    date for Last-Modified (by default, the file's). short: force the short cache (a
    stand-in image, e.g. another thumbnail size while the right one is being made).
    """
    if mtime is None and path is not None:
        mtime = path.stat().st_mtime
    tag = etag(version, *tag_parts, path.name if path is not None else "")
    last_modified = int(mtime) if mtime else None
    response = get_conditional_response(request, etag=tag, last_modified=last_modified)
    if response is None:
        source = body() if body is not None else path
        if isinstance(source, Path):
            response = FileResponse(source.open("rb"), content_type=content_type)
        else:
            response = HttpResponse(source, content_type=content_type)
    response["ETag"] = tag
    if last_modified:
        response["Last-Modified"] = http_date(last_modified)
    response["Cache-Control"] = SHORT if short or not is_current(request, version) else IMMUTABLE
    return mark(response)


def photo_image_response(request, *, photo, path, version, stem, size, stand_in=False, kind=""):
    """A photo or one of its variants: the file itself or, with faces the user vetoed,
    its blurred copy from the image cache (catalog/services/image_cache.py). `kind`: which
    version it is (catalog/services/display.py), part of the ETag."""
    from catalog.services import image_cache, vetoes

    boxes = vetoes.faces_to_blur(request.user, photo)
    body = None
    if boxes and stand_in:  # stand-ins are short-lived: never stored
        body = lambda: vetoes.blurred_jpeg(path, boxes, photo.width)  # noqa: E731
    elif boxes:
        body = lambda: image_cache.blurred(  # noqa: E731
            stem, path, boxes, photo.width, request.user, size
        )
    return image_response(
        request,
        version=version,
        tag_parts=(size, kind, image_cache.boxes_key(boxes) if boxes else ""),
        path=path,
        body=body,
        short=stand_in,
    )
