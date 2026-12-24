"""«Visitas»: guided interviews with the phone (docs/spec/visits.md).

The rules live in catalog/services/visits.py and visit_review.py. The page of a visit
(`visit_detail`) is the one the phone keeps to work without connection: static/js/visit.js
does everything from there on and talks to the three JSON views (state, chunk, finish).
"""

import json
import logging

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from catalog import presenters
from catalog.models import Face, Person, Photo, Visit, VisitSuggestion
from catalog.services import (
    avatars,
    display,
    qr,
    story_storage,
    vetoes,
    visit_review,
    visit_storage,
    visits,
)
from videos.http import ranged_file_response

logger = logging.getLogger("catalog")

Status = Visit.Status
MAX_JSON_BYTES = 2 * 1024 * 1024
PICKER_PAGE = 60


def _visit(request, pk):
    queryset = visits.visible_for(request.user).select_related("interviewee", "created_by")
    return get_object_or_404(queryset, pk=pk)


def _managed(request, pk):
    visit = _visit(request, pk)
    visits.check_manage(request.user, visit)
    return visit


def _say(request, exc):
    messages.error(request, " ".join(exc.messages))


# ---------------------------------------------------------------------------
# «Visitas»
# ---------------------------------------------------------------------------


@require_GET
def visit_list(request):
    rows = (
        visits.visible_for(request.user)
        .exclude(status=Status.DRAFT)
        .select_related("interviewee", "created_by")
        .annotate(photo_count=Count("photos", distinct=True))
        .order_by("-created_at", "-pk")
    )
    for visit in rows:
        visit.day = visits.day_label(visit.when)
        visit.face_id = avatars.avatar_face_id(visit.interviewee) if visit.interviewee else None
        visit.minutes = (
            visits.minutes_label(visit.duration_seconds) if visit.duration_seconds else ""
        )
        visit.mine = visits.can_manage(request.user, visit)
    return render(
        request,
        "visits/list.html",
        {"visits": rows, "draft": visits.draft_of(request.user)},
    )


# ---------------------------------------------------------------------------
# «Preparar una visita»
# ---------------------------------------------------------------------------

SHOWN_PEOPLE = 6


def _prepare_context(request, visit=None):
    people = visits.people(request.user)
    chosen = visit.interviewee_id if visit else None
    # The first ones, and the chosen one wherever they are; the rest, in the list.
    shown = [p for i, p in enumerate(people) if i < SHOWN_PEOPLE or p.pk == chosen]
    for person in shown:
        person.face_id = avatars.avatar_face_id(person)
    rows = visits.rows_for(request.user, visit) if visit else []
    for row in rows:
        row.chips = visits.gap_labels(row.gaps)
    priorities = visit.priorities if visit else visits.DEFAULT_PRIORITIES
    return {
        "visit": visit,
        "people": shown,
        "others": [p for p in people if p not in shown],
        "chosen": chosen,
        "priorities": [
            {"key": key, "label": label, "on": key in priorities}
            for key, label in visits.PRIORITIES.items()
        ],
        "rows": rows,
        "estimate": visits.estimate_label(len(rows)),
    }


def _prepare_page(request, visit=None, error=""):
    partial = request.htmx_partial
    return render(
        request,
        "visits/_prepare.html" if partial else "visits/prepare.html",
        {**_prepare_context(request, visit), "error": error},
    )


def visit_new(request):
    """GET: the draft, or who to visit. POST: whom and what for → a new proposal."""
    if request.method != "POST":
        return _prepare_page(request, visits.draft_of(request.user))
    draft = visits.draft_of(request.user)
    # Two fields with one name: the first people and the list of the others, which wins.
    chosen = [value for value in request.POST.getlist("person") if value.isdigit()]
    person = Person.objects.filter(pk=chosen[-1]).first() if chosen else None
    try:
        visit = visits.prepare(request.user, person, request.POST.getlist("priorities"))
    except ValidationError as exc:
        if request.htmx_partial:
            return _prepare_page(request, draft, " ".join(exc.messages))
        _say(request, exc)
        return redirect("visit_new")
    return _prepare_page(request, visit) if request.htmx_partial else redirect("visit_new")


def visit_prepare(request, pk):
    """«Editar» a visit that has not been recorded yet."""
    visit = _managed(request, pk)
    if visit.status not in (Status.DRAFT, Status.READY):
        return redirect("visit_detail", pk=pk)
    return _prepare_page(request, visit)


@require_POST
def visit_photos(request, pk):
    """One change of the photos of a visit being prepared: add, remove, up, down or
    questions."""
    visit = _managed(request, pk)
    action, error = request.POST.get("action", ""), ""
    row_id = request.POST.get("row", "")
    row = None
    if action != "add":
        row = get_object_or_404(visit.photos, pk=row_id if row_id.isdigit() else 0)
    try:
        if action == "add":
            chosen = [int(value) for value in request.POST.getlist("photo") if value.isdigit()]
            photos = Photo.objects.visible().in_bulk(chosen)
            for photo_id in chosen:
                if photo_id in photos:
                    visits.add_photo(request.user, visit, photos[photo_id])
        elif action == "remove":
            visits.remove_photo(request.user, visit, row)
        elif action in ("up", "down"):
            visits.move_photo(request.user, visit, row, -1 if action == "up" else 1)
        elif action == "questions":
            visits.set_questions(request.user, visit, row, request.POST.get("questions", ""))
        else:
            raise Http404
    except ValidationError as exc:
        error = " ".join(exc.messages)
    if request.htmx_partial:
        return _prepare_page(request, visit, error)
    if error:
        messages.error(request, error)
    return redirect("visit_prepare", pk=pk)


@require_GET
def visit_picker(request, pk):
    """«Añadir foto»: the photos of the gallery, first those of whom they will visit."""
    visit = _managed(request, pk)
    who = request.GET.get("who", "person")
    photos = Photo.objects.visible().exclude(visit_photos__visit=visit)
    hidden = vetoes.vetoed_ids(request.user)
    if hidden:
        photos = photos.exclude(faces__in=visits.faces_of(hidden))
    if who == "person" and visit.interviewee_id:
        photos = photos.filter(faces__in=visits.faces_of([visit.interviewee_id]))
    elif who == "unnamed":
        photos = photos.filter(
            Q(faces__person__isnull=True, faces__ignored=False)
            & Q(faces__status=Face.Status.ACTIVE)
        )
    photos = photos.order_by("date_value", "pk").distinct()
    page = Paginator(photos, PICKER_PAGE).get_page(request.GET.get("page"))
    return render(request, "visits/_picker.html", {"visit": visit, "page": page, "who": who})


@require_POST
def visit_ready(request, pk):
    """«Llevar al móvil»: on a computer the next page shows how; on a phone it is it."""
    visit = _managed(request, pk)
    try:
        visits.make_ready(request.user, visit)
    except ValidationError as exc:
        _say(request, exc)
        return redirect("visit_prepare", pk=pk)
    return redirect("visit_detail", pk=pk)


# ---------------------------------------------------------------------------
# The phone
# ---------------------------------------------------------------------------


def _texts(name):
    """What visit.js says: here so it is translated with the rest."""
    return {
        "photosReady": _("Fotos descargadas en el móvil"),
        "photosDoing": _("Descargando las fotos: %(done)s de %(total)s"),
        "photosFailed": _("No se han podido descargar todas las fotos. Comprueba la conexión."),
        "offlineReady": _("Funciona sin conexión"),
        "offlineFailed": _("Este navegador no puede guardar la visita: hará falta conexión."),
        "micReady": _("Micrófono permitido"),
        "micAsk": _("Falta permitir el micrófono"),
        "micDenied": _(
            "El micrófono está bloqueado. Ábrelo en los ajustes del navegador: pulsa el icono "
            "que hay junto a la dirección y permite «Micrófono»."
        ),
        "micMissing": _("Este navegador no puede grabar audio."),
        "counter": _("%(number)s de %(total)s"),
        "marked": _("Marcado"),
        "stopped": _("La grabación se paró al salir de la app. Sigue grabando"),
        "stoppedMic": _("La grabación se ha parado: no se puede usar el micrófono"),
        "paused": _("En pausa"),
        "pause": _("Pausar la grabación"),
        "resume": _("Seguir grabando"),
        "storage": _("No queda sitio en el móvil para seguir grabando."),
        "uploading": _("Subiendo la grabación"),
        "progress": _("%(done)s de %(total)s partes"),
        "waiting": _("Sin conexión. Se subirá cuando vuelvas a tener buena conexión."),
        "login": _("Inicia sesión para subir la grabación. Sigue guardada en este móvil."),
        "gone": _("Esta visita se ha borrado. La grabación sigue en este móvil."),
        "failed": _("No se ha podido subir. Se volverá a intentar."),
        "sent": _("Grabación subida. Te avisaremos cuando esté lista para revisar."),
        "halfway": _("Tienes una grabación a medias (%(time)s)."),
        "zoomTo": _("Acercar a %(name)s"),
        "zoomUnknown": _("Acercar a la cara sin nombre"),
        "whole": _("Ver la foto entera"),
        "name": name,
    }


def _phone_data(request, visit, rows):
    """Everything the phone needs without connection."""
    photos = []
    key = display.user_key(request.user)
    for row in rows:
        photo = row.photo
        # Every version, to change between them without connection (docs/spec/display.md).
        versions = [
            {"kind": row["kind"], "src": row["urls"]["1600"]}
            for row in display.versions(photo, key=key)
        ]
        faces = []
        for face in visits.visible_faces(photo):
            person = face.person
            faces.append(
                {
                    "id": face.pk,
                    "x": round(face.x / photo.width, 4),
                    "y": round(face.y / photo.height, 4),
                    "w": round(face.w / photo.width, 4),
                    "h": round(face.h / photo.height, 4),
                    "name": person.shown_name if person else "",
                    "src": avatars.face_url(face.pk),
                }
            )
        photos.append(
            {
                "id": photo.pk,
                "versions": versions,
                "kind": versions[-1 if display.prefers_original(request.user) else 0]["kind"],
                "thumb": display.url(photo, 400, user=request.user, key=key),
                "w": photo.width,
                "h": photo.height,
                "faces": faces,
                "questions": row.questions,
            }
        )
    return {
        "id": visit.pk,
        "bitrate": settings.VISIT_AUDIO_BITRATE * 1000,
        "photos": photos,
        "urls": {
            "page": reverse("visit_detail", args=[visit.pk]),
            "state": reverse("visit_state", args=[visit.pk]),
            "chunk": reverse("visit_chunk", args=[visit.pk, 0]),
            "finish": reverse("visit_finish", args=[visit.pk]),
            "list": reverse("visit_list"),
            "login": reverse("login"),
        },
        "texts": _texts(visits.name_of(visit)),
    }


@never_cache
@require_GET
def visit_detail(request, pk):
    """Before it is recorded, «Antes de salir» and the visit itself; after, how it goes."""
    visit = _visit(request, pk)
    if visit.status == Status.DRAFT:
        return redirect("visit_new")
    manages = visits.can_manage(request.user, visit)
    context = {
        "visit": visit,
        "name": visits.name_of(visit),
        "manages": manages,
        "day": visits.day_label(visit.when),
    }
    if visit.status in visits.OPEN:
        rows = visits.rows_for(request.user, visit)
        url = request.build_absolute_uri(reverse("visit_detail", args=[visit.pk]))
        context |= {
            "rows": rows,
            "data": _phone_data(request, visit, rows),
            "url": url,
            "qr": qr.svg(url),
        }
        return render(request, "visits/phone.html", context)
    if manages and visit.status in (Status.REVIEW, Status.DONE):
        return redirect("visit_review", pk=pk)
    return render(request, "visits/status.html", context)


def _json_error(exc, status):
    return JsonResponse({"error": " ".join(exc.messages)}, status=status)


@never_cache
@require_GET
def visit_state(request, pk):
    """What the server has of the recording, and a CSRF token that works: the page may
    have been kept on the phone for days."""
    visit = _visit(request, pk)
    return JsonResponse(
        {
            "status": visit.status,
            "waiting": visit.status in visits.OPEN,
            "session": (visit.upload_info or {}).get("session", ""),
            "received": sorted(visit_storage.chunks(visit)) if visit.status in visits.OPEN else [],
            "csrf": get_token(request),
        }
    )


@require_POST
def visit_chunk(request, pk, index):
    visit = _visit(request, pk)
    take = request.GET.get("take", "")
    try:
        session = visits.clean_session(request.GET.get("session"))
        # Read here, with its own limit: DATA_UPLOAD_MAX_MEMORY_SIZE is for forms.
        data = request.read(visits.MAX_CHUNK_BYTES + 1)
        visits.receive_chunk(
            visit,
            index,
            int(take) if take.isdigit() else -1,
            session,
            request.content_type,
            data,
        )
    except visits.OtherPhone as exc:
        return _json_error(exc, 423)
    except ValidationError as exc:
        return _json_error(exc, 400)
    return JsonResponse({"ok": True})


@require_POST
def visit_finish(request, pk):
    visit = _visit(request, pk)
    try:
        data = json.loads(request.read(MAX_JSON_BYTES).decode())
        session = visits.clean_session(data.get("session") if isinstance(data, dict) else "")
        visits.finish(visit, session, data)
    except visits.MissingChunks as exc:
        return JsonResponse(
            {"error": " ".join(exc.messages), "missing": exc.indexes[:1000]}, status=409
        )
    except visits.OtherPhone as exc:
        return _json_error(exc, 423)
    except ValidationError as exc:
        return _json_error(exc, 400)
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": _("Los datos de la grabación no son válidos.")}, status=400)
    return JsonResponse({"ok": True})


# ---------------------------------------------------------------------------
# «Revisar»
# ---------------------------------------------------------------------------


@require_GET
def visit_review_page(request, pk):
    visit = _managed(request, pk)
    if visit.status not in (Status.REVIEW, Status.DONE):
        return redirect("visit_detail", pk=pk)
    return render(request, "visits/review.html", _review_context(request, visit))


def _review_context(request, visit):
    blocks = visit_review.blocks(request.user, visit)
    return {
        "visit": visit,
        "name": visits.name_of(visit),
        "day": visits.day_label(visit.when),
        "minutes": visits.minutes_label(visit.duration_seconds),
        "blocks": blocks,
        "photo_total": visit.photos.count(),
        "pending": sum(block.pending for block in blocks),
        "editable": visit.status == Status.REVIEW,
        "Kind": VisitSuggestion.Kind,
        "people_json": presenters.people_json(user=request.user),
    }


def _review_answer(request, visit, error="", number=None):
    """The part of the page that changed, or back to it without JavaScript."""
    if request.htmx_partial:
        visit.refresh_from_db()
        context = _review_context(request, visit) | {"error": error}
        return render(request, "visits/_review.html", context)
    if error:
        messages.error(request, error)
    anchor = f"#photo-{number}" if number else ""
    return redirect(reverse("visit_review", args=[visit.pk]) + anchor)


@require_POST
def visit_suggestion(request, pk, suggestion_pk):
    """✓, ✕, or who a new name is."""
    visit = _managed(request, pk)
    suggestion = get_object_or_404(VisitSuggestion, pk=suggestion_pk, visit_photo__visit=visit)
    action, error = request.POST.get("action"), ""
    try:
        if action in ("accept", "reject"):
            visit_review.decide(request.user, visit, suggestion, action == "accept")
        elif action == "new":
            visit_review.who_is(request.user, visit, suggestion, None)
        elif action == "existing":
            person_id = request.POST.get("person_id", "")
            person = (
                Person.objects.active().filter(pk=person_id).first()
                if person_id.isdigit()
                else None
            )
            if person is None:
                raise ValidationError(_("Elige a la persona."))
            visit_review.who_is(request.user, visit, suggestion, person)
        else:
            raise Http404
    except ValidationError as exc:
        error = " ".join(exc.messages)
    return _review_answer(request, visit, error, suggestion.visit_photo_id)


@require_POST
def visit_story(request, pk, row_pk):
    """The corrected text of a clip, and whether it is kept."""
    visit = _managed(request, pk)
    row = get_object_or_404(visit.photos.select_related("story"), pk=row_pk)
    error = ""
    try:
        visit_review.save_story(
            request.user,
            visit,
            row,
            text=request.POST.get("text"),
            keep=request.POST["keep"] == "yes" if "keep" in request.POST else None,
        )
    except ValidationError as exc:
        error = " ".join(exc.messages)
    if request.headers.get("X-Requested-With") == "fetch":
        return HttpResponse(error, status=400 if error else 204)
    return _review_answer(request, visit, error, row.pk)


@require_POST
def visit_accept_all(request, pk):
    visit = _managed(request, pk)
    error = ""
    try:
        visit_review.accept_all(request.user, visit)
    except ValidationError as exc:
        error = " ".join(exc.messages)
    return _review_answer(request, visit, error)


@require_POST
def visit_send(request, pk):
    visit = _managed(request, pk)
    try:
        result = visit_review.send(request.user, visit)
    except ValidationError as exc:
        _say(request, exc)
        return redirect("visit_review", pk=pk)
    if result.failed:
        messages.warning(
            request,
            _("Algunas propuestas no se han podido enviar: mira por qué junto a cada una."),
        )
    else:
        messages.success(request, _("Enviado. Tu familia ya puede verlo y votarlo."))
    return redirect("visit_review", pk=pk)


# ---------------------------------------------------------------------------
# Audio and deleting
# ---------------------------------------------------------------------------


def _audio(request, path):
    if not path.exists():
        raise Http404
    return ranged_file_response(request, path, "audio/mp4", cache_control="private, no-store")


@require_GET
def visit_recording(request, pk):
    """The full recording: only for who reviews it."""
    visit = _managed(request, pk)
    if not visit.audio_key:
        raise Http404
    return _audio(request, visit_storage.path(visit.audio_key))


@require_GET
def visit_clip(request, pk, row_pk):
    """The clip of a photo in its review (a draft story is in no other place)."""
    visit = _managed(request, pk)
    row = get_object_or_404(visit.photos.select_related("story"), pk=row_pk)
    if row.story is None or not row.story.audio_key:
        raise Http404
    return _audio(request, story_storage.path(row.story.audio_key))


@require_POST
def visit_delete(request, pk):
    visit = _managed(request, pk)
    visits.delete(request.user, visit)
    messages.success(request, _("Visita borrada."))
    return redirect("visit_list")


@require_POST
def visit_delete_recording(request, pk):
    visit = _managed(request, pk)
    try:
        visits.delete_recording(request.user, visit)
    except ValidationError as exc:
        _say(request, exc)
    else:
        messages.success(request, _("Grabación completa borrada. Las anécdotas se quedan."))
    return redirect("visit_review", pk=pk)


@require_POST
def visit_retry(request, pk):
    visit = _visit(request, pk)
    visits.retry(request.user, visit)
    return redirect("visit_detail", pk=pk)
