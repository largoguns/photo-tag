"""Event page: the photos of one event (accepted type + description) and its videos."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.decorators.http import require_POST

from accounts.permissions import admin_required
from catalog import colorize_admin_views
from catalog.models import EventType

EVENTS_PER_PAGE = 60


def _with_events(photos):
    """Photos with their events loaded (the cards name them)."""
    from django.db.models import prefetch_related_objects

    prefetch_related_objects(photos, "events__event_type")
    return photos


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
    from catalog import presenters
    from catalog.services import event_people, vetoes

    protagonists = event_people.existing(event_type, found.title)
    is_admin = request.user.is_catalog_admin
    return render(
        request,
        "catalog/event_detail.html",
        {
            # The persons the event belongs to («Boda de Luis y Ana»), without vetoed ones.
            "protagonists": [p for p in protagonists if not vetoes.is_vetoed(request.user, p)],
            "subjects": protagonists,
            "people_json": presenters.people_json(user=request.user) if is_admin else None,
            "event_type": event_type,
            "description": found.title,
            "photos": _with_events(event_source.in_order(found.photos + found.duplicates)),
            "year_from": years[0] if years else None,
            "year_to": years[-1] if years else None,
            "videos": listing.for_event(event_type, found.title),
            "rename_types": _rename_types(event_type) if is_admin else None,
            # Colorize the monochrome photos of the event (docs/spec/colorize.md 4.3).
            "colorize_batch": (
                colorize_admin_views.batch_form_context(
                    found.photos + found.duplicates,
                    found.title,
                    {"event_type": event_type.pk, "d": found.title},
                    request.user,
                )
                if is_admin
                else None
            ),
            # Restore them (docs/spec/restore.md).
            "restore_batch": (
                colorize_admin_views.restore_form_context(
                    found.photos + found.duplicates,
                    found.title,
                    {"event_type": event_type.pk, "d": found.title},
                    request.user,
                )
                if is_admin
                else None
            ),
        },
    )


def _rename_types(current):
    """Event types offered when renaming: the accepted ones, and always the current one."""
    from catalog.services import voting

    return list(voting.event_types() | EventType.objects.filter(pk=current.pk))


@require_POST
@admin_required
def event_rename(request, type_pk):
    """«Cambiar nombre»: another description (and type) for every photo of the event."""
    from catalog.services import events as events_service

    event_type = get_object_or_404(EventType, pk=type_pk)
    description = (request.POST.get("d") or "").strip()
    new_type_id = request.POST.get("event_type", "")
    new_type = get_object_or_404(EventType, pk=new_type_id) if new_type_id.isdigit() else event_type
    back = events_service.EventRow(event_type, description).url
    try:
        from catalog.services import event_people

        renamed = events_service.rename(
            request.user,
            event_type,
            description,
            new_type,
            request.POST.get("description", ""),
            event_people.from_form(request.POST, new_type, request.user),
        )
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect(back)
    if renamed.merged:
        total = renamed.photos + renamed.merged
        messages.success(
            request,
            ngettext(
                "Evento renombrado. Ya había otro con ese nombre y ahora son uno solo, "
                "con %(count)d foto.",
                "Evento renombrado. Ya había otro con ese nombre y ahora son uno solo, "
                "con %(count)d fotos.",
                total,
            )
            % {"count": total},
        )
    else:
        messages.success(request, _("Evento renombrado."))
    if renamed.skipped:
        messages.warning(
            request,
            ngettext(
                "%(count)d foto no se ha cambiado: ya tenía otro evento de ese tipo.",
                "%(count)d fotos no se han cambiado: ya tenían otro evento de ese tipo.",
                renamed.skipped,
            )
            % {"count": renamed.skipped},
        )
    return redirect(renamed.url)


TYPE_PREVIEW_PHOTOS = 24  # the rest are in the gallery filtered by the type


def event_type_detail(request, pk):
    """Theme page: an event type over the years, its videos and its latest photos."""
    from django.db.models import F, Max, Min

    from catalog.models import Photo
    from videos.services import listing

    event_type = get_object_or_404(EventType, pk=pk)
    photos = Photo.objects.visible().with_event_type(event_type)
    years = photos.exclude(date_value__isnull=True).aggregate(
        first=Min("date_value"), last=Max("date_value")
    )
    preview = photos.order_by(F("date_value").desc(nulls_last=True), "-pk")
    return render(
        request,
        "catalog/event_type_detail.html",
        {
            "event_type": event_type,
            "photos": _with_events(list(preview[:TYPE_PREVIEW_PHOTOS])),
            "photo_count": photos.count(),
            "year_from": years["first"].year if years["first"] else None,
            "year_to": years["last"].year if years["last"] else None,
            "videos": listing.for_event_type(event_type, request.user),
        },
    )
