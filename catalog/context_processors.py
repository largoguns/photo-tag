from django.conf import settings

from accounts.services.users import avatar_face_id

# Pages under the «Galería» destination: photos and the «Eventos» screen with its pages.
GALLERY_NAMES = ("gallery", "photo_detail", "events", "event_detail", "event_type_detail")


def navigation(request):
    """Values the app shell (top bar, avatar, push prompt) needs on every page."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {"nav_shell": False}
    avatar_face = avatar_face_id(user)
    level = None
    if user.is_player:
        from gamification.services.levels import level_for
        from gamification.services.scoring import total

        level = level_for(total(user))
    push_key = settings.VAPID_PUBLIC_KEY if settings.VAPID_PRIVATE_KEY else ""
    from catalog.services import questions, vetoes

    return {
        # Image URLs change with the user's vetoes, so cached images are not reused.
        "image_key": vetoes.image_key(user),
        # Questions waiting for this user (avatar menu, spec 5.17).
        "nav_questions": questions.pending_count(user),
        # Navigation is hidden until the generic password has been replaced.
        "nav_shell": not user.must_change_password,
        "nav_avatar_face_id": avatar_face,
        "nav_level": level,  # belt ring around the avatar (collaborators only)
        "nav_initial": (user.get_display_name()[:1] or "?").upper(),
        "nav_push_key": push_key,
        "nav_scanner": bool(settings.SCANNER_URL),
        "gallery_names": GALLERY_NAMES,
    }
