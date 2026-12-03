"""Every accepted event moves to PhotoEvent (docs/spec/multiple-events.md).

1. One PhotoEvent per photo with an event, linked to the latest accepted event proposal of
   the photo with that same value, if any.
2. Its protagonists move to it.
3. Open event proposals: if the photo has an event they become «replace» of it (that is
   what they meant until now); otherwise they stay «add».
4. Closed proposals stay «add», without a target.

Reversible only while every photo has at most one event.
"""

from django.db import migrations


def _key(description):
    return " ".join((description or "").split()).casefold()


def forward(apps, schema_editor):
    Photo = apps.get_model("catalog", "Photo")
    PhotoEvent = apps.get_model("catalog", "PhotoEvent")
    PhotoEventPerson = apps.get_model("catalog", "PhotoEventPerson")
    Proposal = apps.get_model("catalog", "Proposal")

    for photo in Photo.objects.filter(event_type__isnull=False).order_by("pk").iterator():
        key = _key(photo.event_description)
        accepted = Proposal.objects.filter(
            photo_id=photo.pk,
            kind="event",
            status="accepted",
            event_type_id=photo.event_type_id,
        ).order_by("-decided_at", "-pk")
        proposal = next(
            (p for p in accepted if _key((p.value or {}).get("description", "")) == key), None
        )
        when = (proposal and proposal.decided_at) or photo.catalog_changed_at or photo.created_at
        event = PhotoEvent.objects.create(
            photo_id=photo.pk,
            event_type_id=photo.event_type_id,
            description=photo.event_description,
            description_key=key,
            proposal=proposal,
            accepted_at=when,
        )
        PhotoEventPerson.objects.filter(photo_id=photo.pk).update(photo_event=event)
        Proposal.objects.filter(photo_id=photo.pk, kind="event", status="open").update(
            event_action="replace", target_event=event
        )
    # Protagonists of a photo whose event was already gone.
    PhotoEventPerson.objects.filter(photo_event__isnull=True).delete()


def backward(apps, schema_editor):
    Photo = apps.get_model("catalog", "Photo")
    PhotoEvent = apps.get_model("catalog", "PhotoEvent")
    PhotoEventPerson = apps.get_model("catalog", "PhotoEventPerson")

    seen = set()
    for event in PhotoEvent.objects.order_by("photo_id", "accepted_at", "pk").iterator():
        if event.photo_id in seen:
            raise RuntimeError(
                f"Photo {event.photo_id} has several events: it cannot go back to one."
            )
        seen.add(event.photo_id)
        Photo.objects.filter(pk=event.photo_id).update(
            event_type_id=event.event_type_id, event_description=event.description
        )
        PhotoEventPerson.objects.filter(photo_event=event).update(photo_id=event.photo_id)


class Migration(migrations.Migration):
    dependencies = [("catalog", "0032_photo_events")]

    operations = [migrations.RunPython(forward, backward)]
