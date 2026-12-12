"""Then and now (docs/spec/then-and-now.md): take the photo of today, compare, align by
hand, share and delete. The rules live in catalog/services/then_now.py."""

from urllib.parse import urlencode

import cv2
from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from accounts.permissions import admin_required
from catalog import presenters
from catalog.models import NowPhoto, Photo
from catalog.services import then_now
from catalog.views import IMAGE_CACHE, _safe_next
from scanner.services import images
from videos.http import ranged_file_response


def _now_url(photo, now=None, back=""):
    url = reverse("now_view", args=[photo.pk])
    query = {"now": now.pk} if now else {}
    if back:
        query["next"] = back
    return f"{url}?{urlencode(query)}" if query else url


def _back(request, photo):
    """Back to the photo as it was left (mode, filters, version): the `next` the photo
    page passes, kept across these screens."""
    return _safe_next(request, reverse("photo_detail", args=[photo.pk]))


def _given_back(request):
    """The `next` the photo page passed, to carry it on; "" without one."""
    return _safe_next(request, "")


def now_view(request, pk):
    """The comparator: the old photo and today's aligned, with a slider."""
    photo = get_object_or_404(Photo, pk=pk)
    found = list(NowPhoto.objects.filter(photo=photo).select_related("author"))
    visible = [
        n
        for n in found
        if n.status == NowPhoto.Status.READY or then_now.can_change(request.user, n)
    ]
    if not visible:
        return redirect("now_new", pk=photo.pk)
    chosen = next((n for n in visible if str(n.pk) == request.GET.get("now")), visible[0])
    if request.htmx_partial:  # polled while the worker aligns it
        response = HttpResponse(status=204)
        if chosen.status != NowPhoto.Status.PROCESSING:
            response["HX-Refresh"] = "true"
        return response
    then_label, now_label = then_now.labels(chosen)
    location = photo.location
    return render(
        request,
        "catalog/now_view.html",
        {
            "photo": photo,
            "now": chosen,
            "others": [n for n in visible if n.status == NowPhoto.Status.READY],
            "then_label": then_label,
            "now_label": now_label,
            "can_change": then_now.can_change(request.user, chosen),
            # Admins: the old photo's place has no position but today's photo has GPS.
            "locate": (
                request.user.is_catalog_admin
                and location is not None
                and not location.is_placed
                and chosen.latitude is not None
            ),
            "back_url": _back(request, photo),
            # The old photo as this user sees it (vetoed faces blurred).
            "before_src": presenters.stage_urls(photo, request.user)["1600"],
            "after_src": reverse("now_image", args=[chosen.pk, "aligned", "1600"])
            + f"?v={chosen.aligned_key[4:16]}",
        },
    )


def now_new(request, pk):
    """Take the photo of today: the camera with the old photo over it, or a file."""
    photo = get_object_or_404(Photo, pk=pk)
    if request.method == "POST":
        try:
            now = then_now.receive(request.user, photo, request.FILES.get("photo"))
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            url = reverse("now_new", args=[photo.pk])
            back = _given_back(request)
            return redirect(f"{url}?{urlencode({'next': back})}" if back else url)
        messages.success(request, _("Foto de hoy guardada. Se alinea en unos segundos."))
        return redirect(_now_url(photo, now, _given_back(request)))
    return render(
        request,
        "catalog/now_new.html",
        {
            "photo": photo,
            "max_mb": settings.THEN_NOW_MAX_UPLOAD_MB,
            "landscape": photo.width > photo.height,
            "back_url": _back(request, photo),
        },
    )


def now_ghost(request, pk):
    """Edges of the old photo, to frame the photo of today with them."""
    photo = get_object_or_404(Photo, pk=pk)
    data = then_now.ghost_edges(photo)
    if data is None:
        raise Http404
    response = HttpResponse(data, content_type="image/png")
    response["Cache-Control"] = IMAGE_CACHE
    return response


def now_image(request, pk, kind, size):
    """The files of a photo of today, only with a session (every view requires one)."""
    now = get_object_or_404(NowPhoto, pk=pk)
    key = {"original": now.original_key, "aligned": now.aligned_key, "share": now.share_key}.get(
        kind
    )
    if not key:
        raise Http404
    if size == "full":
        target = then_now.path(key)
    elif size in ("400", "1600"):
        target = images.thumb_path(key, int(size))
        if not target.exists():
            target = then_now.path(key)
    else:
        raise Http404
    if not target.exists():
        raise Http404
    response = FileResponse(target.open("rb"), content_type="image/jpeg")
    response["Cache-Control"] = IMAGE_CACHE
    if request.GET.get("download"):
        response["Content-Disposition"] = f'attachment; filename="antes-y-ahora-{now.photo_id}.jpg"'
    return response


def now_video(request, pk):
    now = get_object_or_404(NowPhoto, pk=pk)
    if not now.video_key:
        raise Http404
    target = then_now.path(now.video_key)
    if not target.exists():
        raise Http404
    return ranged_file_response(
        request,
        target,
        "video/mp4",
        filename=f"antes-y-ahora-{now.photo_id}.mp4",
        attachment=bool(request.GET.get("download")),
    )


def now_align(request, pk):
    """Align by hand: 4 points in the old photo and the same 4 in today's."""
    now = get_object_or_404(NowPhoto.objects.select_related("photo"), pk=pk)
    if not then_now.can_change(request.user, now):
        raise Http404
    if request.method == "POST":
        try:
            then_points = [[request.POST[f"t{i}x"], request.POST[f"t{i}y"]] for i in range(4)]
            now_points = [[request.POST[f"n{i}x"], request.POST[f"n{i}y"]] for i in range(4)]
            then_now.request_manual(request.user, now, then_points, now_points)
        except (KeyError, ValueError, ValidationError) as exc:
            messages.error(
                request,
                " ".join(exc.messages) if isinstance(exc, ValidationError) else _("Faltan puntos."),
            )
            return redirect("now_align", pk=now.pk)
        messages.success(request, _("Puntos guardados. Se vuelve a alinear en unos segundos."))
        return redirect(_now_url(now.photo, now))
    original = cv2.imread(str(then_now.path(now.original_key))) if now.original_key else None
    if original is None:
        raise Http404
    return render(
        request,
        "catalog/now_align.html",
        {
            "now": now,
            "photo": now.photo,
            "now_size": (original.shape[1], original.shape[0]),
            "align_data": {
                "then": {"width": now.photo.width, "height": now.photo.height},
                "now": {"width": original.shape[1], "height": original.shape[0]},
                "homography": now.homography,
            },
        },
    )


@require_POST
def now_delete(request, pk):
    now = get_object_or_404(NowPhoto.objects.select_related("photo"), pk=pk)
    photo = now.photo
    then_now.delete(request.user, now)  # PermissionDenied → 403
    messages.success(request, _("Foto de hoy borrada."))
    return redirect("photo_detail", pk=photo.pk)


@admin_required
@require_POST
def now_locate(request, pk):
    now = get_object_or_404(NowPhoto.objects.select_related("photo__location"), pk=pk)
    try:
        then_now.locate(request.user, now)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    else:
        messages.success(
            request,
            _("«%(place)s» ya está en el mapa.") % {"place": now.photo.location.name},
        )
    return redirect(_now_url(now.photo, now))
