"""Narrated anecdotes and their videos (docs/spec/anecdote-videos.md): uploading the
narration («Cuéntala»), the people it names, listening to it, the anecdote's page, its
video (create, replace with confirmation, cancel) and the «solution reached» beacon."""

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from catalog import presenters
from catalog.models import AnecdoteSeen, Person
from catalog.services import anecdote_mood, anecdote_people, anecdotes, narration, story_storage
from videos.http import ranged_file_response
from videos.services import anecdote_jobs, music, queue
from videos.services.sources import anecdote as video_source


def _visible_or_404(user, pk):
    return get_object_or_404(anecdotes.visible_for(user), pk=pk)


# ---------------------------------------------------------------------------
# «Cuéntala»: the recording, its text and the people it names
# ---------------------------------------------------------------------------


def _teller(request):
    if request.POST.get("teller") != "person":
        return None
    pk = request.POST.get("told_by_id", "")
    return Person.objects.filter(pk=pk).first() if pk.isdigit() else None


def people_rows(detection, user):
    """The step 2 chips: ids, names, avatars and how each one was said, never more."""
    from catalog.services.avatars import avatar_faces

    persons = [c.person for c in detection.candidates if c.person is not None]
    persons += [p for c in detection.candidates for p, _score in c.candidates]
    faces = avatar_faces({p.pk for p in persons})
    narrator = detection.narrator
    relations = None
    if narrator is not None and any(c.candidates for c in detection.candidates):
        from catalog.services import kinship, vetoes

        relations = kinship.relations_for(narrator, hidden=vetoes.vetoed_ids(user))

    def person_row(person):
        return {"id": person.pk, "name": person.shown_name, "avatar": faces.get(person.pk)}

    rows = {"protagonists": [], "mentioned": [], "doubts": [], "unknown": []}
    for candidate in detection.candidates:
        if candidate.role == anecdote_people.UNKNOWN:
            rows["unknown"].append({"said": candidate.evidence})
        elif candidate.role == anecdote_people.AMBIGUOUS:
            options = []
            for person, _score in candidate.candidates:
                option = person_row(person)
                option["relation"] = anecdote_people.relation_label(person, narrator, relations)
                options.append(option)
            rows["doubts"].append({"said": candidate.evidence, "options": options})
        else:
            row = person_row(candidate.person) | {
                "how": anecdote_people.how_said(candidate, narrator)
            }
            key = "protagonists" if candidate.role == anecdote_people.PROTAGONIST else "mentioned"
            rows[key].append(row)
    return rows


@require_POST
def anecdote_narration(request):
    """«Siguiente» of step 1: keeps the recording for a day, transcribes it and finds the
    people it names. JSON with the upload, the text and the step 2 HTML."""
    try:
        upload = narration.receive(request.user, request.FILES.get("audio"))
    except ValidationError as exc:
        return JsonResponse({"error": exc.messages[0]}, status=400)
    except Exception:  # noqa: BLE001 - a broken file must not lose the sheet
        return JsonResponse(
            {"error": _("No se ha podido guardar la grabación. Vuelve a intentarlo.")}, status=400
        )
    understood = bool(upload.text)
    people = {"protagonists": [], "mentioned": [], "doubts": [], "unknown": []}
    needs_link = False
    if understood:
        narrator = anecdote_people.narrator_for(request.user, _teller(request))
        detection = anecdote_people.detect(upload.text, narrator, request.user)
        people = people_rows(detection, request.user)
        needs_link = detection.needs_link
    html = render_to_string(
        "catalog/anecdotes/_people.html",
        {"people": people, "understood": understood, "needs_link": needs_link},
        request=request,
    )
    return JsonResponse(
        {
            "upload": upload.pk,
            "seconds": upload.seconds,
            "text": upload.text,
            "stt": understood,
            "people": people,
            "html": html,
        }
    )


def anecdote_narrate_form(request, pk):
    """«Volver a narrar» (or «Narrarla» an old one): the recording sheet's body."""
    anecdote = _visible_or_404(request.user, pk)
    if not anecdotes.can_change(request.user, anecdote):
        return HttpResponse(status=403)
    minimum, maximum = narration.limits()
    return render(
        request,
        "catalog/anecdotes/_narrate.html",
        {
            "anecdote": anecdote,
            "min_seconds": minimum,
            "max_seconds": maximum,
            "next": request.GET.get("next") or reverse("anecdote_detail", args=[anecdote.pk]),
        },
    )


@require_POST
def anecdote_narrate(request, pk):
    """Publishes the new narration of an anecdote; with «replace_text», its text too."""
    anecdote = _visible_or_404(request.user, pk)
    upload = narration.upload_for(request.user, request.POST.get("narration_upload"))
    if upload is None:
        messages.error(request, _("Graba la anécdota antes de guardarla."))
        return redirect(_safe_next(request, reverse("anecdote_detail", args=[anecdote.pk])))
    replace_text = request.POST.get("replace_text") == "1" and upload.text
    new_text = upload.text
    narration.renarrate(request.user, anecdote, upload)  # PermissionDenied → 403
    if replace_text:
        try:
            values = anecdotes.clean(
                [p.pk for p in anecdote.protagonists.all()],
                new_text,
                anecdote.era_year,
                anecdote.era_precision,
                anecdote.told_by_id,
                anecdote.photo_id,
            )
        except ValidationError as exc:
            messages.error(request, exc.messages[0])
        else:
            anecdotes.edit(request.user, anecdote, **values)
    messages.success(
        request, _("Narración guardada. Tardará un poco en estar lista para el vídeo.")
    )
    return redirect(_safe_next(request, reverse("anecdote_detail", args=[anecdote.pk])))


def anecdote_narration_audio(request, pk):
    """The narration as it was told, only for whoever has the anecdote complete."""
    anecdote = _visible_or_404(request.user, pk)
    if not narration.can_listen(request.user, anecdote):
        raise Http404
    path = story_storage.path(anecdote.narration_key)
    if not path.exists():
        raise Http404
    return ranged_file_response(request, path, "audio/mp4")


# ---------------------------------------------------------------------------
# The anecdote's page and its video
# ---------------------------------------------------------------------------


def video_state(user, anecdote):
    """What the page and the strip say about the anecdote's video."""
    video = anecdote_jobs.current(anecdote)
    job = anecdote_jobs.active_job(anecdote)
    code = video_source.missing(anecdote) if job is None else ""
    can_make = anecdote_jobs.can_make(user, anecdote)
    return {
        "video": video,
        "job": job,
        "missing": code,
        "missing_message": video_source.missing_message(code) if code else "",
        "can_make": can_make,
        "outdated": can_make and anecdote_jobs.outdated(anecdote),
        "far_from_told": can_make and narration.far_from_told(anecdote),
        "can_use_told": can_make and bool(anecdote.narration_transcript.strip()),
        "can_listen": narration.can_listen(user, anecdote),
        "mood": can_make and anecdote_mood.name_of(anecdote.mood),
        "mood_by_ai": anecdote.mood_source != anecdote.QuestionSource.AUTHOR,
        "mood_without_songs": can_make
        and bool(anecdote.mood)
        and anecdote_jobs.mood_without_songs(anecdote, music.library()),
    }


def anecdote_detail(request, pk):
    """One anecdote: its card, its video (if the user may see it) and, for its author and
    the administrators, its narration and video controls."""
    from catalog.anecdote_views import decorate

    anecdote = _visible_or_404(request.user, pk)
    anecdote = decorate(request.user, [anecdote])[0]
    return render(
        request,
        "catalog/anecdotes/detail.html",
        {
            "anecdote": anecdote,
            "state": video_state(request.user, anecdote),
            "people_json": presenters.people_json(user=request.user),
        },
    )


def anecdote_video_status(request, pk):
    """«Generando el vídeo… N %» refreshed (HTMX, every 3 s while there is a job): the
    controls of the anecdote's page or, with part=prep, its card of «En preparación».
    Once the job is over, the page reloads (the thumbnail, the notices, the strips)."""
    anecdote = _visible_or_404(request.user, pk)
    if not anecdote_jobs.can_make(request.user, anecdote):
        return HttpResponse(status=403)
    state = video_state(request.user, anecdote)
    if state["job"] is None:
        response = HttpResponse(status=204)
        response["HX-Refresh"] = "true"
        return response
    if request.GET.get("part") == "prep":
        from catalog.anecdote_views import prep_decorate

        anecdote = prep_decorate([anecdote])[0]
        return render(request, "catalog/anecdotes/_prep_card.html", {"anecdote": anecdote})
    return render(
        request,
        "catalog/anecdotes/_video_controls.html",
        {"anecdote": anecdote, "state": state},
    )


def _safe_next(request, default):
    from django.utils.http import url_has_allowed_host_and_scheme

    url = request.POST.get("next") or request.GET.get("next") or ""
    if url and url_has_allowed_host_and_scheme(
        url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return url
    return default


def anecdote_video_form(request, pk):
    """«Crear vídeo» / «Rehacer el vídeo»: format, music and pause (3.7). POST queues it;
    with a video already there it needs «replace=1»: without it, 409 and the page asks to
    confirm again."""
    from django.conf import settings

    from videos.views import _music_context

    anecdote = _visible_or_404(request.user, pk)
    if not anecdote_jobs.can_make(request.user, anecdote):
        return HttpResponse(status=403)
    back = _safe_next(request, reverse("anecdote_detail", args=[anecdote.pk]))
    has_video = anecdote_jobs.current(anecdote) is not None
    values = {"format": "landscape", "pause": settings.ANECDOTE_VIDEO_PAUSE_SECONDS}
    values["music"] = "auto"
    versions = request.method != "POST" or bool(request.POST.get("versions"))
    error, status, confirm = "", 200, False
    if request.method == "POST":
        values = anecdote_jobs.clean_options(request.POST)
        try:
            anecdote_jobs.create(
                request.user,
                anecdote,
                request.POST,
                replace=request.POST.get("replace") == "1",
                versions=versions,
            )
        except anecdote_jobs.AlreadyHasVideo:
            confirm, status = True, 409
        except PermissionDenied:
            return HttpResponse(status=403)
        except queue.VideoQueueError as exc:
            error = str(exc)
        else:
            messages.success(request, _("Vídeo en preparación. Puedes seguir usando la app."))
            return redirect(back)
    missing = video_source.missing(anecdote)
    music_context = _music_context(None, values.get("music"))
    found = music.library()
    context = {
        "anecdote": anecdote,
        "has_video": has_video,
        "pauses": anecdote_jobs.PAUSES,
        "values": values,
        "versions": versions,
        "error": error,
        "confirm_replace": confirm,
        "next": back,
        "missing": missing,
        "missing_message": video_source.missing_message(missing),
        "headline": video_source.question_for(anecdote) or "",
        "music_warning": anecdote_jobs.music_warning(found),
        "music_explanation": anecdote_jobs.music_explanation(anecdote, found),
        "anecdote_game": anecdotes.game_enabled(),
    } | music_context
    return render(request, "catalog/anecdotes/video_form.html", context, status=status)


@require_POST
def anecdote_video_cancel(request, pk):
    anecdote = _visible_or_404(request.user, pk)
    job = anecdote_jobs.active_job(anecdote)
    if job is not None:
        queue.cancel(job, request.user)  # PermissionDenied → 403
        messages.success(request, _("Vídeo cancelado."))
    return redirect(_safe_next(request, reverse("anecdote_detail", args=[anecdote.pk])))


def anecdote_video_player(request, pk):
    """The player's body: the video and, once the anecdote is complete for the user, its
    protagonists and the whole text («after» refreshes it on closing)."""
    from catalog.anecdote_views import decorate

    anecdote = _visible_or_404(request.user, pk)
    video = anecdote_jobs.current(anecdote)
    if video is None:
        raise Http404
    anecdote = decorate(request.user, [anecdote])[0]
    template = (
        "catalog/anecdotes/_player_after.html"
        if request.GET.get("part") == "after"
        else "catalog/anecdotes/_player.html"
    )
    return render(
        request,
        template,
        {
            "anecdote": anecdote,
            "video": video,
            "reveal_at": (video.options or {}).get("reveal_at") or 0,
        },
    )


@require_POST
def anecdote_video_seen(request, pk):
    """sendBeacon when the player reaches the solution: the anecdote counts as seen."""
    anecdote = _visible_or_404(request.user, pk)
    if anecdote_jobs.current(anecdote) is None:
        return HttpResponse(status=404)
    anecdotes.mark_seen(request.user, [anecdote], AnecdoteSeen.Source.VIDEO)
    return HttpResponse(status=204)
