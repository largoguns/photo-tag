"""The actions that change a photo's image, faces or geometry wait while a crop, a rotation
or a reprocessing is being applied (catalog/services/photo_work.py): they would act on a
geometry about to change."""

from functools import wraps
from urllib.parse import urlencode

from django.contrib import messages
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme

from catalog.models import EyeFixJob, Face, Photo, PhotoVariant
from catalog.services import photo_work

BUSY_STATUS = 409


def by_photo(pk=None, **kwargs):
    return Photo.objects.select_related("scan").filter(pk=pk).first()


def by_face(face_pk=None, **kwargs):
    face = Face.objects.filter(pk=face_pk).only("photo_id").first()
    return by_photo(face.photo_id) if face else None


def by_variant(pk=None, **kwargs):
    variant = PhotoVariant.objects.filter(pk=pk).only("photo_id").first()
    return by_photo(variant.photo_id) if variant else None


def by_eye_job(pk=None, **kwargs):
    job = EyeFixJob.objects.filter(pk=pk).select_related("variant").first()
    return by_photo(job.variant.photo_id) if job else None


def refused(request, photo):
    """409 with the editing workspace and the message (HTMX, whatever the request was
    aimed at), or back to the photo being edited."""
    messages.error(request, photo_work.refused_text())
    if request.headers.get("HX-Request") == "true":
        from catalog.views import _render_photo

        response = _render_photo(request, photo, status=BUSY_STATUS)
        response["HX-Retarget"] = "#photo-workspace"
        response["HX-Reswap"] = "outerHTML"
        return response
    url = request.POST.get("next") or request.GET.get("next")
    if not (
        url
        and url_has_allowed_host_and_scheme(
            url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        )
    ):
        query = {"edit": "1"}
        from catalog.views import PHOTO_NAV_KEY

        if PHOTO_NAV_KEY in request.session:
            query["g"] = request.session[PHOTO_NAV_KEY]
        url = f"{reverse('photo_detail', args=[photo.pk])}?{urlencode(query)}"
    return redirect(url)


def refuse_while_busy(photo_of=by_photo):
    """On POST, refuse while the photo (found with `photo_of` from the URL's arguments)
    has work pending. Put it under the permission decorators."""

    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if request.method == "POST":
                photo = photo_of(**kwargs)
                if photo is not None and photo_work.photo_busy(photo):
                    return refused(request, photo)
            return view(request, *args, **kwargs)

        return wrapped

    return decorator
