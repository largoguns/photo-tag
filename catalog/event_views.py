"""Event page: the photos of one event (accepted type + description) and its videos."""

from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import get_object_or_404, render

from catalog.models import EventType

EVENTS_PER_PAGE = 60


def events(request):
    """«Eventos»: every event and event type, to reach their pages and videos."""
    from catalog.services import events as events_service

    query = request.GET.get("q", "").strip()
    type_id = request.GET.get("type", "")
    chosen_type = EventType.objects.filter(pk=type_id).first() if type_id.isdigit() else None
    all_events, all_types = events_service.collect()
    rows = events_service.filter_events(all_events, query, chosen_type)
    types = events_service.filter_types(all_types, query)
    return render(
        request,
        "catalog/events.html",
        {
            "page": Paginator(rows, EVENTS_PER_PAGE).get_page(request.GET.get("page")),
            "types": types,
            "type_chips": [row.event_type for row in all_types if row.event_count],
            "chosen_type": chosen_type,
            "query": query,
            "has_events": bool(all_events),
            "params": request.GET,
        },
    )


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


TYPE_PREVIEW_PHOTOS = 24  # the rest are in the gallery filtered by the type


def event_type_detail(request, pk):
    """Theme page: an event type over the years, its videos and its latest photos."""
    from django.db.models import F, Max, Min

    from catalog.models import Photo
    from videos.services import listing

    event_type = get_object_or_404(EventType, pk=pk)
    photos = Photo.objects.visible().filter(event_type=event_type)
    years = photos.exclude(date_value__isnull=True).aggregate(
        first=Min("date_value"), last=Max("date_value")
    )
    preview = photos.order_by(F("date_value").desc(nulls_last=True), "-pk")
    return render(
        request,
        "catalog/event_type_detail.html",
        {
            "event_type": event_type,
            "photos": list(preview[:TYPE_PREVIEW_PHOTOS]),
            "photo_count": photos.count(),
            "year_from": years["first"].year if years["first"] else None,
            "year_to": years["last"].year if years["last"] else None,
            "videos": listing.for_event_type(event_type),
        },
    )
