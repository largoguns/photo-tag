"""Memory video pages. Thin views: selection lives in services/sources, jobs in queue."""

from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from catalog.models import EventType, Person
from videos.forms import EventVideoForm, PersonVideoForm, parse_photo_picks, parse_picks
from videos.http import ranged_file_response
from videos.models import VideoJob
from videos.services import creation, queue, storage
from videos.services.sources import event as event_source
from videos.services.sources import person as person_source


def _person(pk):
    person = get_object_or_404(Person, pk=pk)
    return person.resolved() if person.merged_into_id else person


def _preview_context(person, form):
    found = person_source.select(person, form.selection_options())
    return {
        "person": person,
        "found": found,
        "min_years": person_source.MIN_YEARS,
        "first_year": found.first_year,
        "last_year": found.last_year,
    }


def new_person_video(request, pk):
    """«Crear vídeo» from a person page: options, live preview of the faces, submit."""
    person = _person(pk)
    if request.method == "POST":
        form = PersonVideoForm(request.POST)
        if form.is_valid():
            found = person_source.select(person, form.selection_options())
            picks = parse_picks(request.POST, found)
            try:
                job = creation.create_person_video(request.user, person, form.cleaned_data, picks)
            except queue.VideoQueueError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, _("Vídeo en preparación. Puedes seguir usando la app."))
                return redirect("video_detail", pk=job.pk)
    else:
        form = PersonVideoForm()
    context = {"form": form, **_preview_context(person, form)}
    return render(request, "videos/new_person.html", context)


def person_video_preview(request, pk):
    """HTMX: the faces that would be used with the options in the query string."""
    person = _person(pk)
    form = PersonVideoForm(request.GET)
    context = {**_preview_context(person, form), "oob": True}
    return render(request, "videos/_person_preview.html", context)


def new_event_video(request, type_pk):
    """«Crear vídeo» from an event page: options and the photos to use."""
    event_type = get_object_or_404(EventType, pk=type_pk)
    description = (request.POST.get("d") or request.GET.get("d") or "").strip()
    found = event_source.select(event_type, description)
    if not found.photos:
        raise Http404
    picks = None
    if request.method == "POST":
        form = EventVideoForm(request.POST)
        picks = parse_photo_picks(request.POST)
        if form.is_valid():
            try:
                job = creation.create_event_video(
                    request.user, event_type, description, form.cleaned_data, picks
                )
            except queue.VideoQueueError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, _("Vídeo en preparación. Puedes seguir usando la app."))
                return redirect("video_detail", pk=job.pk)
    else:
        form = EventVideoForm()
    chosen = picks if picks is not None else found.chosen
    return render(
        request,
        "videos/new_event.html",
        {
            "form": form,
            "event_type": event_type,
            "found": found,
            "chosen": chosen,
            "chosen_count": len([p for p in found.photos if p.pk in chosen]),
            "back_url": creation.source_url(
                VideoJob(
                    source_type=VideoJob.SourceType.EVENT,
                    event_type=event_type,
                    event_description=found.title,
                )
            ),
        },
    )


def _job(pk):
    return get_object_or_404(
        VideoJob.objects.select_related("person", "requested_by", "event_type"), pk=pk
    )


def _detail_context(request, job):
    return {
        "job": job,
        "position": queue.position(job),
        "can_cancel": job.is_active and queue.can_cancel(request.user, job),
        "can_delete": queue.can_delete(request.user, job),
        "back_url": creation.source_url(job),
        "back_name": job.person if job.person_id else job.event_description,
    }


def video_detail(request, pk):
    job = _job(pk)
    return render(request, "videos/detail.html", _detail_context(request, job))


def video_status(request, pk):
    """HTMX polling target of the detail page while the video is being made."""
    job = _job(pk)
    return render(request, "videos/_status.html", _detail_context(request, job))


@require_POST
def video_cancel(request, pk):
    job = _job(pk)
    queue.cancel(job, request.user)
    messages.success(request, _("Vídeo cancelado."))
    return redirect("video_detail", pk=job.pk)


@require_POST
def video_delete(request, pk):
    job = _job(pk)
    back = creation.source_url(job) or reverse("home")
    queue.delete(job, request.user)
    messages.success(request, _("Vídeo borrado."))
    return redirect(back)


def _stored(job, key):
    if job.status != VideoJob.Status.DONE or not storage.exists(key):
        raise Http404
    return storage.path(key)


def video_file(request, pk):
    job = _job(pk)
    return ranged_file_response(request, _stored(job, job.video_key), "video/mp4")


def video_download(request, pk):
    job = _job(pk)
    return ranged_file_response(
        request,
        _stored(job, job.video_key),
        "video/mp4",
        filename=creation.download_name(job),
        attachment=True,
    )


def video_thumbnail(request, pk):
    job = _job(pk)
    return ranged_file_response(request, _stored(job, job.thumbnail_key), "image/jpeg")
