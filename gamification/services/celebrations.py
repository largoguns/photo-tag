"""Full-screen celebrations of a new level or badge (docs/spec/celebrations.md).

Created where the push is sent (scoring), shown once on the next normal page, or right
after the action that earned it (the HTMX response carries «HX-Trigger: celebration»,
see gamification/middleware.py), and marked seen when accepted. Collaborators only.
"""

import threading
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone
from django.utils.formats import number_format
from django.utils.translation import gettext as _

from gamification.models import Celebration, NewLevelsAnnouncement
from gamification.services.levels import MAX_LEVEL, belt_label, belt_of, level_for

Kind = Celebration.Kind
KEEP = timedelta(days=30)
MAX_ACHIEVEMENTS = 3

# Set when a celebration to show is created while answering a request: the middleware
# adds «HX-Trigger: celebration» to that response (no query on other requests).
_request = threading.local()


def start_request():
    _request.created_for = set()


def created_for(user_id):
    return user_id in getattr(_request, "created_for", ())


def _wants(user):
    from notifications.models import NotificationSettings

    return NotificationSettings.for_user(user).celebrations


def _created(celebration, user):
    """Shown unless the user turned it off; then it is kept as seen already."""
    if not _wants(user):
        Celebration.objects.filter(pk=celebration.pk).update(seen_at=timezone.now())
        return celebration
    created = getattr(_request, "created_for", None)
    if created is not None:
        created.add(user.pk)
    return celebration


def level(user, number, launch=False):
    """A new level: only the latest counts, so an unseen one of a lower level goes."""
    if not user.is_player:
        return None
    Celebration.objects.filter(user=user, kind=Kind.LEVEL, seen_at__isnull=True).delete()
    return _created(
        Celebration.objects.create(user=user, kind=Kind.LEVEL, level=number, launch=launch), user
    )


def achievement(user, code):
    if not user.is_player:
        return None
    return _created(Celebration.objects.create(user=user, kind=Kind.ACHIEVEMENT, code=code), user)


def level_lost(user, points):
    """Points taken back: an unseen celebration of a level no longer held goes."""
    Celebration.objects.filter(
        user=user, kind=Kind.LEVEL, seen_at__isnull=True, level__gt=level_for(points).number
    ).delete()


def pending(user, now=None):
    """(the celebrations to show in order, how many badges more). Unseen ones older than
    30 days are dropped, except the latest level."""
    if not user.is_player:
        return [], 0
    now = now or timezone.now()
    unseen = list(Celebration.objects.filter(user=user, seen_at__isnull=True))
    if not unseen:
        return [], 0
    old = [c for c in unseen if c.created_at < now - KEEP]
    levels = [c for c in unseen if c.kind == Kind.LEVEL]
    latest_level = max(levels, key=lambda c: (c.created_at, c.pk)) if levels else None
    drop = [c.pk for c in old if c is not latest_level]
    drop += [c.pk for c in levels if c is not latest_level and c.pk not in drop]
    if drop:
        Celebration.objects.filter(pk__in=drop).update(seen_at=now)
    badges = sorted(
        (c for c in unseen if c.kind == Kind.ACHIEVEMENT and c.pk not in drop),
        key=lambda c: (c.created_at, c.pk),
    )
    shown = ([latest_level] if latest_level else []) + badges[:MAX_ACHIEVEMENTS]
    return shown, max(0, len(badges) - MAX_ACHIEVEMENTS)


def has_pending(user):
    return user.is_player and Celebration.objects.filter(user=user, seen_at__isnull=True).exists()


def mark_seen(user, pk):
    """Only one's own; returns whether it was there."""
    return bool(
        Celebration.objects.filter(pk=pk, user=user, seen_at__isnull=True).update(
            seen_at=timezone.now()
        )
    )


# ---------------------------------------------------------------------------
# What the window shows
# ---------------------------------------------------------------------------


def _grade(badge):
    """«Grado 2 de 3» for badges in grades (the same name with more to reach)."""
    from gamification.services.achievements import BADGES

    same = sorted((b for b in BADGES if str(b.name) == str(badge.name)), key=lambda b: b.needed)
    if len(same) < 2:
        return ""
    return _("Grado %(grade)s de %(total)s") % {
        "grade": same.index(badge) + 1,
        "total": len(same),
    }


def screens(user, celebrations, more):
    """The content of each screen, in order."""
    from gamification.services.achievements import BY_CODE
    from gamification.services.scoring import total

    points = total(user)
    current = level_for(points)
    rows = []
    for index, celebration in enumerate(celebrations):
        last = index == len(celebrations) - 1
        row = {"celebration": celebration, "last": last, "more": more if last else 0}
        if celebration.kind == Kind.LEVEL:
            number = celebration.level
            belt, stars = belt_of(number)
            previous_belt, previous_stars = belt_of(max(1, number - 1))
            row.update(
                {
                    "kind": "level",
                    "number": number,
                    "name": level_for_number(number),
                    "belt": belt,
                    "previous_belt": previous_belt,
                    "stars": "★" * stars,
                    "new_star": stars > previous_stars,
                    "belt_label": belt_label(number),
                    "launch": celebration.launch,
                    "progress": _progress(current, points),
                }
            )
        else:
            badge = BY_CODE.get(celebration.code)
            if badge is None:
                continue
            row.update(
                {
                    "kind": "achievement",
                    "badge": badge,
                    "grade": _grade(badge),
                    "belt": current.belt,
                    "previous_belt": current.belt,
                }
            )
        rows.append(row)
    return rows


def level_for_number(number):
    from gamification.services.levels import LEVELS

    return LEVELS[number - 1][1]


def _progress(current, points):
    if current.number >= MAX_LEVEL:
        return _("Has llegado al nivel máximo")
    return _("%(points)s puntos · Siguiente: %(next)s, a %(at)s") % {
        "points": number_format(points, force_grouping=True),
        "next": current.next_name,
        "at": number_format(current.next_at, force_grouping=True),
    }


# ---------------------------------------------------------------------------
# The new levels (up to 21): one notice for whoever is above the 7th
# ---------------------------------------------------------------------------

OLD_MAX = 7


def announce_new_levels():
    """Once per collaborator above level 7 with the new thresholds: a push (preference «Mis
    niveles y logros») and a launch celebration with their level. Returns how many."""
    from django.contrib.auth import get_user_model

    from gamification.services import announcements
    from gamification.services.scoring import total

    sent = 0
    done = set(NewLevelsAnnouncement.objects.values_list("user_id", flat=True))
    for user in get_user_model().objects.filter(is_active=True).exclude(pk__in=done):
        if not user.is_player:
            continue
        current = level_for(total(user))
        if current.number <= OLD_MAX:
            continue
        NewLevelsAnnouncement.objects.create(user=user, level=current.number)
        announcements.new_levels(user, current)
        level(user, current.number, launch=True)
        sent += 1
    return sent


def progress_url():
    return reverse("profile") + "#setting-progress"
