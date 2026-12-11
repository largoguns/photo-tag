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
from catalog import http as image_http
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


def _person(pk, user=None):
    from catalog.services import vetoes

    person = get_object_or_404(Person, pk=pk)
    if vetoes.person_hidden(user, person):
        raise Http404  # vetoed by this user (docs/spec/vetoes.md)
    return person.resolved() if person.merged_into_id else person


def _preview_context(person, form):
    found = person_source.select(person, form.selection_options(), manual=True)
    return {
        "person": person,
        "found": found,
        "min_years": found.min_years,
        "first_year": found.first_year,
        "last_year": found.last_year,
    }


def _licences(rows):
    """{Navidrome id: licence} of the imported songs among `rows` (docs/spec/music-tags.md)."""
    from videos.models import ImportedSong

    ids = [row[0].id for row in rows]
    found = ImportedSong.objects.filter(navidrome_id__in=ids).exclude(license_name="")
    return dict(found.values_list("navidrome_id", "license_name"))


def _music_context(event_type, chosen=None):
    """Music section of the forms; only «Sin música» without Navidrome (10.5).

    Songs are not listed in the form: a sheet searches them (music_search), so a library
    of thousands of songs works like one of ten.
    """
    found = music.library()
    has_songs = found.available and bool(music.choices_for(found, event_type))
    pinned = chosen if chosen not in (None, "", "none", "auto") else None
    # Tag chips, preselected with the video's tags (docs/spec/music-tags.md).
    tags = music.available_tags(found) if has_songs else []
    keys = {key for key, _label in tags}
    selected = [key for key in music.video_tags(event_type) if key in keys]
    rows, has_more = (
        music.search(found, "", event_type, 1, pinned, selected) if has_songs else ([], False)
    )
    return {
        "music_tags": tags,
        "music_selected_tags": selected,
        "music_licences": _licences(rows),
        "music_available": found.available,
        "music_has_songs": has_songs,
        "music_song": found.find(pinned)[0] if pinned and found.find(pinned) else None,
        "music_rows": rows,
        "music_more": has_more,
        "music_page": 1,
        "music_type": event_type,
        "music_chosen": pinned,
    }


def music_search(request):
    """HTMX: songs of the sheet matching the search, 20 per page (10.2)."""
    found = music.library()
    if not found.available:
        raise Http404
    type_id = request.GET.get("type", "")
    event_type = EventType.objects.filter(pk=type_id).first() if type_id.isdigit() else None
    page = int(request.GET["page"]) if request.GET.get("page", "").isdigit() else 1
    chosen = request.GET.get("music") or None
    tags = [tag for tag in request.GET.getlist("tag") if tag]
    rows, has_more = music.search(found, request.GET.get("q", ""), event_type, page, chosen, tags)
    return render(
        request,
        "videos/_music_results.html",
        {
            "music_rows": rows,
            "music_licences": _licences(rows),
            "music_more": has_more,
            "music_page": page,
            "music_type": event_type,
            "music_chosen": chosen,
            "query": request.GET.get("q", ""),
        },
    )


def music_choice(request):
    """HTMX: the chip with the chosen song, refreshed when the choice changes."""
    found = music.library()
    chosen = request.GET.get("music") or ""
    hit = found.find(chosen) if found.available else None
    return render(request, "videos/_music_choice.html", {"music_song": hit[0] if hit else None})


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


ALL_PHOTOS = "all"  # «Combinar con» → «Todas sus fotos»


def _combine_context(person):
    """«Combinar con»: every photo of the person, then each event type they appear in."""
    faces = Face.objects.filter(
        person=person, status=Face.Status.ACTIVE, photo__discarded=False, photo__scan__reviewed=True
    )
    rows = (
        faces.filter(photo__events__isnull=False)
        .values("photo__events__event_type")
        .annotate(photos=Count("photo", distinct=True))
    )
    counts = {row["photo__events__event_type"]: row["photos"] for row in rows}
    return {
        "combine_all": faces.values("photo").distinct().count(),
        "combine_choices": [(t, counts[t.pk]) for t in EventType.objects.filter(pk__in=counts)],
    }


def _theme_view(request, event_type, person=None):
    """Ken Burns by chapters: a theme, a person + theme or (no type) all of a person."""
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
    found = theme_source.select(event_type, person, manual=True)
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
            **_music_context(event_type, form["music"].value()),
            "event_type": event_type,
            "person": person,
            "found": found,
            "chosen": chosen,
            "chosen_count": len(found.items(chosen)),
            "pace": found.pace(chosen),
            "back_url": back_url,
            "back_name": back_name,
            "combine": event_type.pk if event_type else ALL_PHOTOS,
            **(_combine_context(person) if person else {}),
        },
    )


def new_theme_video(request, pk):
    """«Crear vídeo» from an event type page: the type over the years, by chapters."""
    return _theme_view(request, get_object_or_404(EventType, pk=pk))


def new_person_video(request, pk):
    """«Crear vídeo» from a person page: options, live preview of the faces, submit.

    With «Combinar con» (?combine=<event type>) it becomes a person + theme video.
    """
    person = _person(pk, request.user)
    combine = request.POST.get("combine") or request.GET.get("combine")
    if combine == ALL_PHOTOS:
        return _theme_view(request, None, person)
    if combine and combine.isdigit():
        return _theme_view(request, get_object_or_404(EventType, pk=combine), person)
    if request.method == "POST":
        form = PersonVideoForm(request.POST)
        if form.is_valid():
            found = person_source.select(person, form.selection_options(), manual=True)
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
        **_music_context(None, form["music"].value()),
        **_combine_context(person),
        **_preview_context(person, form),
    }
    return render(request, "videos/new_person.html", context)


def person_video_preview(request, pk):
    """HTMX: the faces that would be used with the options in the query string."""
    person = _person(pk, request.user)
    form = PersonVideoForm(request.GET)
    context = {**_preview_context(person, form), "oob": True}
    return render(request, "videos/_person_preview.html", context)


def new_event_video(request, type_pk):
    """«Crear vídeo» from an event page: options and the photos to use."""
    event_type = get_object_or_404(EventType, pk=type_pk)
    description = (request.POST.get("d") or request.GET.get("d") or "").strip()
    found = event_source.select(event_type, description, manual=True)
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
            **_music_context(event_type, form["music"].value()),
            "event_type": event_type,
            "found": found,
            "chosen": chosen,
            "chosen_count": len(found.items(chosen)),
            "pace": found.pace(chosen),
            "back_url": creation.source_url(
                VideoJob(
                    source_type=VideoJob.SourceType.EVENT,
                    event_type=event_type,
                    event_description=found.title,
                )
            ),
        },
    )


def _job(pk, user=None):
    job = get_object_or_404(
        VideoJob.objects.select_related("person", "requested_by", "event_type"), pk=pk
    )
    if listing.hidden_from(user, job):
        raise Http404  # a video of a person this user vetoed
    return job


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
    job = _job(pk, request.user)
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
    job = _job(pk, request.user)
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
        for field in ("auto_person", "auto_event", "auto_event_type", "auto_birthday"):
            setattr(video_settings, field, request.POST.get(field) == "on")
        video_settings.save()
        audit.log(
            request.user,
            "video.settings",
            person=video_settings.auto_person,
            event=video_settings.auto_event,
            event_type=video_settings.auto_event_type,
            birthday=video_settings.auto_birthday,
        )
        messages.success(request, _("Ajustes de los vídeos automáticos guardados."))
        return redirect("video_admin")
    ratio = auto.free_ratio()
    jobs = VideoJob.objects.select_related("requested_by")
    history = list(jobs.exclude(status__in=VideoJob.ACTIVE_STATUSES)[:30])
    for job in history:  # the pause before its source gets another automatic video
        job.remake_from = (
            auto.remake_from(job)
            if job.origin == VideoJob.Origin.AUTO
            and job.status == VideoJob.Status.DONE
            and job.source_type != VideoJob.SourceType.ANECDOTE
            and not auto.is_birthday(job.options)
            else None
        )
    next_kind = next(
        (kind for kind in auto.turns(video_settings) if video_settings.enabled_for(kind)), None
    )
    return render(
        request,
        "videos/admin.html",
        {
            "video_settings": video_settings,
            "waiting": list(queue.queued()),
            "running": jobs.filter(status=VideoJob.Status.RUNNING).first(),
            "history": history,
            "next_kind": VideoJob.SourceType(next_kind).label if next_kind else "",
            "repeated": auto.repeated(),
            "auto_bytes": storage.used_bytes(VideoJob.Origin.AUTO, exclude_anecdotes=True),
            "auto_limit": settings.VIDEO_AUTO_MAX_BYTES,
            "manual_bytes": storage.used_bytes(VideoJob.Origin.MANUAL, exclude_anecdotes=True),
            # Never cleaned up automatically (docs/spec/anecdote-videos.md, 4.4).
            "anecdote_bytes": storage.used_bytes(source_type=VideoJob.SourceType.ANECDOTE),
            "free_percent": round(100 * ratio) if ratio is not None else None,
            "suspended": auto.suspended(),
            "auto_enabled": settings.VIDEO_AUTO_ENABLED,
            "auto_window": settings.VIDEO_AUTO_WINDOW,
            "auto_per_night": settings.VIDEO_AUTO_MAX_PER_NIGHT,
            "auto_cooldown": settings.VIDEO_AUTO_COOLDOWN_DAYS,
            "cleanup_percent": round(100 * settings.VIDEO_CLEANUP_FREE_RATIO),
        },
    )


def video_status(request, pk):
    """HTMX polling target of the detail page while the video is being made."""
    job = _job(pk, request.user)
    return render(request, "videos/_status.html", _detail_context(request, job))


@require_POST
def video_cancel(request, pk):
    job = _job(pk, request.user)
    queue.cancel(job, request.user)
    messages.success(request, _("Vídeo cancelado."))
    return redirect("video_detail", pk=job.pk)


@require_POST
def video_delete(request, pk):
    job = _job(pk, request.user)
    back = creation.source_url(job) or reverse("home")
    queue.delete(job, request.user)
    messages.success(request, _("Vídeo borrado."))
    return redirect(back)


def _stored(job, key):
    if job.status != VideoJob.Status.DONE or not storage.exists(key):
        raise Http404
    return storage.path(key)


def video_file(request, pk):
    job = _job(pk, request.user)
    path = _stored(job, job.video_key)
    if plays.from_start(request, path.stat().st_size):
        plays.register(job, request.user)
    # A video never changes its file: with its version in the URL, the browser keeps it.
    current = image_http.is_current(request, job.video_version)
    response = ranged_file_response(
        request, path, "video/mp4", cache_control=image_http.IMMUTABLE if current else None
    )
    return image_http.mark(response)


def video_download(request, pk):
    job = _job(pk, request.user)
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
    job = _job(pk, request.user)
    path = _stored(job, job.thumbnail_key)
    return image_http.image_response(request, version=job.thumbnail_version, path=path)
