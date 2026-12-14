"""Administration screens (spec section 5.5, screen 8)."""

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.decorators.http import require_POST

from accounts.permissions import admin_required
from accounts.services import audit, audit_catalog
from catalog import busy, presenters
from catalog.forms import EventTypeForm, MergePersonsForm, ThresholdsForm
from catalog.models import CatalogSettings, EventType, Location, Person, Photo, Scan
from catalog.services import admin_home as admin_home_service
from catalog.services import (
    catalog_review,
    event_people,
    event_type_ai,
    geo,
    life_dates,
    person_details,
    text_ai,
)
from catalog.services import locations as location_service
from catalog.services.persons import merge_persons


@admin_required
def honorifics(request):
    """People with a form of address inside the name ("Abuela Ana"): separate it into the
    honorific, one by one or all at once (spec 5.13)."""
    if request.method == "POST":
        pending = person_details.honorifics_in_names()
        chosen = request.POST.get("person", "")
        if chosen != "all":
            pending = [item for item in pending if str(item[0].pk) == chosen]
        done = 0
        for person, _honorific, _name in pending:
            try:
                person_details.separate_honorific(request.user, person)
            except ValidationError as exc:
                messages.error(request, f"{person}: {exc.messages[0]}")
            else:
                done += 1
        if done:
            messages.success(
                request,
                ngettext("%(count)s persona actualizada.", "%(count)s personas actualizadas.", done)
                % {"count": done},
            )
        return redirect("admin_honorifics")
    return render(
        request,
        "catalog/admin/honorifics.html",
        {"pending": person_details.honorifics_in_names()},
    )


@admin_required
def unlinked_events(request):
    """«Eventos sin protagonistas» (docs/spec/events.md): old free-text events of persons
    to link to their protagonists, one by one or all the suggested ones at once."""
    if request.method == "POST":
        return _unlinked_event_action(request)
    pending, reviewed = event_people.unlinked_events()
    suggested = [row for row in pending if row.suggested]
    return render(
        request,
        "catalog/admin/unlinked_events.html",
        {
            "pending": pending,
            "reviewed": reviewed,
            "suggested_events": len(suggested),
            "suggested_photos": sum(row.photo_count for row in suggested),
            "people_json": presenters.people_json(user=request.user),
        },
    )


def _unlinked_event_action(request):
    action = request.POST.get("action", "")
    if action == "link_all":
        count, photos = event_people.link_all_suggested(request.user)
        messages.success(
            request,
            ngettext(
                "%(count)s evento enlazado (%(photos)s fotos).",
                "%(count)s eventos enlazados (%(photos)s fotos).",
                count,
            )
            % {"count": count, "photos": photos},
        )
        return redirect("admin_unlinked_events")
    event_type = get_object_or_404(EventType, pk=request.POST.get("event_type", "0") or 0)
    description = request.POST.get("d", "")
    try:
        if action in ("skip", "unskip"):
            event_people.skip(request.user, event_type, description, undo=action == "unskip")
        elif action == "link":
            persons = event_people.from_form(request.POST, event_type, request.user)
            if not persons:  # «Enlazar» with the suggestion
                ids = [pk for pk in request.POST.getlist("suggested") if pk.isdigit()]
                found = Person.objects.in_bulk(ids)
                persons = [found[int(pk)] for pk in ids if int(pk) in found]
            linked = event_people.link(request.user, event_type, description, persons)
            messages.success(
                request,
                ngettext(
                    "«%(event)s»: %(count)s foto enlazada.",
                    "«%(event)s»: %(count)s fotos enlazadas.",
                    linked,
                )
                % {"event": description, "count": linked},
            )
        else:
            raise ValidationError(_("Acción no válida."))
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    return redirect("admin_unlinked_events")


def _videos_suspended():
    from videos.services import auto

    return settings.VIDEO_AUTO_ENABLED and auto.suspended()


@admin_required
def incoherent_dates(request):
    """Photos whose accepted date does not fit who is in them (docs/spec/life-dates.md):
    a wrong date or a wrong identity. Each one can be marked as reviewed."""
    from catalog.models import LifeDateReview

    if request.method == "POST":
        photo = get_object_or_404(Photo, pk=request.POST.get("photo"))
        LifeDateReview.objects.get_or_create(photo=photo, defaults={"reviewed_by": request.user})
        audit.log(request.user, "photo.dates_reviewed", photo)
        return redirect("admin_incoherent_dates")
    return render(
        request,
        "catalog/admin/incoherent_dates.html",
        {"rows": life_dates.incoherent_photos()},
    )


@admin_required
def admin_home(request):
    alerts, blocks = admin_home_service.build(request.user)
    return render(
        request,
        "catalog/admin/home.html",
        {"alerts": alerts, "blocks": blocks, "recent_audit": audit_catalog.recent(15)},
    )


@admin_required
def event_types(request):
    form = EventTypeForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        event_type = form.save()
        audit.log(request.user, "event_type.create", event_type, name=event_type.name)
        event_type_ai.queue_name_en(event_type)  # without English: the AI fills it in
        messages.success(
            request, _("Tipo de evento «%(name)s» creado.") % {"name": event_type.name}
        )
        return redirect("admin_event_types")
    return render(
        request,
        "catalog/admin/event_types.html",
        {
            "form": form,
            "event_types": EventType.objects.filter(is_provisional=False),
            "to_review": _with_example(catalog_review.pending_event_types()),
            "ai_suggest": text_ai.available(),
        },
    )


def _with_example(entries):
    entries = list(entries)
    for entry in entries:
        entry.example_photo = catalog_review.first_photo_id(entry)
    return entries


def _review(request, entry, back):
    """Accept (as typed or rewritten), reject or — events — turn into a location."""
    name = entry.name
    action = request.POST.get("action")
    try:
        if action == "accept":
            locality = request.POST.get("locality") if isinstance(entry, Location) else None
            accepted = catalog_review.accept(
                request.user, entry, request.POST.get("text", ""), locality=locality
            )
            messages.success(request, _("«%(name)s» aceptado.") % {"name": accepted.name})
        elif action == "reject":
            catalog_review.reject(request.user, entry)
            messages.success(request, _("«%(name)s» rechazado.") % {"name": name})
        elif action == "location" and isinstance(entry, EventType):
            location = catalog_review.to_location(request.user, entry)
            messages.success(
                request,
                _("«%(name)s» es ahora la ubicación «%(location)s».")
                % {"name": name, "location": location.name},
            )
        else:
            messages.error(request, _("Acción no válida."))
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    return redirect(back)


@admin_required
@require_POST
def event_type_review(request, pk):
    entry = get_object_or_404(EventType, pk=pk, is_provisional=True)
    return _review(request, entry, "admin_event_types")


@admin_required
@require_POST
def location_review(request, pk):
    entry = get_object_or_404(Location, pk=pk, is_provisional=True, merged_into__isnull=True)
    return _review(request, entry, "admin_locations")


@admin_required
def event_type_edit(request, pk):
    event_type = get_object_or_404(EventType, pk=pk)
    form = EventTypeForm(request.POST or None, instance=event_type)
    if request.method == "POST" and form.is_valid():
        form.save()
        details = {**form.cleaned_data}
        details["music_tags"] = [tag.name for tag in details.get("music_tags") or []]
        audit.log(request.user, "event_type.update", event_type, **details)
        messages.success(request, _("Tipo de evento actualizado."))
        return redirect("admin_event_types")
    return render(
        request,
        "catalog/admin/event_type_form.html",
        {"form": form, "event_type": event_type, "ai_suggest": text_ai.available()},
    )


SUGGEST_TEMPLATE = "catalog/admin/_event_type_suggest.html"


@admin_required
@require_POST
def event_type_suggest(request):
    """«Sugerir con IA» (docs/spec/events.md): a request for the worker with the name
    written now (not the saved one); the strip then asks for its state every 2 s."""
    name = " ".join(request.POST.get("name", "").split())
    event_type = request.POST.get("event_type", "")
    context = {"event_type_pk": event_type if event_type.isdigit() else ""}
    if not name:
        return render(request, SUGGEST_TEMPLATE, context | {"state": "empty"})
    if not text_ai.available():
        return render(request, SUGGEST_TEMPLATE, context | {"state": event_type_ai.UNAVAILABLE})
    try:
        entry = event_type_ai.request(request.user, name)
    except event_type_ai.TooMany:
        return render(request, SUGGEST_TEMPLATE, context | {"state": "too_many"})
    return render(request, SUGGEST_TEMPLATE, context | {"state": "waiting", "entry": entry})


@admin_required
def event_type_suggest_status(request, pk):
    """The strip of one request: waiting, the suggestions against what the form holds now
    (its fields come with the request, not saved), or why there are none."""
    from catalog.models import TextAiRequest

    entry = get_object_or_404(
        TextAiRequest, pk=pk, kind=TextAiRequest.Kind.EVENT_TYPE, requested_by=request.user
    )
    pk_text = request.GET.get("event_type", "")
    event_type = EventType.objects.filter(pk=pk_text).first() if pk_text.isdigit() else None
    state = event_type_ai.state(entry)
    context = {"state": state, "entry": entry, "event_type_pk": pk_text}
    if state == "done":
        context["rows"] = event_type_ai.rows(entry.result, request.GET, event_type)
    return render(request, SUGGEST_TEMPLATE, context)


def _with_photo_count(queryset):
    return queryset.annotate(
        photo_count=Count("photos", filter=Q(photos__discarded=False, photos__scan__reviewed=True))
    )


@admin_required
def locations(request):
    rows = _with_photo_count(
        Location.objects.filter(merged_into__isnull=True, is_provisional=False).select_related(
            "created_by"
        )
    )
    unplaced_only = request.GET.get("unplaced") == "1"
    if unplaced_only:
        rows = rows.filter(latitude__isnull=True).order_by("-photo_count", "name")
    return render(
        request,
        "catalog/admin/locations.html",
        {
            "locations": rows,
            "to_review": _with_example(catalog_review.pending_locations()),
            "unplaced": geo.unplaced_count(),
            "unplaced_only": unplaced_only,
        },
    )


@admin_required
def location_edit(request, pk):
    location = get_object_or_404(_with_photo_count(Location.objects.all()), pk=pk)
    if location.merged_into_id:
        return redirect("admin_location_edit", pk=location.resolved().pk)
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "rename":
                location_service.rename_location(
                    request.user, location, request.POST.get("name", "")
                )
                messages.success(request, _("Ubicación renombrada."))
            elif action in ("activate", "deactivate"):
                location_service.set_active(request.user, location, action == "activate")
                messages.success(request, _("Ubicación actualizada."))
            elif action == "place":
                lat, lng = request.POST.get("latitude", ""), request.POST.get("longitude", "")
                location_service.place_location(
                    request.user,
                    location,
                    lat or None,
                    lng or None,
                    locality=request.POST.get("locality", ""),
                )
                messages.success(
                    request, _("Posición guardada.") if lat and lng else _("Localidad guardada.")
                )
            elif action == "unplace":
                location_service.place_location(request.user, location, None, None)
                messages.success(request, _("Quitada del mapa."))
            elif action == "merge":
                target = get_object_or_404(
                    Location.objects.filter(merged_into__isnull=True).exclude(pk=location.pk),
                    pk=request.POST.get("target") or 0,
                )
                location_service.merge_locations(request.user, location, target)
                messages.success(
                    request, _("Ubicaciones fusionadas en «%(name)s».") % {"name": target.name}
                )
                return redirect("admin_location_edit", pk=target.pk)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        return redirect("admin_location_edit", pk=location.pk)
    others = Location.objects.filter(merged_into__isnull=True).exclude(pk=location.pk)
    return render(
        request,
        "catalog/admin/location_form.html",
        {
            "location": location,
            "others": others,
            # The OSM search starts with what is known: "Piso Los Tarantos, Sevilla".
            "search_text": ", ".join(t for t in (location.name, location.locality) if t),
        },
    )


@admin_required
def thresholds(request):
    conf = CatalogSettings.load()
    form = ThresholdsForm(request.POST or None, instance=conf)
    if request.method == "POST" and form.is_valid():
        form.save()
        audit.log(request.user, "settings.thresholds", conf, **form.cleaned_data)
        messages.success(request, _("Umbrales actualizados."))
        return redirect("admin_home")
    return render(request, "catalog/admin/thresholds.html", {"form": form})


def _crop_marks(scan):
    """The crops of `scan` numbered over its preview (desktop-layout.md 4.2): position in %
    of the scan, angle and whether they carry a notice (corners filled, duplicate)."""
    marks = []
    for number, photo in enumerate(scan.photos.all(), start=1):
        photo.number = number
        photo.warn = bool(photo.duplicate_of_id or (photo.corners or {}).get("filled_with"))
        rect = photo.crop_rect or {}
        if not (scan.width and scan.height and rect.get("w")):
            continue
        marks.append(
            {
                "number": number,
                "photo": photo,
                "left": 100 * (rect["cx"] - rect["w"] / 2) / scan.width,
                "top": 100 * (rect["cy"] - rect["h"] / 2) / scan.height,
                "width": 100 * rect["w"] / scan.width,
                "height": 100 * rect["h"] / scan.height,
                "angle": rect.get("angle", 0),
            }
        )
    return marks


@admin_required
def review_queue(request):
    from scanner.services.images import preview_path

    scans = list(Scan.objects.filter(reviewed=False).prefetch_related("photos__duplicate_of"))
    # Desktop: one scan at a time (?scan=), the first one by default.
    chosen = request.GET.get("scan", "")
    current = next((s for s in scans if str(s.pk) == chosen), scans[0] if scans else None)
    for position, scan in enumerate(scans):
        scan.marks = _crop_marks(scan)
        scan.crop_count = sum(1 for p in scan.photos.all() if not p.discarded)
        scan.warn_count = sum(1 for p in scan.photos.all() if p.warn) + len(scan.review_reasons)
        scan.has_preview = bool(scan.width) and preview_path(scan.sha256).exists()
        scan.next_scan = scans[(position + 1) % len(scans)] if len(scans) > 1 else None
    return render(
        request,
        "catalog/admin/review_queue.html",
        {
            "scans": scans,
            "current": current,
            "crop_total": sum(s.crop_count for s in scans),
        },
    )


@admin_required
@require_POST
def review_mark_ok(request, pk):
    scan = get_object_or_404(Scan, pk=pk)
    scan.reviewed = True
    scan.save(update_fields=["reviewed"])
    audit.log(request.user, "scan.reviewed", scan)
    messages.success(
        request,
        _("Escaneo «%(name)s» marcado como correcto: sus fotos ya se pueden catalogar.")
        % {"name": scan.file_name},
    )
    return redirect("admin_review_queue")


@admin_required
@require_POST
def photo_toggle_discard(request, pk):
    photo = get_object_or_404(Photo, pk=pk)
    photo.discarded = not photo.discarded
    photo.save(update_fields=["discarded"])
    audit.log(request.user, "photo.discard" if photo.discarded else "photo.restore", photo)
    from gamification.services import scoring

    if photo.discarded:
        scoring.photo_removed(photo)
    else:
        scoring.photo_added(photo)
    return redirect(_safe_next(request) or "admin_review_queue")


def _safe_next(request):
    target = request.POST.get("next", "")
    if target and url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return target
    return None


@admin_required
@require_POST
@busy.refuse_while_busy(busy.by_photo)
def photo_delete(request, pk):
    from scanner.services import deletion

    photo = get_object_or_404(Photo.objects.select_related("scan"), pk=pk)
    after = deletion.next_after(photo)
    deletion.delete_photo(request.user, photo)
    messages.success(request, _("Foto borrada."))
    if target := _safe_next(request):
        return redirect(target)
    return redirect(reverse("photo_detail", args=[after.pk]) if after else reverse("gallery"))


@admin_required
@require_POST
def scan_delete(request, pk):
    from scanner.services import deletion

    scan = get_object_or_404(Scan, pk=pk)
    name = scan.file_name
    deletion.delete_scan(request.user, scan)
    messages.success(
        request,
        _("Escaneo «%(name)s» borrado. Puedes volver a escanearlo o subirlo.") % {"name": name},
    )
    return redirect(_safe_next(request) or reverse("gallery"))


@admin_required
@require_POST
def scan_reprocess(request, pk):
    from scanner.services import deletion

    scan = get_object_or_404(Scan, pk=pk)
    deletion.request_reprocess(request.user, scan)
    messages.success(
        request, _("Reprocesando «%(name)s»: tardará unos segundos.") % {"name": scan.file_name}
    )
    return redirect(_safe_next(request) or reverse("admin_review_queue"))


@admin_required
@require_POST
def scan_origin(request, pk):
    """«Origen: … · Cambiar» in the scan's panel (fix-photo-origin-detection.md, 3): fixed
    by hand, never overwritten by the backfill nor by reprocessing."""
    from django.http import HttpResponseBadRequest

    from catalog.services import photo_origin

    scan = get_object_or_404(Scan, pk=pk)
    try:
        photo_origin.set_manual(request.user, scan, request.POST.get("origin", ""))
    except ValueError:
        return HttpResponseBadRequest()
    messages.success(
        request, _("Origen guardado: %(origin)s.") % {"origin": scan.get_origin_display()}
    )
    return redirect(_safe_next(request) or reverse("admin_review_queue"))


@admin_required
@require_POST
def photo_not_duplicate(request, pk):
    photo = get_object_or_404(Photo, pk=pk)
    original = photo.duplicate_of_id
    Photo.objects.filter(pk=pk).update(duplicate_of=None)
    audit.log(request.user, "photo.not_duplicate", photo, original=original)
    from gamification.services import scoring

    photo.duplicate_of_id = None
    scoring.photo_added(photo)
    return redirect("admin_review_queue")


@admin_required
def merge(request):
    form = MergePersonsForm(
        request.POST or None,
        initial={"source": request.GET.get("source"), "target": request.GET.get("target")},
    )
    if request.method == "POST" and form.is_valid():
        try:
            target = merge_persons(
                request.user, form.cleaned_data["source"], form.cleaned_data["target"]
            )
        except ValidationError as exc:
            form.add_error(None, " ".join(exc.messages))
        else:
            messages.success(
                request,
                _("Personas fusionadas en «%(name)s».") % {"name": target.shown_name},
            )
            return redirect("person_detail", pk=target.pk)
    return render(request, "catalog/admin/merge.html", {"form": form})


def ai_paid_card():
    """Administration home: the paid AI card, only when the engine exists
    (docs/spec/ai-editing-gemini.md): spent this month and whether it is paused."""
    from catalog.services import ai_budget, ai_edit_jobs

    if not ai_edit_jobs.offered():
        return None
    charged, reserved = ai_budget.spent()
    return {
        "spent": charged + reserved,
        "budget": ai_budget.budget(),
        "paused": ai_edit_jobs.paused()[0],
    }
