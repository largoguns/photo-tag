from django.conf import settings

from accounts.services.users import avatar_face_id

# Pages under the «Galería» destination: photos, «Eventos» and «Anécdotas» with their pages.
# The left menu's item lit on each screen (desktop-layout.md, 1.1): its section, also on
# the screens that hang from it (cropping a photo is still the gallery).
GALLERY_NAMES = (
    "gallery",
    "photo_detail",
    "events",
    "event_detail",
    "event_type_detail",
    "anecdote_list",
    "anecdote_detail",
    "crop_photo",
    "now_align",
)
SCAN_NAMES = ("scan", "admin_review_queue", "add_scan_photo")
# Administration outside /admin/: users, the audit log and the videos' and music's admin.
ADMIN_NAMES = ("user_list", "user_create", "user_edit", "audit")
ADMIN_PREFIXES = ("/admin/", "/videos/admin/")


def nav_section(request, scanner):
    """«scan» or «admin» when the screen belongs to the «Administración» part of the menu;
    "" otherwise (the other items are lit by their own names)."""
    match = getattr(request, "resolver_match", None)
    name = match.url_name if match else ""
    if name in SCAN_NAMES:
        return "scan" if scanner else "admin"
    if name in ADMIN_NAMES or request.path.startswith(ADMIN_PREFIXES):
        return "admin"
    return ""


# Pages where the window of what's new waits for the next normal page (whats-new.md):
# signing in, the forced password change, scanning and recording a story. The immersive
# view and «antes y ahora» leave the app shell out, the window with it.
WHATS_NEW_SKIPPED = (
    "login",
    "password_change_forced",
    "scan",
    "story_create",
    "story_edit",
    "now_new",
    "whats_new",
)


# Celebrations (docs/spec/celebrations.md) wait in the same places, and during a quiz game
# (the views say so with request.celebration_waits; its results page shows them).
CELEBRATION_SKIPPED = WHATS_NEW_SKIPPED


def celebration_context(request, user, shell):
    """The full-screen celebration of a new level or badge, on a normal full page. Only
    collaborators score: one query for them, none for anyone else."""
    match = getattr(request, "resolver_match", None)
    if (
        not shell
        or not user.is_player
        or getattr(request, "htmx_partial", False)
        or request.headers.get("HX-Request") == "true"
        or getattr(request, "celebration_waits", False)
        or (match is not None and match.url_name in CELEBRATION_SKIPPED)
    ):
        return {}
    from gamification.services import celebrations

    if not celebrations.has_pending(user):
        return {}
    from gamification.celebration_views import context_for

    window = context_for(user)
    return {"celebration_window": window} if window else {}


def whats_new_context(request, user, shell):
    """Unseen entries: a dot in the menu for everyone, the window for collaborators."""
    from phototag import whats_new

    if user.whats_new_seen >= whats_new.latest_seq():
        return {}
    context = {"whats_new_dot": True}
    match = getattr(request, "resolver_match", None)
    if (
        shell
        and user.is_player
        and not getattr(request, "htmx_partial", False)
        and request.headers.get("HX-Request") != "true"
        and (match is None or match.url_name not in WHATS_NEW_SKIPPED)
    ):
        unseen = whats_new.unseen(user)
        context["whats_new_window"] = {
            "entries": unseen[: whats_new.WINDOW_MAX],
            "more": max(0, len(unseen) - whats_new.WINDOW_MAX),
            "seq": whats_new.latest_seq(),
        }
    return context


ADMIN_ALERTS_SECONDS = 300


def _level_label(level):
    """«Nivel 12 · Marrón ★»."""
    if level is None:
        return ""
    from django.utils.text import capfirst
    from django.utils.translation import gettext as _

    from gamification.services.levels import BELTS, belt_of, stars_text

    belt, stars = belt_of(level.number)
    colour = f"{capfirst(BELTS[belt - 1])} {stars_text(stars)}".strip()
    return _("Nivel %(number)s · %(belt)s") % {"number": level.number, "belt": colour}


def admin_alert_count(user):
    """How many «Requiere atención» alerts an administrator has (beside «Administración»
    in the desktop drawer). Building them is not cheap, so the count is kept 5 minutes."""
    if not user.is_catalog_admin:
        return 0
    from django.core.cache import cache

    key = f"nav_admin_alerts:{user.pk}"
    count = cache.get(key)
    if count is None:
        from catalog.services import admin_home

        try:
            alerts, _blocks = admin_home.build(user)
            count = len(alerts)
        except Exception:  # never break a page for a badge
            count = 0
        cache.set(key, count, ADMIN_ALERTS_SECONDS)
    return count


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
        # The user's card at the bottom of the desktop drawer (desktop-layout.md, 1.1).
        "nav_level_label": _level_label(level),
        "nav_initial": (user.get_display_name()[:1] or "?").upper(),
        "nav_push_key": push_key,
        "nav_scanner": bool(settings.SCANNER_URL),
        # Browser events of the features (PhotoTag.track, docs/spec/feature-usage.md).
        "nav_usage": settings.USAGE_TRACKING,
        "gallery_names": GALLERY_NAMES,
        "nav_section": nav_section(request, bool(settings.SCANNER_URL)),
        # The desktop drawer folded into a rail by the user (nav-drawer-collapse.md): per
        # device, in a cookie app.js writes, so the first paint is already right.
        "nav_collapsed": request.COOKIES.get("nav_collapsed") == "1",
        **whats_new_context(request, user, not user.must_change_password),
        **celebration_context(request, user, not user.must_change_password),
    }
