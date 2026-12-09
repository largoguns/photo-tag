"""Administration of the versions of the photos: statistics and colorize and restore batches.

docs/spec/colorize.md, 4.3, and docs/spec/restore.md. The rules live in
catalog/services/colorize_batches.py.
"""

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Count
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.decorators.http import require_POST

from accounts.permissions import admin_required
from catalog.colorize_views import retouch_from_post
from catalog.models import ColorizeBatch, ColorizeJob, EventType, Photo, PhotoVariant
from catalog.services import (
    batch_tagging,
    colorize_batches,
    colorize_engines,
    colorize_jobs,
    restore_ai_jobs,
    variant_storage,
)
from catalog.services.colorize_jobs import ColorizeError
from scanner.services import colorize

RECENT_BATCHES = 10


def _mode_counts():
    """[(label, count, gallery filter or "")] of the visible photos by colour mode."""
    visible = Photo.objects.visible()
    counts = dict(visible.values_list("color_mode").annotate(n=Count("pk")))
    unclassified = visible.filter(color_metrics__isnull=True).count()
    Mode = Photo.ColorMode
    rows = [
        (Mode.COLOR.label, counts.get(Mode.COLOR, 0), Mode.COLOR),
        (Mode.SEPIA.label, counts.get(Mode.SEPIA, 0), Mode.SEPIA),
        (Mode.GRAYSCALE.label, counts.get(Mode.GRAYSCALE, 0), Mode.GRAYSCALE),
        (Mode.TINTED.label, counts.get(Mode.TINTED, 0), Mode.TINTED),
        (Mode.UNKNOWN.label, max(0, counts.get(Mode.UNKNOWN, 0) - unclassified), ""),
        (_("Sin clasificar"), unclassified, ""),
    ]
    return rows


@admin_required
def colorize_admin(request):
    active = list(ColorizeBatch.objects.filter(status=ColorizeBatch.Status.ACTIVE))
    recent = list(
        ColorizeBatch.objects.exclude(status=ColorizeBatch.Status.ACTIVE).order_by(
            "-created_at", "-pk"
        )[:RECENT_BATCHES]
    )
    batches = active + recent
    for batch in batches:
        batch.progress = colorize_batches.progress(batch)
    return render(
        request,
        "catalog/admin/colorize.html",
        {
            "modes": _mode_counts(),
            "variants": PhotoVariant.objects.filter(kind=PhotoVariant.Kind.COLORIZED).count(),
            "used_bytes": variant_storage.used_bytes(),
            "restore": restore_summary(),
            "restore_ai": restore_ai_jobs.summary(),
            "external": external_counts(),
            "ai_to_restore": ai_to_restore()
            .exclude(
                pk__in=ColorizeJob.objects.filter(
                    engine="ai", status__in=ColorizeJob.ACTIVE_STATUSES
                ).values("photo_id")
            )
            .count(),
            # Every engine, measured on this machine (docs/spec/colorize-engines.md).
            "engine_rows": [colorize_engines.status(name) for name in colorize.ENGINES],
            "limits": {
                "seconds": settings.COLORIZE_MAX_SECONDS,
                "memory_mb": settings.COLORIZE_MAX_MEMORY_MB,
            },
            "queued": ColorizeJob.objects.filter(status=ColorizeJob.Status.QUEUED).count(),
            "running": ColorizeJob.objects.filter(status=ColorizeJob.Status.RUNNING).count(),
            "batches": batches,
            "engines": colorize.available_engines(),
        },
    )


def external_counts():
    """Versions made outside PhotoTag by tool (docs/spec/external-versions.md)."""
    from collections import Counter

    from catalog.services import external_versions

    counts = Counter(
        (options or {}).get("tool", "other")
        for options in PhotoVariant.objects.filter(engine="external").values_list(
            "options", flat=True
        )
    )
    return [(external_versions.tool_label(tool), count) for tool, count in counts.most_common()]


def batch_form_context(photos, label, hidden, user=None):
    """What the batch sheet needs: candidates among `photos`, the styles offered (with the
    total time of each for those photos) and hidden fields."""
    from catalog.services import colorize_engines

    styles = colorize_engines.choices(user)
    chosen = colorize_batches.candidates(photos, styles[0]["name"]) if styles else []
    for style in styles:
        style["batch_estimate"] = colorize_engines.batch_estimate(style["name"], len(chosen))
    paid = paid_batch(photos, "colorize", user)
    if paid is not None and paid["count"]:
        styles = [
            *styles,
            {
                "name": "gemini",
                "label": _("IA de Google"),
                "paid": True,
                "batch_estimate": paid["text"],
                "heavy": False,
                "warning": "",
            },
        ]
    return {
        "batch_count": len(chosen),
        "batch_total": len(photos),
        "batch_label": label,
        "batch_hidden": hidden,
        "styles": styles,
        "paid": paid,
    }


def paid_batch(photos, kind, user):
    """Google's AI in a batch (docs/spec/ai-editing-gemini.md): at night only, with the
    total cost and how many fit in this month's budget. None without the engine."""
    from catalog import presenters
    from catalog.services import ai_edit_jobs

    if not ai_edit_jobs.can_use(user):
        return None
    chosen = ai_edit_jobs.candidates(photos, kind)
    count = len(chosen)
    # «Restaurar y colorear a la vez»: only the black and white or sepia ones get colour.
    mono = (
        sum(1 for photo in chosen if colorize_jobs.is_monochrome(photo)) if kind == "restore" else 0
    )
    row = ai_edit_jobs.status()
    return {
        "count": count,
        "text": _paid_batch_text(count, ai_edit_jobs.batch_estimate(count, kind)),
        "mono": mono,
        "both_text": _paid_batch_text(
            count, ai_edit_jobs.batch_estimate(count, kind, coloured=mono)
        )
        if mono
        else "",
        "qualities": ai_edit_jobs.qualities(row),
        "kind": kind,
        "sheet": presenters.ai_edit_sheet_for_batch(kind),
    }


def _paid_batch_text(count, estimate):
    if estimate["fit"] >= count:
        return ngettext(
            "%(count)s foto · unos %(total)s",
            "%(count)s fotos · unos %(total)s",
            count,
        ) % {"count": count, "total": estimate["total_text"]}
    return ngettext(
        "%(count)s foto · unos %(total)s · este mes caben %(fit)s; el resto, en %(month)s",
        "%(count)s fotos · unos %(total)s · este mes caben %(fit)s; el resto, en %(month)s",
        count,
    ) % {
        "count": count,
        "total": estimate["total_text"],
        "fit": estimate["fit"],
        "month": estimate["month"],
    }


@admin_required
def colorize_batch_sheet(request):
    """Sheet of the gallery selection: how many of the selected photos would be colorized."""
    try:
        ids = batch_tagging.parse_ids(request.GET.get("ids"))
    except ValidationError as exc:
        return HttpResponseBadRequest(" ".join(exc.messages))
    photos = batch_tagging.photos_for(ids)
    if not photos:
        raise Http404
    label = ngettext("Selección de %(count)s foto", "Selección de %(count)s fotos", len(photos)) % {
        "count": len(photos)
    }
    context = batch_form_context(
        photos, label, {"ids": ",".join(str(p.pk) for p in photos)}, request.user
    )
    return render(request, "catalog/_colorize_batch_sheet.html", context)


def _back(request):
    target = request.POST.get("next", "")
    if target and url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(target)
    return redirect("admin_colorize")


@admin_required
@require_POST
def colorize_batch_create(request):
    """A batch from a gallery selection (`ids`) or from an event (`event_type` + `d`)."""
    if request.POST.get("event_type", "").isdigit():
        event_type = get_object_or_404(EventType, pk=request.POST["event_type"])
        description = request.POST.get("d", "").strip()
        photos = colorize_batches.photos_of_event(event_type, description)
        label = description or str(event_type)
    else:
        try:
            ids = batch_tagging.parse_ids(request.POST.get("ids"))
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return _back(request)
        photos = batch_tagging.photos_for(ids)
        label = ngettext(
            "Selección de %(count)s foto", "Selección de %(count)s fotos", len(photos)
        ) % {"count": len(photos)}
    if request.POST.get("engine") == "gemini":
        return _mark_paid(request, photos, label, "colorize")
    try:
        batch = colorize_batches.create(
            request.user,
            photos,
            label,
            engine=request.POST.get("engine") or None,
            saturation=request.POST.get("saturation", "1"),
            retouch=retouch_from_post(request.POST),
        )
    except ColorizeError as exc:
        messages.error(request, str(exc))
        return _back(request)
    messages.success(
        request,
        ngettext("Lote creado: %(count)s foto.", "Lote creado: %(count)s fotos.", batch.total)
        % {"count": batch.total},
    )
    return redirect("admin_colorize")


@admin_required
@require_POST
def colorize_batch_cancel(request, pk):
    batch = get_object_or_404(ColorizeBatch, pk=pk)
    colorize_batches.cancel(batch, request.user)
    messages.success(request, _("Lote «%(label)s» cancelado.") % {"label": batch.label})
    return redirect("admin_colorize")


# ---------------------------------------------------------------------------
# Restoring (docs/spec/restore.md)
# ---------------------------------------------------------------------------


def to_restore():
    """The visible photos «Para restaurar»: marked by the scanner, without a restored one."""
    return (
        Photo.objects.visible()
        .filter(needs_restore=True)
        .exclude(
            pk__in=PhotoVariant.objects.filter(kind=PhotoVariant.Kind.RESTORED).values("photo_id")
        )
    )


def ai_to_restore():
    """«Marcar todas las Para restaurar» with AI: those without an AI version, any mode."""
    return (
        Photo.objects.visible()
        .filter(needs_restore=True)
        .exclude(
            pk__in=PhotoVariant.objects.filter(kind=PhotoVariant.Kind.RESTORED, engine="ai").values(
                "photo_id"
            )
        )
    )


def _mark_for_tonight(request, photos, label, options):
    try:
        count = restore_ai_jobs.mark_many(request.user, photos, options, label)  # 403 if not
    except ColorizeError as exc:
        messages.error(request, str(exc))
        return _back(request)
    messages.success(
        request,
        ngettext(
            "%(count)s foto marcada para restaurar con IA de noche.",
            "%(count)s fotos marcadas para restaurar con IA de noche.",
            count,
        )
        % {"count": count},
    )
    return redirect("admin_colorize")


def restore_summary():
    restored = PhotoVariant.objects.filter(kind=PhotoVariant.Kind.RESTORED)
    jobs = ColorizeJob.objects.filter(operation=ColorizeJob.Operation.RESTORE).exclude(engine="ai")
    return {
        "restored": restored.count(),
        "to_restore": to_restore().count(),
        "queued": jobs.filter(status=ColorizeJob.Status.QUEUED).count(),
        "running": jobs.filter(status=ColorizeJob.Status.RUNNING).count(),
    }


def _mark_paid(request, photos, label, kind):
    """A batch with Google's AI: marked for tonight's batch (no «now» in batches)."""
    from catalog.colorize_views import paid_data
    from catalog.services import ai_edit_jobs

    try:
        count = ai_edit_jobs.mark_many(request.user, photos, kind, paid_data(request.POST), label)
    except ColorizeError as exc:
        messages.error(request, str(exc))
        return _back(request)
    messages.success(
        request,
        ngettext(
            "%(count)s foto marcada para la IA de Google esta noche.",
            "%(count)s fotos marcadas para la IA de Google esta noche.",
            count,
        )
        % {"count": count},
    )
    return redirect("admin_ai")


def restore_form_context(photos, label, hidden, user=None):
    """What the restore batch sheet needs: how many of `photos` have no restored version."""
    from catalog import presenters
    from catalog.services import restore_ai_jobs, restore_ai_steps
    from scanner.services import restore, restore_ai

    chosen = colorize_batches.restore_candidates(photos)
    context = {
        "batch_count": len(chosen),
        "batch_total": len(photos),
        "batch_label": label,
        "batch_hidden": hidden,
        "restore": {
            "options": restore.options_from({}),
            "strengths": presenters.DUST_STRENGTHS(),
            "color_photo": True,
        },
        "ai": None,
        "ai_count": 0,
    }
    # Restoring with AI (docs/spec/restore-ai.md): marked for the night queue, no «now».
    offered = restore_ai_steps.offered()
    if offered:
        ai_count = len(restore_ai_jobs.candidates(photos))
        context["ai_count"] = ai_count
        queued = restore_ai_jobs.queued_night().count()
        context["ai"] = {
            "count": ai_count,
            "offered": offered,
            "options": restore_ai.options_from({}, offered),
            "details": presenters.DETAIL_STRENGTHS(),
            "nights": restore_ai_steps.nights_text(queued + ai_count) if ai_count else "",
        }
    # Google's AI (docs/spec/ai-editing-gemini.md): at night, with the cost.
    context["paid"] = paid_batch(photos, "restore", user)
    return context


@admin_required
def restore_batch_sheet(request):
    """Sheet of the gallery selection: how many of the selected photos would be restored."""
    try:
        ids = batch_tagging.parse_ids(request.GET.get("ids"))
    except ValidationError as exc:
        return HttpResponseBadRequest(" ".join(exc.messages))
    photos = batch_tagging.photos_for(ids)
    if not photos:
        raise Http404
    label = ngettext("Selección de %(count)s foto", "Selección de %(count)s fotos", len(photos)) % {
        "count": len(photos)
    }
    context = restore_form_context(
        photos, label, {"ids": ",".join(str(p.pk) for p in photos)}, request.user
    )
    return render(request, "catalog/_restore_batch_sheet.html", context)


@admin_required
@require_POST
def restore_batch_create(request):
    """A batch from a gallery selection (`ids`), an event (`event_type` + `d`) or every
    photo «Para restaurar» (`all`)."""
    from catalog.restore_views import ai_options_from_post, is_ai, options_from_post

    ai = is_ai(request.POST)
    if request.POST.get("all"):
        photos = list(
            (ai_to_restore() if ai else to_restore()).order_by("pk")
        )  # all of them: the batch feeds a few at a time
        label = _("Para restaurar")
    elif request.POST.get("event_type", "").isdigit():
        event_type = get_object_or_404(EventType, pk=request.POST["event_type"])
        description = request.POST.get("d", "").strip()
        photos = colorize_batches.photos_of_event(event_type, description)
        label = description or str(event_type)
    else:
        try:
            ids = batch_tagging.parse_ids(request.POST.get("ids"))
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return _back(request)
        photos = batch_tagging.photos_for(ids)
        label = ngettext(
            "Selección de %(count)s foto", "Selección de %(count)s fotos", len(photos)
        ) % {"count": len(photos)}
    if ai:
        return _mark_for_tonight(request, photos, label, ai_options_from_post(request.POST))
    if request.POST.get("mode") == "gemini":
        return _mark_paid(request, photos, label, "restore")
    try:
        batch = colorize_batches.create_restore(
            request.user, photos, label, options_from_post(request.POST)
        )
    except ColorizeError as exc:
        messages.error(request, str(exc))
        return _back(request)
    messages.success(
        request,
        ngettext(
            "Restauración en lote: %(count)s foto.",
            "Restauración en lote: %(count)s fotos.",
            batch.total,
        )
        % {"count": batch.total},
    )
    return redirect("admin_colorize")
