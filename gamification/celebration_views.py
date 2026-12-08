"""The celebration window (docs/spec/celebrations.md): the next ones, and «seen»."""

from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_POST

from gamification.services import celebrations


def context_for(user):
    shown, more = celebrations.pending(user)
    if not shown or not _wanted(user):
        return None
    from accounts.services.users import avatar_face_id

    return {
        "screens": celebrations.screens(user, shown, more),
        "progress_url": celebrations.progress_url(),
        "avatar_face_id": avatar_face_id(user),
        "initials": "".join(part[:1] for part in user.get_display_name().split()[:2]).upper()
        or "?",
    }


def _wanted(user):
    from notifications.models import NotificationSettings

    return NotificationSettings.for_user(user).celebrations


def celebration_next(request):
    """The window with the pending celebrations (after an action that earned one)."""
    window = context_for(request.user) if request.user.is_player else None
    if window is None:
        return HttpResponse(status=204)
    return render(request, "gamification/_celebration.html", {"celebration_window": window})


@require_POST
def celebration_seen(request, pk):
    if not celebrations.mark_seen(request.user, pk):
        raise Http404
    return HttpResponse(status=204)
