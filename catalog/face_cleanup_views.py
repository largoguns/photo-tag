"""«Limpiar caras» (faces-cleanup): apply, undo and «Recuperar todas».

The mode itself is a state of the photo's edit view (?edit=1&panel=clean-faces), rendered
by views._render_photo; these views only change data and answer with the edit view
without the mode.
"""

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404
from django.utils.translation import ngettext
from django.views.decorators.http import require_POST

from accounts.permissions import admin_required
from catalog import presenters
from catalog.models import Photo
from catalog.services import face_cleanup

# The last cleanup of the session, for its «… caras quitadas · Deshacer» toast.
UNDO_KEY = "faces_clean_undo"


def _photo(pk):
    return get_object_or_404(Photo.objects.select_related("scan"), pk=pk)


def _answer(request, photo):
    """The edit view without the mode; with HTMX, the address loses ?panel= too."""
    from catalog.views import PHOTO_NAV_KEY, _after_action

    response = _after_action(request, photo)
    if request.htmx_partial:
        nav = request.session.get(PHOTO_NAV_KEY, "")
        response["HX-Replace-Url"] = presenters.here_url(photo, nav, editing=True)
    return response


def undo_toast(request, photo):
    """{count, entry} of this photo's cleanup just applied, shown once, while «Deshacer»
    can still undo it."""
    saved = request.session.get(UNDO_KEY)
    if not saved or saved.get("photo") != photo.pk:
        return None
    request.session.pop(UNDO_KEY, None)
    if face_cleanup.undoable(request.user, photo, saved.get("entry")) is None:
        return None
    return saved


@admin_required
@require_POST
def photo_faces_clean(request, pk):
    photo = _photo(pk)
    try:
        entry = face_cleanup.clean(request.user, photo, request.POST.getlist("keep"))
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return _answer(request, photo)
    request.session[UNDO_KEY] = {
        "photo": photo.pk,
        "entry": entry.pk,
        "count": len(entry.details["ignored"]),
    }
    return _answer(request, photo)


@admin_required
@require_POST
def photo_faces_clean_undo(request, pk):
    photo = _photo(pk)
    try:
        count = face_cleanup.undo(request.user, photo, request.POST.get("entry", ""))
    except PermissionDenied:
        if not request.htmx_partial:
            raise
        messages.error(request, face_cleanup.too_late_text())
        return _answer(request, photo)
    messages.success(
        request,
        ngettext("%(n)s cara recuperada.", "%(n)s caras recuperadas.", count) % {"n": count},
    )
    return _answer(request, photo)


@admin_required
@require_POST
def photo_faces_restore(request, pk):
    """«Recuperar todas» of Actividad → «Caras quitadas»."""
    photo = _photo(pk)
    count = face_cleanup.restore_all(request.user, photo)
    messages.success(
        request,
        ngettext("%(n)s cara recuperada.", "%(n)s caras recuperadas.", count) % {"n": count},
    )
    return _answer(request, photo)
