"""Event page: the photos of one event (accepted type + description) and its videos."""

from django.http import Http404
from django.shortcuts import get_object_or_404, render

from catalog.models import EventType


def event_detail(request, type_pk):
    from videos.services import listing
    from videos.services.sources import event as event_source

    event_type = get_object_or_404(EventType, pk=type_pk)
    description = (request.GET.get("d") or "").strip()
    found = event_source.select(event_type, description)
    if not found.photos and not found.duplicates:
        raise Http404
    years = found.years
    return render(
        request,
        "catalog/event_detail.html",
        {
            "event_type": event_type,
            "description": found.title,
            "photos": event_source.in_order(found.photos + found.duplicates),
            "year_from": years[0] if years else None,
            "year_to": years[-1] if years else None,
            "videos": listing.for_event(event_type, found.title),
        },
    )
