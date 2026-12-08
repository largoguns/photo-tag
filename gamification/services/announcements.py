"""Immediate push notification on a new level or badge (preference «Mis niveles y logros»)."""

import logging

from django.urls import reverse
from django.utils import translation
from django.utils.translation import gettext

from notifications.models import NotificationSettings, PushSubscription
from notifications.services import payloads, push

logger = logging.getLogger("gamification")

TAG = "phototag-progress"


def _send(user, make_body):
    if not push.is_enabled() or not NotificationSettings.for_user(user).achievements:
        return 0
    sent = 0
    for subscription in PushSubscription.objects.filter(user=user):
        try:
            with translation.override(subscription.language):
                # A new level or badge: «Retos» (docs/spec/rich-notifications.md).
                payload = payloads.build(
                    "challenge", make_body(), reverse("profile") + "#setting-progress", TAG
                )
            sent += push.send(subscription, payload)
        except Exception:  # a notification never breaks scoring
            logger.exception("event=progress_notification_failed user=%s", user.pk)
    return sent


def level_up(user, level):
    return _send(
        user,
        lambda: gettext("¡Has subido de nivel! Ahora eres %(level)s.") % {"level": level.name},
    )


def new_levels(user, level):
    """The one-off notice of the levels up to 21 (gamification.md)."""
    from gamification.services.levels import stars_text

    return _send(
        user,
        lambda: (
            gettext("¡Hay nuevos niveles! Con tus puntos ya eres nivel %(number)s · %(name)s")
            % {"number": level.number, "name": level.name}
            + (f" {stars_text(level.stars)}" if level.stars else "")
        ),
    )


def achievement(user, code):
    from gamification.services.achievements import BY_CODE

    badge = BY_CODE[code]
    return _send(
        user,
        lambda: (
            gettext("Nuevo logro: %(name)s · %(what)s")
            % {
                "name": badge.name,
                "what": badge.requirement,
            }
        ),
    )
