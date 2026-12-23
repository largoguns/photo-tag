"""Event page: the photos of one event (accepted type + description) and its videos."""

from urllib.parse import quote, urlencode

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.decorators.http import require_POST

from accounts.permissions import admin_required
from catalog import colorize_admin_views
from catalog.models import EventType, Photo

EVENTS_PER_PAGE = 60


def _with_events(photos, user):
    """Photos with their events loaded (the cards name them) and the faces' focal point
    (catalog/services/focal.py), which keeps faces in the 4:3 card."""
    from django.db.models import prefetch_related_objects

    from catalog.services import focal

    prefetch_related_objects(photos, "events__event_type")
    return focal.annotate(photos, user)


def events(request):
    """«Eventos»: every event and event type, to reach their pages and videos."""
    from catalog.services import events as events_service

    query = request.GET.get("q", "").strip()
    type_id = request.GET.get("type", "")
    chosen_type = EventType.objects.filter(pk=type_id).first() if type_id.isdigit() else None
    all_events, all_types = events_service.collect()
    rows = events_service.filter_events(all_events, query, chosen_type)
    types = events_service.filter_types(all_types, query)
    page = Paginator(rows, EVENTS_PER_PAGE).get_page(request.GET.get("page"))
    events_service.frame_covers([*page, *types], request.user)
    return render(
        request,
        "catalog/events.html",
        {
            "page": page,
            "types": types,
            "type_chips": [row.event_type for row in all_types if row.event_count],
            "chosen_type": chosen_type,
            "query": query,
            "has_events": bool(all_events),
            "params": request.GET,
        },
    )


def event_descriptions(request):
    """The existing events of a type, for the description box of the event forms (HTMX).
    `photo` is optional: batch tagging has several."""
    from catalog.services import event_search, vetoes

    # `event_type`: the name of the form's select, which htmx sends as it is.
    type_id = request.GET.get("type") or request.GET.get("event_type", "")
    event_type = EventType.objects.filter(pk=type_id).first() if type_id.isdigit() else None
    photo = None
    photo_id = request.GET.get("photo", "")
    if photo_id:
        photo = get_object_or_404(
            Photo.objects.select_related("scan"), pk=photo_id if photo_id.isdigit() else 0
        )
        if not photo.scan.reviewed and not request.user.is_catalog_admin:
            raise Http404
    options = event_search.options(event_type, request.user, photo) if event_type else []
    return render(
        request,
        "catalog/_event_description_options.html",
        {"options": options, "image_key": vetoes.image_key(request.user)},
    )


def event_detail(request, type_pk):
    from catalog.services import event_order
    from videos.services import listing
    from videos.services.sources import event as event_source

    event_type = get_object_or_404(EventType, pk=type_pk)
    description = (request.GET.get("d") or "").strip()
    found = event_source.select(event_type, description)
    if not found.photos and not found.duplicates:
        raise Http404
    years = found.years
    from catalog import presenters
    from catalog.services import avatars, covers, event_people, vetoes

    protagonists = event_people.existing(event_type, found.title)
    # The persons the event belongs to («Boda de Luis y Ana»), without vetoed ones, each
    # with the face of their page for the chip.
    shown = [p for p in protagonists if not vetoes.is_vetoed(request.user, p)]
    faces = avatars.avatar_faces([p.pk for p in shown])
    for person in shown:
        person.face_id = faces.get(person.pk)
    is_admin = request.user.is_catalog_admin
    everything = found.photos + found.duplicates
    colorize_batch = (
        # Colorize the monochrome photos of the event (docs/spec/colorize.md 4.3).
        colorize_admin_views.batch_form_context(
            everything, found.title, {"event_type": event_type.pk, "d": found.title}, request.user
        )
        if is_admin
        else None
    )
    restore_batch = (
        # Restore them (docs/spec/restore.md).
        colorize_admin_views.restore_form_context(
            everything, found.title, {"event_type": event_type.pk, "d": found.title}, request.user
        )
        if is_admin
        else None
    )
    rename_types = _rename_types(event_type) if is_admin else None
    # Opened from the memory of the day (docs/spec/home.md): its photo leads the cover and
    # the back arrow goes to Inicio.
    # Newest year first, grouped by year (docs/spec/event-detail-redesign.md).
    photo_groups = event_order.for_display(everything)
    lead = request.GET.get("photo", "")
    lead = next((p for p in everything if str(p.pk) == lead), None) if lead.isdigit() else None
    # Photos that may also be of this event (docs/spec/event-matching.md, 3.2).
    from catalog.services import event_candidates

    candidates = event_candidates.decorate(
        event_candidates.find(event_type, found.title, [p.pk for p in found.photos], request.user)
    )
    return render(
        request,
        "catalog/event_detail.html",
        {
            "protagonists": shown,
            "cover_photos": covers.cover_images(
                covers.cover_photos(found.photos, first=lead), request.user
            ),
            "from_memory": request.GET.get("from") == "memory",
            # Its photos open to move only through the event (docs/spec/home.md).
            "photo_query": urlencode({"g": urlencode({"event": event_type.pk, "d": found.title})}),
            "subjects": protagonists,
            "people_json": presenters.people_json(user=request.user) if is_admin else None,
            "event_type": event_type,
            "description": found.title,
            "photos": _with_events(event_order.flatten(photo_groups), request.user),
            "photo_groups": photo_groups,
            "year_from": years[0] if years else None,
            "year_to": years[-1] if years else None,
            "meta": _facts_line(years, len(everything)),
            "video_url": reverse("new_event_video", args=[event_type.pk])
            + f"?d={quote(found.title)}",
            "videos": listing.for_event(event_type, found.title),
            "rename_types": rename_types,
            "colorize_batch": colorize_batch,
            "restore_batch": restore_batch,
            # «Administrar ▾» (docs/spec/event-detail-redesign.md, 3).
            "admin_actions": (
                admin_actions(rename_types, colorize_batch, restore_batch) if is_admin else []
            ),
            # «B/N» marks: monochrome photos without a colour version, for administrators.
            "mono_ids": _monochrome_ids(everything) if is_admin else set(),
            "candidates": candidates,
            "image_key": vetoes.image_key(request.user),
        },
    )


def _candidate_ids(request):
    return [int(v) for v in request.POST.getlist("photo") if v.isdigit()]


@require_POST
def event_candidates_add(request, type_pk):
    """«Añadir N al evento»: one EVENT proposal per ticked photo, through the votes as always
    (an administrator's are saved at once); a catch-all event is replaced."""
    from catalog.services import moments

    event_type = get_object_or_404(EventType, pk=type_pk)
    description = (request.POST.get("d") or "").strip()
    back = reverse("event_detail", args=[type_pk]) + f"?d={quote(description)}"
    ids = _candidate_ids(request)
    first = Photo.objects.visible().filter(pk__in=ids).order_by("pk").first()
    if first is None:
        return redirect(back)
    try:
        result = moments.create_for_moment(request.user, first, ids, event_type, description)
    except ValidationError as error:
        messages.error(request, " ".join(error.messages))
        return redirect(back)
    count = len(result.proposed)
    messages.success(
        request,
        ngettext(
            "Propuesto el evento para %(count)s foto.",
            "Propuesto el evento para %(count)s fotos.",
            count,
        )
        % {"count": count},
    )
    return redirect(back)


@require_POST
def event_candidates_skip(request, type_pk):
    """«No son de este evento»: the ticked photos are not suggested to it again."""
    from catalog.services import event_candidates

    event_type = get_object_or_404(EventType, pk=type_pk)
    description = (request.POST.get("d") or "").strip()
    event_candidates.skip(request.user, event_type, description, _candidate_ids(request))
    messages.success(request, _("No se volverán a sugerir para este evento."))
    return redirect(reverse("event_detail", args=[type_pk]) + f"?d={quote(description)}")


def _facts_line(years, count):
    """«1984–2002 · 17 fotos»: under the title on phones, after the chips on desktop."""
    parts = []
    if years:
        first, last = years[0], years[-1]
        parts.append(str(first) if first == last else f"{first}–{last}")
    parts.append(ngettext("%(counter)s foto", "%(counter)s fotos", count) % {"counter": count})
    return " · ".join(parts)


def admin_actions(rename_types, colorize_batch, restore_batch):
    """The actions of the «Administrar» menu that are available, in their order: each one
    opens its sheet. `tone` picks the colours of its icon (accent-* in app.css)."""
    actions = []
    if rename_types:
        actions.append(
            {
                "key": "rename",
                "title": _("Cambiar nombre"),
                "help": _("Tipo, nombre y de quién es"),
                "icon": "edit",
                "tone": "primary",
                "sheet": "sheet-rename",
            }
        )
    count = (colorize_batch or {}).get("batch_count")
    if count:
        actions.append(
            {
                "key": "colorize",
                "title": ngettext(
                    "Colorear %(counter)s monocroma", "Colorear %(counter)s monocromas", count
                )
                % {"counter": count},
                "help": _("Las fotos en blanco y negro o sepia"),
                "icon": "palette",
                "tone": "tertiary",
                "sheet": "sheet-colorize-batch",
            }
        )
    restore = restore_batch or {}
    count = restore.get("batch_count") or restore.get("ai_count")
    if count:
        actions.append(
            {
                "key": "restore",
                "title": ngettext(
                    "Restaurar %(counter)s foto", "Restaurar %(counter)s fotos", count
                )
                % {"counter": count},
                "help": _("Arañazos, motas y colores apagados"),
                "icon": "wand_stars",
                "tone": "amber",
                "sheet": "sheet-restore-batch",
            }
        )
    return actions


def _monochrome_ids(photos):
    """Pks of the monochrome photos (sepia, grey or tinted) that have no colour version."""
    from catalog.models import PhotoVariant
    from catalog.services.colorize_jobs import MONOCHROME

    ids = [photo.pk for photo in photos if photo.color_mode in MONOCHROME]
    coloured = set(
        PhotoVariant.objects.filter(photo_id__in=ids, kind=PhotoVariant.Kind.COLORIZED).values_list(
            "photo_id", flat=True
        )
    )
    return set(ids) - coloured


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
            "photos": _with_events(list(preview[:TYPE_PREVIEW_PHOTOS]), request.user),
            "photo_count": photos.count(),
            "year_from": years["first"].year if years["first"] else None,
            "year_to": years["last"].year if years["last"] else None,
            "videos": listing.for_event_type(event_type, request.user),
        },
    )
