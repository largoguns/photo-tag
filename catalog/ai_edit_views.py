"""Administration → «IA de pago» (docs/spec/ai-editing-gemini.md): the engine's status, the
month's budget, the queue and the batches, the last requests and the trials. The rules
live in catalog/services/ai_edit_jobs.py; web never sees the key."""

from django.contrib import messages
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from accounts.permissions import admin_required
from catalog.models import AiTrial
from catalog.services import ai_edit_jobs, text_ai, variant_storage, vetoes
from catalog.services.colorize_jobs import ColorizeError

AI_STUDIO_URL = "https://aistudio.google.com/"


@admin_required
def ai_admin(request):
    summary = ai_edit_jobs.summary()
    trials = summary["trials"]
    for trial in trials:
        trial.width, trial.height = trial.photo.width, trial.photo.height
        if trial.image_key:
            trial.before_src = reverse("admin_ai_trial_image", args=[trial.pk, "before"])
            trial.after_src = reverse("admin_ai_trial_image", args=[trial.pk, "after"])
    return render(
        request,
        "catalog/admin/ai.html",
        {
            "ai": summary,
            "ai_studio_url": AI_STUDIO_URL,
            "money": ai_edit_jobs.money,
            "text_ai": text_ai.panel(),
        },
    )


@admin_required
def text_ai_card(request):
    """The text engine's card alone: it refreshes itself while «Probar» is waiting."""
    return render(request, "catalog/admin/_text_ai.html", {"text_ai": text_ai.panel()})


@admin_required
@require_POST
def text_ai_test(request):
    """«Probar» of the text engine: the worker sends the fixed example on its next turn."""
    text_ai.request_test(request.user)
    messages.success(request, _("Prueba pedida: el resultado sale aquí en menos de un minuto."))
    return redirect(reverse("admin_ai") + "#text-ai-title")


@admin_required
@require_POST
def text_ai_resume(request):
    text_ai.resume(request.user)
    messages.success(request, _("La IA de texto vuelve a funcionar."))
    return redirect(reverse("admin_ai") + "#text-ai-title")


@admin_required
@require_POST
def ai_check(request):
    ai_edit_jobs.request_check(request.user)
    messages.success(request, _("Comprobación pedida: el resultado sale aquí en un minuto."))
    return redirect("admin_ai")


@admin_required
@require_POST
def ai_resume(request):
    ai_edit_jobs.resume(request.user)
    messages.success(request, _("La IA de Google vuelve a funcionar."))
    return redirect("admin_ai")


@admin_required
@require_POST
def trial_save(request, pk):
    trial = get_object_or_404(AiTrial.objects.select_related("photo"), pk=pk)
    try:
        ai_edit_jobs.save_trial(request.user, trial)
    except ColorizeError as exc:
        messages.error(request, str(exc))
        return redirect("admin_ai")
    messages.success(request, _("Guardada como versión de la foto."))
    return redirect("photo_detail", pk=trial.photo_id)


@admin_required
def trial_image(request, pk, side):
    """The two sides of a trial in the comparator: the original and the AI's result, with
    the viewer's vetoes like any image."""
    from scanner.services import images

    trial = get_object_or_404(AiTrial.objects.select_related("photo"), pk=pk)
    if side == "before":
        path = images.photo_path(trial.photo.file_name)
    elif side == "after" and trial.image_key:
        path = variant_storage.path(trial.image_key)
    else:
        raise Http404
    if not path.exists():
        raise Http404
    boxes = vetoes.faces_to_blur(request.user, trial.photo)
    if boxes:
        from django.http import HttpResponse

        data = vetoes.blurred_jpeg(path, boxes, trial.photo.width)
        response = HttpResponse(data, content_type="image/jpeg")
    else:
        response = FileResponse(path.open("rb"), content_type="image/jpeg")
    response["Cache-Control"] = "private, no-store"
    return response
