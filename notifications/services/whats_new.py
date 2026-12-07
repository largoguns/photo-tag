"""One push notification per release with what's new (docs/spec/whats-new.md).

The worker calls announce() when it starts (right after a deployment) and every few
minutes, so a release deployed at night is announced when the quiet hours end. What was
announced is kept in the database (WhatsNewState): a restart never repeats it.
"""

import logging

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext, ngettext

from accounts.models import Role
from notifications.models import NotificationSettings, PushSubscription, WhatsNewState
from notifications.services import push
from notifications.services.digest import in_quiet_hours
from phototag import whats_new

logger = logging.getLogger("notifications")

TAG = "phototag-whats-new"


def payload(entries, language, images=True):
    """The notification of `entries` (newest first) in `language`."""
    from django.templatetags.static import static

    from notifications.services import payloads

    with translation.override(language):
        newest = whats_new.text(entries[0]["title"], language)
        if len(entries) == 1:
            title = gettext("Novedad en PhotoTag: %(title)s") % {"title": newest}
            body = whats_new.text(entries[0]["body"], language)
        else:
            title = ngettext(
                "%(count)d novedad en PhotoTag",
                "%(count)d novedades en PhotoTag",
                len(entries),
            ) % {"count": len(entries)}
            body = newest
        url = reverse("whats_new")
        # The entry's own picture is a static file: no token needed.
        image = entries[0].get("image", {}).get("src") if images else None
        return payloads.build(
            "whats_new",
            body,
            url,
            TAG,
            heading=title,
            actions=[payloads.action("news", gettext("Ver novedades"), url)],
            image=static(image) if image else None,
        )


def recipients():
    """Collaborators who can get it: active, with a device and the preference on."""
    return (
        get_user_model()
        .objects.filter(role=Role.COLLABORATOR, is_active=True, must_change_password=False)
        .filter(push_subscriptions__isnull=False)
        .distinct()
    )


def announce(now=None):
    """Announce the entries newer than the last announced ones. Returns how many users
    got the notification."""
    now = now or timezone.now()
    state = WhatsNewState.load()
    latest = whats_new.latest_seq()
    if latest <= state.announced_seq:
        return 0
    if push.is_enabled() and in_quiet_hours(now):
        return 0  # the next pass, when the quiet hours end
    sent = 0
    if push.is_enabled():
        for user in recipients():
            prefs = NotificationSettings.for_user(user)
            if not prefs.whats_new:
                continue
            floor = max(state.announced_seq, user.whats_new_seen)
            entries = [entry for entry in reversed(whats_new.entries()) if entry["seq"] > floor]
            if not entries:
                continue  # already seen in the window
            delivered = False
            for subscription in PushSubscription.objects.filter(user=user):
                language = (subscription.language or "es")[:2]
                message = payload(entries, language, prefs.images)
                delivered = push.send(subscription, message) or delivered
            sent += delivered
    WhatsNewState.objects.filter(pk=state.pk).update(announced_seq=latest)
    logger.info("event=whats_new_announced seq=%d users=%d", latest, sent)
    return sent
