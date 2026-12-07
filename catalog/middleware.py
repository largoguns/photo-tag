"""Middleware of the catalog."""

import re
from collections import namedtuple

from catalog.services import image_cache, vetoes

PLACEHOLDER = re.compile(rb"__fv(\d+)__")
FILLED_TYPES = ("text/html", "application/json")
Box = namedtuple("Box", "x y w h")


class FaceVersionMiddleware:
    """Fill in the version of every face avatar URL of a response with one query.

    catalog.services.avatars.face_url leaves a placeholder: a page with a hundred avatars
    would otherwise need a hundred queries to know their photos and boxes.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if (
            getattr(response, "streaming", False)
            or not response.get("Content-Type", "").startswith(FILLED_TYPES)
            or b"__fv" not in response.content
        ):
            return response
        ids = {int(match) for match in PLACEHOLDER.findall(response.content)}
        versions = versions_for(ids, getattr(request, "user", None))
        response.content = PLACEHOLDER.sub(
            lambda match: versions.get(int(match[1]), "0").encode(), response.content
        )
        if response.has_header("Content-Length"):
            response["Content-Length"] = str(len(response.content))
        return response


def versions_for(face_ids, user):
    """{face_id: version} of the avatars of `face_ids` as seen by `user`."""
    from catalog.models import Face

    key = vetoes.image_key(user) if user is not None and user.is_authenticated else ""
    rows = Face.objects.filter(pk__in=face_ids).values_list(
        "pk", "x", "y", "w", "h", "photo__image_version"
    )
    return {
        pk: image_cache.face_version(Box(x, y, w, h), image_version, key)
        for pk, x, y, w, h, image_version in rows
    }
