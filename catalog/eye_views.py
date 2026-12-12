"""Eye colour screens (docs/spec/eye-color.md): the section of a person's page, the «Ojos»
tool of a coloured version and the module in Administration. Administrators only; every
image is served with the session, like any other."""

import json
from pathlib import Path

import cv2
from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from accounts.permissions import admin_required
from catalog import busy
from catalog.http import image_response
from catalog.models import (
    EventType,
    EyeFixBatch,
    EyeFixJob,
    EyeMeasureRun,
    EyeSample,
    Face,
    Person,
    PersonEyeColor,
    Photo,
    PhotoVariant,
)
from catalog.services import eye_colors, eye_fix_jobs, variant_storage, vetoes
from scanner.services import eye_color, images

Status = EyeFixJob.Status
CROP_MIN_WIDTH = 240


# ---------------------------------------------------------------------------
# Shared pieces
# ---------------------------------------------------------------------------


def _next(request, fallback):
    target = request.POST.get("next") or request.GET.get("next")
    if target and url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return target
    return fallback


def swatch(row):
    """What a reference looks like: colour, name and where it comes from."""
    if row is None or not row.has_color:
        return None
    return {
        "hex": eye_color.lab_to_hex(row.lab),
        "label": eye_color.LABEL_NAMES.get(row.label, ""),
        "manual": row.source == PersonEyeColor.Source.MANUAL,
        "samples": row.samples,
        "confident": row.confident,
        "disabled": row.disabled,
        "state": eye_colors.state(row),
    }


def presets():
    return [
        {"key": key, "label": eye_color.LABEL_NAMES[key], "hex": eye_color.lab_to_hex(lab)}
        for key, lab in eye_color.EYE_PRESETS.items()
    ]


def _crop_response(request, path, box, version, tag):
    """An enlarged crop of the eyes, made when the browser does not have it yet."""
    if not path.exists():
        raise Http404

    def body():
        image = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if image is None:
            raise Http404
        crop = eye_color.eyes_crop(image, box, scale=3, min_width=CROP_MIN_WIDTH)
        if crop is None:
            raise Http404
        ok, data = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 88])
        return data.tobytes()

    return image_response(request, version=version, tag_parts=tag, path=path, body=body)


# ---------------------------------------------------------------------------
# The person's page: «Color de ojos»
# ---------------------------------------------------------------------------


def person_section(person):
    """Context of the «Color de ojos» section of a person's page."""
    row = PersonEyeColor.objects.filter(person=person).first()
    return {
        "eye": swatch(row),
        "eye_row": row,
        "eye_samples": eye_colors.samples_for_page(person) if row is not None else [],
        "eye_presets": presets(),
    }


@admin_required
@require_POST
def person_eye_color(request, pk):
    """«Cambiar», «Volver al automático» and «No corregir el color de ojos»."""
    person = get_object_or_404(Person.objects.active(), pk=pk)
    action = request.POST.get("action")
    if action == "preset" and request.POST.get("preset") in eye_color.EYE_PRESETS:
        eye_colors.set_manual(person, eye_color.EYE_PRESETS[request.POST["preset"]], request.user)
        messages.success(request, _("Color de ojos guardado."))
    elif action == "hex" and eye_color.hex_to_lab(request.POST.get("hex")):
        eye_colors.set_manual(person, eye_color.hex_to_lab(request.POST["hex"]), request.user)
        messages.success(request, _("Color de ojos guardado."))
    elif action == "auto":
        eye_colors.set_automatic(person, request.user)
        messages.success(request, _("Vuelve a usarse el color calculado."))
    elif action == "disabled":
        eye_colors.set_disabled(person, request.POST.get("disabled") == "1", request.user)
    else:
        messages.error(request, _("No se ha entendido el cambio."))
    fallback = reverse("person_detail", args=[person.pk]) + "#eye-color"
    return redirect(_next(request, fallback))


@admin_required
def eye_sample_image(request, pk):
    """The eyes of a face used as a sample, from its original photo."""
    sample = get_object_or_404(EyeSample.objects.select_related("face__photo"), pk=pk)
    if not sample.eyes_box:
        raise Http404
    photo = sample.face.photo
    path = images.photo_path(photo.file_name)
    return _crop_response(
        request, path, sample.eyes_box, f"{photo.image_version}", ("eye-sample", sample.pk)
    )


# ---------------------------------------------------------------------------
# The «Ojos» tool of a coloured version
# ---------------------------------------------------------------------------


def _variant_of(photo, engine=None):
    from catalog import presenters

    variant = presenters.color_variant(photo, engine)
    if variant is None:
        raise Http404
    return variant


def tool_rows(user, variant, job=None):
    """One row per face, left to right: its crops, person, colour choice and notes."""
    photo = variant.photo
    faces = eye_colors.version_faces(photo)
    persons = {f.pk: eye_colors._person_of(f) for f in faces}
    refs = eye_colors.references({p.pk for p in persons.values() if p is not None})
    report = {
        e.get("face_id"): e
        for e in (variant.options or {}).get("eye_fix") or []
        if isinstance(e, dict)
    }
    asked = {e["face_id"]: e for e in (job.faces if job else []) or []}
    job_report = (
        {e.get("face_id"): e for e in ((job.report or {}).get("faces") or [])} if job else {}
    )
    hidden = set(vetoes.vetoed_ids(user))
    rows = []
    for face in faces:
        person = persons[face.pk]
        if person is not None and person.pk in hidden:
            continue
        row = refs.get(person.pk) if person else None
        usable = eye_colors.usable(row)
        entry = report.get(face.pk) or {}
        wanted = asked.get(face.pk)
        chosen = wanted or (entry if entry.get("manual") and entry.get("mode") == "color" else None)
        if chosen:
            mode = chosen["mode"]
            lab = chosen.get("lab")
            hex_value = chosen.get("hex") or (eye_color.lab_to_hex(lab) if lab else "")
            intensity = round(float(chosen.get("intensity") or 1) * 100)
            circles = chosen.get("circles") or []
        else:
            mode = "reference" if usable else "skip"
            hex_value, intensity = "", 100
            circles = entry.get("circles") or []
        box = eye_color.face_eyes_box(eye_color.FaceBox.of(face))
        landmarks = face.landmarks or []
        eye_distance = (
            ((landmarks[1][0] - landmarks[0][0]) ** 2 + (landmarks[1][1] - landmarks[0][1]) ** 2)
            ** 0.5
            if len(landmarks) >= 2
            else face.w * 0.4
        )
        latest = job_report.get(face.pk) or entry
        rows.append(
            {
                "face": face,
                "person": person,
                "ref": swatch(row) if usable else None,
                "has_reference": bool(row and row.has_color),
                "mode": mode,
                "hex": hex_value or "#6b4a2b",
                "intensity": intensity,
                "circles": json.dumps(circles),
                "box": ",".join(f"{v:.1f}" for v in box),
                "radius": round(0.2 * eye_distance, 1),
                "radius_max": round(max(6.0, 0.6 * eye_distance), 1),
                "no_mesh": latest.get("reason") == eye_color.NO_MESH,
                "reason": eye_color.REASON_NAMES.get(latest.get("reason"), "")
                if latest and not latest.get("applied")
                else "",
            }
        )
    return rows


def _tool_context(request, variant, job=None):
    job = job if job is not None else eye_fix_jobs.tool_job(variant)
    return {
        "variant": variant,
        "photo": variant.photo,
        "rows": tool_rows(request.user, variant, job),
        "job": job,
        "presets": presets(),
        "corrected": bool(variant.raw_key),
        "status": _status(job),
    }


def _status(job):
    """The footer of the tool: where the job is."""
    if job is None:
        return {"state": "idle"}
    if job.status == Status.QUEUED:
        waiting = (timezone.now() - job.created_at).total_seconds()
        busy = waiting > 3 * settings.EYE_FIX_POLL_SECONDS
        return {"state": "queued", "busy": busy, "poll": True}
    if job.status == Status.RUNNING:
        return {"state": "applying" if job.apply_requested else "running", "poll": True}
    if job.status == Status.PREVIEW:
        if job.apply_requested:
            return {"state": "applying", "poll": True}
        faces = (job.report or {}).get("faces") or []
        return {
            "state": "preview",
            "changed": sum(1 for e in faces if e.get("applied")),
            "reasons": json.dumps(
                {
                    # The names are lazy translations: json needs plain strings.
                    str(e.get("face_id")): str(eye_color.REASON_NAMES.get(e.get("reason"), ""))
                    for e in faces
                    if not e.get("applied")
                }
            ),
        }
    if job.status == Status.APPLIED:
        return {"state": "applied"}
    if job.status == Status.FAILED:
        return {"state": "failed"}
    return {"state": "idle"}


@admin_required
def eye_tool(request, pk):
    """The «Ojos» sheet of the coloured version shown (?engine=)."""
    photo = get_object_or_404(Photo, pk=pk)
    variant = _variant_of(photo, request.GET.get("engine"))
    return render(request, "catalog/eyes/_tool.html", _tool_context(request, variant))


@admin_required
@require_POST
@busy.refuse_while_busy(busy.by_variant)
def eye_tool_preview(request, pk):
    """«Ver cómo queda»."""
    variant = get_object_or_404(
        PhotoVariant.objects.select_related("photo"), pk=pk, kind=PhotoVariant.Kind.COLORIZED
    )
    try:
        faces = json.loads(request.POST.get("faces") or "[]")
    except ValueError:
        faces = []
    save = [int(v) for v in request.POST.getlist("save_reference") if v.isdigit()]
    job = eye_fix_jobs.request_preview(request.user, variant, faces, save)
    return render(
        request,
        "catalog/eyes/_status.html",
        {"variant": variant, "job": job, "status": _status(job)},
    )


@admin_required
def eye_tool_status(request, pk):
    job = get_object_or_404(EyeFixJob.objects.select_related("variant"), pk=pk)
    return render(
        request,
        "catalog/eyes/_status.html",
        {"variant": job.variant, "job": job, "status": _status(job)},
    )


@admin_required
@require_POST
@busy.refuse_while_busy(busy.by_eye_job)
def eye_tool_apply(request, pk):
    job = get_object_or_404(EyeFixJob.objects.select_related("variant__photo"), pk=pk)
    try:
        eye_fix_jobs.request_apply(request.user, job)
    except eye_fix_jobs.EyeFixError as exc:
        messages.error(request, str(exc))
    return render(
        request,
        "catalog/eyes/_status.html",
        {"variant": job.variant, "job": job, "status": _status(job)},
    )


@admin_required
@require_POST
def eye_tool_discard(request, pk):
    job = get_object_or_404(EyeFixJob, pk=pk)
    eye_fix_jobs.discard(request.user, job)
    return HttpResponse(status=204)


@admin_required
@require_POST
@busy.refuse_while_busy(busy.by_variant)
def eye_tool_remove(request, pk):
    """«Quitar ajustes»."""
    variant = get_object_or_404(
        PhotoVariant.objects.select_related("photo"), pk=pk, kind=PhotoVariant.Kind.COLORIZED
    )
    job = eye_fix_jobs.request_remove(request.user, variant)
    if request.htmx_partial:
        return render(
            request,
            "catalog/eyes/_status.html",
            {"variant": variant, "job": job, "status": {"state": "applying", "poll": True}},
        )
    messages.success(request, _("Se quitarán los ajustes de ojos en unos segundos."))
    return redirect(f"{reverse('photo_detail', args=[variant.photo_id])}?edit=1&v=color")


def _variant_key(variant, which, job=None):
    if which == "before":
        return variant.raw_key or variant.image_key
    if which == "preview" and job is not None and job.preview_key:
        return job.preview_key
    return variant.image_key


@admin_required
def eye_crop(request, pk, face_pk, which):
    """Enlarged crop of a face's eyes: before (engine), current, or a preview (?job=)."""
    variant = get_object_or_404(PhotoVariant.objects.select_related("photo"), pk=pk)
    face = get_object_or_404(Face, pk=face_pk, photo_id=variant.photo_id)
    if which not in ("before", "current", "preview"):
        raise Http404
    job = None
    if which == "preview":
        job = get_object_or_404(EyeFixJob, pk=request.GET.get("job") or 0, variant=variant)
    key = _variant_key(variant, which, job)
    if not key:
        raise Http404
    path = variant_storage.path(key)
    if not path.exists():
        raise Http404
    # Versions are aligned to the original and have its size (colorize.md, framing.align).
    box = eye_color.face_eyes_box(eye_color.FaceBox.of(face))
    return _crop_response(request, path, box, Path(key).stem, ("eye-crop", face.pk))


@admin_required
def eye_job_crop(request, pk, face_pk, which):
    """The review of a batch: a face's eyes before or after a job."""
    job = get_object_or_404(EyeFixJob.objects.select_related("variant__photo"), pk=pk)
    face = get_object_or_404(Face, pk=face_pk, photo_id=job.variant.photo_id)
    key = eye_fix_jobs.images_of(job, "before" if which == "before" else "after")
    if not key:
        raise Http404
    try:
        path = variant_storage.path(key)
    except ValueError as exc:
        raise Http404 from exc
    box = eye_color.face_eyes_box(eye_color.FaceBox.of(face))
    return _crop_response(request, path, box, Path(key).stem, ("eye-job", face.pk))


@admin_required
def eye_raw_image(request, pk, size):
    """«Ver sin ajustar»: the engine's image of a corrected version."""
    from catalog.http import photo_image_response
    from catalog.views import IMAGE_SIZES

    if size not in IMAGE_SIZES:
        raise Http404
    variant = get_object_or_404(PhotoVariant.objects.select_related("photo"), pk=pk)
    if not variant.raw_key:
        raise Http404
    path = (
        variant_storage.path(variant.raw_key)
        if size == "full"
        else variant_storage.thumb_path(variant.raw_key, int(size))
    )
    if not path.exists():
        path = variant_storage.path(variant.raw_key)
    if not path.exists():
        raise Http404
    from catalog import presenters

    return photo_image_response(
        request,
        photo=variant.photo,
        path=path,
        version=presenters.image_version(variant.photo, request.user) + Path(variant.raw_key).stem,
        stem=f"raw{variant.pk}-{Path(variant.raw_key).stem[:12]}",
        size=size,
    )


# ---------------------------------------------------------------------------
# Administration → «Color de ojos»
# ---------------------------------------------------------------------------

STATE_LABELS = {
    "confident": _("Fiable"),
    "doubtful": _("Poco fiable"),
    "manual": _("A mano"),
    "none": _("Sin fotos en color"),
    "disabled": _("Desactivado"),
}
STATE_ORDER = {"doubtful": 0, "confident": 1, "manual": 2, "none": 3, "disabled": 4}


def person_rows(query="", state_filter=""):
    """The persons table: doubtful ones with more versions first."""
    from catalog.services import avatars

    refs = eye_colors.references()
    affected = eye_colors.affected_versions()
    persons = (
        Person.objects.active()
        .filter(is_pet=False, faces__status=Face.Status.ACTIVE)
        .distinct()
        .order_by("display_name", "pk")
    )
    if query:
        persons = persons.filter(display_name__icontains=query)
    rows = []
    for person in persons:
        row = refs.get(person.pk)
        state = eye_colors.state(row)
        if state_filter and state != state_filter:
            continue
        rows.append(
            {
                "person": person,
                "avatar": avatars.avatar_face_id(person),
                "eye": swatch(row),
                "state": state,
                "state_label": STATE_LABELS[state],
                "versions": affected.get(person.pk, 0),
            }
        )
    rows.sort(key=lambda r: (STATE_ORDER[r["state"]], -r["versions"], r["person"].display_name))
    return rows


def _batch_rows():
    return list(EyeFixBatch.objects.select_related("created_by")[:10])


def _scope_from_request(request):
    kind = request.POST.get("scope") or request.GET.get("scope") or "pending"
    if kind == "persons":
        ids = [int(v) for v in request.POST.getlist("persons") if v.isdigit()]
        return {"type": "persons", "persons": ids}
    if kind == "event":
        value = request.POST.get("event", "")
        type_id, _sep, description = value.partition(":")
        return {
            "type": "event",
            "event": {"type": int(type_id) if type_id.isdigit() else 0, "description": description},
        }
    if kind == "photos":
        ids = [int(v) for v in (request.POST.get("photos") or "").split(",") if v.isdigit()]
        return {"type": "photos", "photos": ids}
    return {"type": "all"}


def _options_from_request(request):
    redo = request.POST.get("redo") == "1"
    return {"redo": redo, "redo_manual": redo and request.POST.get("redo_manual") == "1"}


def _events():
    from catalog.models import PhotoEvent

    rows = (
        PhotoEvent.objects.filter(photo__variants__kind=PhotoVariant.Kind.COLORIZED)
        .values_list("event_type_id", "description")
        .distinct()
        .order_by("description")
    )
    types = {t.pk: t for t in EventType.objects.all()}
    return [
        {
            "value": f"{type_id}:{description}",
            "label": f"{types[type_id].localized_name} · {description}"
            if description
            else types[type_id].localized_name,
        }
        for type_id, description in rows
        if type_id in types
    ]


@admin_required
def admin_eye_color(request):
    """The module: summary, persons, launching a correction and the batches."""
    query = request.GET.get("q", "").strip()
    state_filter = request.GET.get("state", "")
    if state_filter not in STATE_LABELS:
        state_filter = ""
    rows = person_rows(query, state_filter)
    page = Paginator(rows, 50).get_page(request.GET.get("page"))
    photos = ",".join(v for v in request.GET.get("photos", "").split(",") if v.isdigit())
    current = eye_fix_jobs.open_batch()
    context = {
        "summary": eye_colors.summary(),
        "rows": page,
        "query": query,
        "state_filter": state_filter,
        "states": list(STATE_LABELS.items()),
        "presets": presets(),
        "people_json": [
            {"id": r["person"].pk, "name": r["person"].shown_name} for r in rows if r["eye"]
        ],
        "events": _events(),
        "photos": photos,
        "photo_count": len(photos.split(",")) if photos else 0,
        "current": current,
        "batches": [b for b in _batch_rows() if current is None or b.pk != current.pk],
        "measure": EyeMeasureRun.objects.filter(finished_at=None).first(),
        "scope_names": SCOPE_NAMES,
    }
    return render(request, "catalog/eyes/admin.html", context)


SCOPE_NAMES = {
    "all": _("Todas las versiones por corregir"),
    "persons": _("De estas personas"),
    "event": _("De este evento"),
    "photos": _("Las fotos seleccionadas"),
    "variants": _("Referencias que han cambiado"),
}


@admin_required
@require_POST
def admin_eye_plan(request):
    """«Calcular»: nothing changes."""
    plan = eye_colors.plan_scope(_scope_from_request(request), _options_from_request(request))
    reasons = [
        (eye_color.REASON_NAMES.get(reason, _("ajustada a mano")), count)
        for reason, count in sorted(plan["skipped"].items(), key=lambda item: -item[1])
    ]
    return render(request, "catalog/eyes/_plan.html", {"plan": plan, "reasons": reasons})


@admin_required
@require_POST
def admin_eye_launch(request):
    try:
        eye_fix_jobs.create_batch(
            request.user, _scope_from_request(request), _options_from_request(request)
        )
    except eye_fix_jobs.EyeFixError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, _("Corrección lanzada. Puedes seguirla aquí."))
    return redirect(reverse("admin_eye_color") + "#eye-batches")


@admin_required
@require_POST
def admin_eye_batch_action(request, pk, action):
    batch = get_object_or_404(EyeFixBatch, pk=pk)
    handlers = {
        "pause": eye_fix_jobs.pause,
        "resume": eye_fix_jobs.resume,
        "cancel": eye_fix_jobs.cancel,
        "undo": eye_fix_jobs.undo_batch,
    }
    if action not in handlers:
        raise Http404
    try:
        handlers[action](request.user, batch)
    except eye_fix_jobs.EyeFixError as exc:
        messages.error(request, str(exc))
    fallback = reverse("admin_eye_color") + "#eye-batches"
    return redirect(_next(request, fallback))


@admin_required
def admin_eye_progress(request):
    """The batch in progress, refreshed while it runs."""
    return render(request, "catalog/eyes/_current.html", {"current": eye_fix_jobs.open_batch()})


@admin_required
@require_POST
def admin_eye_measure(request):
    eye_fix_jobs.request_measure(request.user)
    messages.success(
        request,
        _("Se medirán de nuevo todas las caras en segundo plano. Te avisaremos al terminar."),
    )
    return redirect("admin_eye_color")


def review_pairs(batch, person_id=None, big_first=True):
    """The review grid: one pair of eye crops per face changed by the batch."""
    jobs = batch.jobs.filter(status=Status.APPLIED).select_related("variant")
    face_ids, pairs = set(), []
    for job in jobs:
        for entry in (job.report or {}).get("faces") or []:
            if not entry.get("applied"):
                continue
            if person_id and entry.get("person_id") != person_id:
                continue
            face_ids.add(entry["face_id"])
            pairs.append({"job": job, "entry": entry})
    faces = {f.pk: f for f in Face.objects.filter(pk__in=face_ids).select_related("person")}
    pairs = [p for p in pairs if p["entry"]["face_id"] in faces]
    for pair in pairs:
        pair["face"] = faces[pair["entry"]["face_id"]]
        pair["undone"] = bool((pair["job"].report or {}).get("undone"))
    if big_first:
        pairs.sort(key=lambda p: -(p["entry"].get("delta_e") or 0))
    return pairs


@admin_required
def admin_eye_batch(request, pk):
    """«Revisar» a batch."""
    batch = get_object_or_404(EyeFixBatch.objects.select_related("created_by"), pk=pk)
    person = request.GET.get("person", "")
    big_first = request.GET.get("order", "big") == "big"
    pairs = review_pairs(batch, int(person) if person.isdigit() else None, big_first)
    persons = Person.objects.filter(
        pk__in={p["entry"].get("person_id") for p in review_pairs(batch, None, False)}
    ).order_by("display_name")
    page = Paginator(pairs, 48).get_page(request.GET.get("page"))
    return render(
        request,
        "catalog/eyes/review.html",
        {
            "batch": batch,
            "pairs": page,
            "persons": persons,
            "person": int(person) if person.isdigit() else None,
            "big_first": big_first,
            "scope_names": SCOPE_NAMES,
        },
    )


@admin_required
@require_POST
def admin_eye_undo(request, pk):
    """«Deshacer» one version of a batch."""
    job = get_object_or_404(EyeFixJob, pk=pk)
    try:
        eye_fix_jobs.request_undo(request.user, job)
    except eye_fix_jobs.EyeFixError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, _("Se deshará en unos segundos."))
    fallback = reverse("admin_eye_batch", args=[job.batch_id]) if job.batch_id else "/"
    return redirect(_next(request, fallback))
