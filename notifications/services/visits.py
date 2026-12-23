"""«La visita a Papá está lista para revisar» (docs/spec/visits.md, 6.4).

Sent once per visit, to whoever created it: they are waiting for it, so it is not one of
the digests, but it may be ready at night and then it waits for the morning.
"""

import logging

from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext

from catalog.models import Visit
from catalog.services import visits
from notifications.models import PushSubscription
from notifications.services import digest, payloads, push

logger = logging.getLogger("notifications")


def _payload(visit):
    body = gettext("La visita a %(name)s está lista para revisar.") % {
        "name": visits.name_of(visit)
    }
    url = reverse("visit_review", args=[visit.pk])
    return payloads.build("visit", body, url, f"phototag-visit-{visit.pk}")


def notify(visit):
    """To every device of its creator. Returns how many."""
    sent = 0
    for subscription in PushSubscription.objects.filter(user=visit.created_by):
        try:
            with translation.override(subscription.language):
                payload = _payload(visit)
            sent += push.send(subscription, payload)
        except Exception:  # one device must not leave the others without it
            logger.exception("event=visit_notification_failed visit=%s", visit.pk)
    return sent


def notify_ready(now=None):
    """Worker job: the visits ready since the last time, outside the quiet hours."""
    now = now or timezone.now()
    if digest.in_quiet_hours(now):
        return 0
    sent = 0
    ready = Visit.objects.filter(
        status=Visit.Status.REVIEW, notified_at__isnull=True, created_by__is_active=True
    )
    for visit in ready.select_related("created_by", "interviewee"):
        Visit.objects.filter(pk=visit.pk).update(notified_at=now)
        if push.is_enabled():
            sent += notify(visit)
    return sent
