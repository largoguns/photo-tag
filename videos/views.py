"""Memory video pages. Thin views: selection lives in services/sources, jobs in queue."""

import logging

from django.conf import settings
from django.contrib import messages
from django.core.cache import cache
from django.db.models import Count
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.http import require_POST

from accounts.permissions import admin_required
from accounts.services import audit
from catalog.models import EventType, Face, Person
from videos.forms import EventVideoForm, PersonVideoForm, parse_photo_picks, parse_picks
from videos.http import ranged_file_response
from videos.models import VideoJob, VideoSettings
from videos.services import auto, creation, freshness, listing, music, plays, queue, storage
from videos.services.sources import event as event_source
from videos.services.sources import person as person_source
from videos.services.sources import theme as theme_source
from videos.services.subsonic import Client, SubsonicError

logger = logging.getLogger("videos")
PREVIEW_SECONDS = 15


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


def _music_context(event_type):
    """Songs offered in the form, grouped; only «Sin música» without Navidrome (10.5)."""
    found = music.library()
    return {
        "music_available": found.available,
        "music_groups": music.choices_for(found, event_type) if found.available else [],
    }


def music_preview(request, song_id):
    """First 15 s of a library song, through PhotoTag (never a link to Navidrome)."""
    found = music.library()
    if not found.available or found.find(song_id) is None:
        raise Http404
    key = f"videos:music-preview:{song_id}"
    data = cache.get(key)
    if data is None:
        try:
            data = Client.from_settings().preview(song_id, seconds=PREVIEW_SECONDS)
        except SubsonicError as exc:
            logger.warning("event=music_preview_failed error=%s", exc)
            raise Http404 from None
        cache.set(key, data, settings.NAVIDROME_CACHE_SECONDS)
    response = HttpResponse(data, content_type="audio/mpeg")
    response["Cache-Control"] = "private, max-age=600"
    return response


def _combine_choices(person):
    """[(event type, photos)] with photos of the person, for «Combinar con»."""
    rows = (
        Face.objects.filter(
            person=person,
            status=Face.Status.ACTIVE,
            photo__discarded=False,
            photo__event_type__isnull=False,
        )
        .values("photo__event_type")
        .annotate(photos=Count("photo", distinct=True))
    )
    counts = {row["photo__event_type"]: row["photos"] for row in rows}
    return [(t, counts[t.pk]) for t in EventType.objects.filter(pk__in=counts)]


def _theme_view(request, event_type, person=None):
    """Theme or person + theme: Ken Burns options and the photos by chapter."""
    picks = None
    if request.method == "POST":
        form = EventVideoForm(request.POST)
        picks = parse_photo_picks(request.POST)
        if form.is_valid():
            try:
                job = creation.create_theme_video(
                    request.user, event_type, form.cleaned_data, picks, person=person
                )
            except queue.VideoQueueError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, _("Vídeo en preparación. Puedes seguir usando la app."))
                return redirect("video_detail", pk=job.pk)
    else:
        form = EventVideoForm()
    found = theme_source.select(event_type, person)
    chosen = picks if picks is not None else {pk for c in found.chapters for pk in c.chosen}
    if person is None:
        back_url, back_name = reverse("event_type_detail", args=[event_type.pk]), event_type
    else:
        back_url, back_name = reverse("person_detail", args=[person.pk]), person
    return render(
        request,
        "videos/new_theme.html",
        {
            "form": form,
            **_music_context(event_type),
            "event_type": event_type,
            "person": person,
            "found": found,
            "chosen": chosen,
            "chosen_count": len(chosen),
            "back_url": back_url,
            "back_name": back_name,
            "combine_choices": _combine_choices(person) if person else None,
        },
    )


def new_theme_video(request, pk):
    """«Crear vídeo» from an event type page: the type over the years, by chapters."""
    return _theme_view(request, get_object_or_404(EventType, pk=pk))


def new_person_video(request, pk):
    """«Crear vídeo» from a person page: options, live preview of the faces, submit.

    With «Combinar con» (?combine=<event type>) it becomes a person + theme video.
    """
    person = _person(pk)
    combine = request.POST.get("combine") or request.GET.get("combine")
    if combine and combine.isdigit():
        return _theme_view(request, get_object_or_404(EventType, pk=combine), person)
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
    context = {
        "form": form,
        **_music_context(None),
        "combine_choices": _combine_choices(person),
        **_preview_context(person, form),
    }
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
            **_music_context(event_type),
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
        "back_name": job.person or job.event_description or job.event_type,
    }


def video_detail(request, pk):
    job = _job(pk)
    if job.status == VideoJob.Status.DONE:
        freshness.refresh(job)  # the notice does not wait for the night
    context = {
        **_detail_context(request, job),
        "can_regenerate": job.stale and freshness.can_regenerate(request.user, job),
    }
    return render(request, "videos/detail.html", context)


@require_POST
def video_regenerate(request, pk):
    """«Volver a generar» an outdated manual video with the same options (9.3)."""
    job = _job(pk)
    try:
        again = freshness.regenerate(job, request.user)
    except queue.VideoQueueError as exc:
        messages.error(request, str(exc))
        return redirect("video_detail", pk=job.pk)
    messages.success(request, _("Vídeo en preparación. Puedes seguir usando la app."))
    return redirect("video_detail", pk=again.pk)


SOURCE_CHOICES = [
    ("", gettext_lazy("Todos")),
    ("person", gettext_lazy("Personas")),
    ("event", gettext_lazy("Eventos")),
    ("theme", gettext_lazy("Temáticas")),
]
ORIGIN_CHOICES = [
    ("", gettext_lazy("Todos")),
    (VideoJob.Origin.MANUAL, gettext_lazy("Manuales")),
    (VideoJob.Origin.AUTO, gettext_lazy("Automáticos")),
]


def video_list(request):
    """«Vídeos»: every video, filtered by source and origin (11)."""
    source = request.GET.get("source", "")
    origin = request.GET.get("origin", "")
    return render(
        request,
        "videos/list.html",
        {
            "videos": listing.all_videos(request.user, source, origin),
            "source": source,
            "origin": origin,
            "source_choices": SOURCE_CHOICES,
            "origin_choices": ORIGIN_CHOICES,
        },
    )


@admin_required
def video_admin(request):
    """Queue, history, automatic generation and space (11, 8.4, 9.2)."""
    video_settings = VideoSettings.load()
    if request.method == "POST":
        for field in ("auto_person", "auto_event", "auto_event_type"):
            setattr(video_settings, field, request.POST.get(field) == "on")
        video_settings.save()
        audit.log(
            request.user,
            "video.settings",
            person=video_settings.auto_person,
            event=video_settings.auto_event,
            event_type=video_settings.auto_event_type,
        )
        messages.success(request, _("Ajustes de los vídeos automáticos guardados."))
        return redirect("video_admin")
    ratio = auto.free_ratio()
    jobs = VideoJob.objects.select_related("requested_by")
    return render(
        request,
        "videos/admin.html",
        {
            "video_settings": video_settings,
            "waiting": list(queue.queued()),
            "running": jobs.filter(status=VideoJob.Status.RUNNING).first(),
            "history": list(jobs.exclude(status__in=VideoJob.ACTIVE_STATUSES)[:30]),
            "auto_bytes": storage.used_bytes(VideoJob.Origin.AUTO),
            "auto_limit": settings.VIDEO_AUTO_MAX_BYTES,
            "manual_bytes": storage.used_bytes(VideoJob.Origin.MANUAL),
            "free_percent": round(100 * ratio) if ratio is not None else None,
            "suspended": auto.suspended(),
            "auto_enabled": settings.VIDEO_AUTO_ENABLED,
            "auto_window": settings.VIDEO_AUTO_WINDOW,
            "auto_per_night": settings.VIDEO_AUTO_MAX_PER_NIGHT,
            "cleanup_percent": round(100 * settings.VIDEO_CLEANUP_FREE_RATIO),
        },
    )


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
    path = _stored(job, job.video_key)
    if plays.from_start(request, path.stat().st_size):
        plays.register(job, request.user)
    return ranged_file_response(request, path, "video/mp4")


def video_download(request, pk):
    job = _job(pk)
    path = _stored(job, job.video_key)
    plays.register(job, request.user)
    return ranged_file_response(
        request,
        path,
        "video/mp4",
        filename=creation.download_name(job),
        attachment=True,
    )


def video_thumbnail(request, pk):
    job = _job(pk)
    return ranged_file_response(request, _stored(job, job.thumbnail_key), "image/jpeg")
