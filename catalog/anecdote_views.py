"""Family anecdotes (docs/spec/anecdotes.md): the page, the writing sheet with its preview,
the photo picker, revealing and guessing, reports and taking one out of the quiz."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from accounts.permissions import admin_required
from accounts.services import audit
from catalog import presenters
from catalog.models import Anecdote, AnecdoteSeen, EventType, PhotoEvent
from catalog.services import (
    anecdote_mood,
    anecdote_question,
    anecdote_title,
    anecdotes,
    narration,
    stories,
    stt,
)

PAGE_SIZE = 200


def _back(request, default=None):
    url = request.POST.get("next") or request.GET.get("next") or ""
    if url and url_has_allowed_host_and_scheme(
        url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return url
    return default or reverse("anecdote_list")


def _game_only():
    """The routes of the anecdote game answer 404 in story mode."""
    if not anecdotes.game_enabled():
        raise Http404


def decorate(user, rows, revealed=None, playable=None):
    """Each anecdote with what the user may see of it and the actions they have. In story
    mode, always complete; in game mode, complete (their own, seen or out of the quiz) or
    with the names hidden."""
    rows = list(rows)
    ids = [a.pk for a in rows]
    game = anecdotes.game_enabled()
    if not game:
        revealed, playable = set(ids), set()
    revealed = anecdotes.revealed_ids(user, ids) if revealed is None else revealed
    if playable is None:
        playable = set(anecdotes.playable_for(user).filter(pk__in=ids).values_list("pk", flat=True))
    reported = set(
        Anecdote.objects.filter(pk__in=ids, reports__status="open").values_list("pk", flat=True)
    )
    from catalog.services.avatars import avatar_faces

    faces = avatar_faces({p.pk for a in rows for p in a.protagonists.all()})
    for anecdote in rows:
        for person in anecdote.protagonists.all():
            person.avatar_id = faces.get(person.pk)
        anecdote.game = game
        anecdote.complete = anecdote.pk in revealed or anecdote.hidden_from_quiz
        anecdote.shown_text = anecdote.text if anecdote.complete else anecdotes.masked(anecdote)
        anecdote.headline = anecdote_title.headline(anecdote)
        anecdote.can_play = anecdote.pk in playable and not anecdote.complete
        anecdote.editable = anecdotes.can_change(user, anecdote)
        anecdote.can_hide = game and anecdote.complete and anecdotes.can_hide(user, anecdote)
        anecdote.has_report = anecdote.pk in reported
        anecdote.open_reports = (
            list(anecdotes.open_reports(anecdote))
            if anecdote.has_report and anecdotes.can_decide(user, anecdote)
            else []
        )
        anecdote.can_report = anecdote.complete and anecdote.author_id != user.pk
    return rows


VIDEO_PAGE = 24
FILTERS = ("unseen", "mine")
STORY_FILTERS = ("mine",)  # and «De…» (?person=)
CHIP_PEOPLE = 3  # protagonists on a card; the rest, «+N»


def _filters():
    return FILTERS if anecdotes.game_enabled() else STORY_FILTERS


def _video_rows(user, revealed, chosen, person=None):
    """Anecdotes with a video, newest first; «Sin ver» (game) and «Mías» filters, and
    «De…» (the ones a person is a protagonist of)."""
    from videos.models import VideoJob

    rows = (
        anecdotes.visible_for(user)
        .filter(video__status=VideoJob.Status.DONE)
        .exclude(video__video_key="")
        .select_related("video")
        .order_by("-video__finished_at", "-pk")
    )
    if chosen == "mine":
        rows = rows.filter(author=user)
    elif chosen == "unseen":
        rows = rows.exclude(pk__in=revealed)
    if person is not None:
        rows = rows.filter(protagonists=person)
    return rows


def _mood_lines(rows, user):
    """The ⋮ menu of the video cards, for the author and the administrators: «Tono: …»
    and whether that tone has no songs (Navidrome's library is cached)."""
    from videos.services import anecdote_jobs, music

    found = None
    for anecdote in rows:
        anecdote.editable = anecdotes.can_change(user, anecdote)
        anecdote.mood_name = anecdote.editable and anecdote_mood.name_of(anecdote.mood)
        anecdote.mood_by_ai = anecdote.mood_source != Anecdote.QuestionSource.AUTHOR
        anecdote.mood_without_songs = False
        if anecdote.mood_name:
            found = found or music.library()
            anecdote.mood_without_songs = anecdote_jobs.mood_without_songs(anecdote, found)


def _preparing(user):
    """«En preparación»: the user's anecdotes without a video (every one for an
    administrator), with the chip that says what they are waiting for."""
    from videos.services import anecdote_jobs

    return prep_decorate(list(anecdote_jobs.preparing_for(user)[:PAGE_SIZE]))


def prep_decorate(rows):
    """The cards of «En preparación»: their chip, title and far-from-told warning."""
    from videos.services import anecdote_jobs

    for anecdote in rows:
        code, job = anecdote_jobs.state(anecdote)
        anecdote.prep_state = code
        anecdote.prep_job = job
        anecdote.headline = anecdote_title.headline(anecdote)
        anecdote.game = anecdotes.game_enabled()
        anecdote.far_from_told = bool(
            anecdote.narration_transcript.strip()
        ) and narration.far_from_told(anecdote)
    return rows


def _chosen_person(user, value):
    """The person of «De…», if the user may see them (vetoes respected)."""
    from catalog.models import Person
    from catalog.services import vetoes

    if not str(value or "").isdigit():
        return None
    return vetoes.hide(Person.objects.filter(pk=value), user).first()


def _card_people(rows):
    """Story mode: the first protagonists of each card with their faces, and «+N»."""
    from catalog.services.avatars import avatar_faces

    people = {a.pk: list(a.protagonists.all()) for a in rows}
    faces = avatar_faces({p.pk for found in people.values() for p in found[:CHIP_PEOPLE]})
    for anecdote in rows:
        found = people[anecdote.pk]
        for person in found[:CHIP_PEOPLE]:
            person.avatar_id = faces.get(person.pk)
        anecdote.chip_people = found[:CHIP_PEOPLE]
        anecdote.more_people = max(0, len(found) - CHIP_PEOPLE)


def anecdote_list(request):
    """Galería → Anécdotas (docs/spec/anecdote-videos.md, 5): the videos, the ones in
    preparation (author and administrators) and «Nueva anécdota»."""
    user = request.user
    game = anecdotes.game_enabled()
    chosen = request.GET.get("filter", "")
    chosen = chosen if chosen in _filters() else ""
    person = None if game else _chosen_person(user, request.GET.get("person"))
    revealed = anecdotes.revealed_ids(user) if game else set()
    rows = _video_rows(user, revealed, chosen, person).prefetch_related("protagonists")
    page = request.GET.get("page", "")
    page = int(page) if page.isdigit() and int(page) > 0 else 1
    start = (page - 1) * VIDEO_PAGE
    videos = list(rows[start : start + VIDEO_PAGE + 1])
    more = len(videos) > VIDEO_PAGE
    videos = videos[:VIDEO_PAGE]
    _mood_lines(videos, user)
    for anecdote in videos:
        anecdote.is_new = game and anecdote.pk not in revealed
        anecdote.headline = anecdote_title.headline(anecdote)
    if not game:
        _card_people(videos)
    more_query = {"filter": chosen} if chosen else {}
    if person is not None:
        more_query["person"] = person.pk
    context = {
        "videos": videos,
        "next_page": page + 1 if more else None,
        "chosen": chosen,
        "chosen_person": person,
        "more_query": more_query,
        "anecdote_game": game,
    }
    if page > 1:
        return render(request, "catalog/anecdotes/_video_cards.html", context)
    preparing = _preparing(user)
    return render(
        request,
        "catalog/anecdotes/list.html",
        context
        | {
            "preparing": preparing,
            "any_video": chosen != "" or person is not None or bool(videos),
            "people_json": presenters.people_json(user=user),
            # «Contar una anécdota de esta foto» opens the sheet with it.
            "autoopen": request.GET.get("new") == "1",
            "new_query": request.GET.urlencode(),
        },
    )


# ---------------------------------------------------------------------------
# Writing: form → preview → publish
# ---------------------------------------------------------------------------


def _form_context(request, values=None, anecdote=None, errors=None):
    values = values or {}
    protagonists = values.get("protagonists") or []
    era_year = values.get("era_year")
    told_by = values.get("told_by")
    return (
        {
            "anecdote": anecdote,
            "protagonists": protagonists,
            "text": values.get("text", ""),
            "era_year": era_year or "",
            "era_precision": values.get("era_precision") or "year",
            "told_by": told_by,
            "photo": values.get("photo"),
            "errors": errors or {},
            "text_min": anecdotes.TEXT_MIN,
            "text_max": anecdotes.TEXT_MAX,
            "next": _back(request, request.headers.get("HX-Current-URL")),
            "can_dictate": stt.available(),
            "dictate_max": stt.max_seconds(),
        }
        | _question_context(anecdote, values.get("question"))
        | _title_context(anecdote, values.get("title"))
        | _tell_context(request, values)
        | _mood_context(anecdote, values.get("mood"))
        | {
            "anecdote_game": anecdotes.game_enabled(),
            "from_narration": values.get("from_narration", False),
            "previous_text": values.get("previous_text", ""),
            "transcript_available": anecdote is not None
            and bool(anecdote.narration_transcript.strip()),
        }
    )


def _mood_context(anecdote, posted=None):
    """The «Tono» field (docs/spec/anecdote-videos.md, 3.5): the tones, the chosen one
    and, for an AI tone, which one it is now."""
    value = anecdote_mood.form_value(anecdote) if posted is None else posted
    now = ""
    if anecdote is not None and anecdote.mood_source != Anecdote.QuestionSource.AUTHOR:
        now = anecdote_mood.describe(anecdote)
    return {"mood_choices": anecdote_mood.moods(), "mood_value": value, "mood_now": now}


def _tell_context(request, values):
    """The narration of a new anecdote (docs/spec/anecdote-videos.md, 1.1): the upload
    carried between the steps, the preview and «Editar»."""
    minimum, maximum = narration.limits()
    upload = values.get("narration_upload")
    if upload is None and request.method == "POST":
        upload = narration.upload_for(request.user, request.POST.get("narration_upload"))
    from catalog.services.avatars import avatar_faces

    chosen = values.get("protagonists") or []
    faces = avatar_faces({p.pk for p in chosen})
    rows = [{"id": p.pk, "name": p.shown_name, "avatar": faces.get(p.pk)} for p in chosen]
    return {
        "tell_people": {"protagonists": rows},
        "narration_upload": upload,
        "narration_min": minimum,
        "narration_max": maximum,
        "user_person": getattr(request.user, "person", None),
    }


def _form_template(anecdote):
    """New anecdotes are told in three steps; editing keeps the single form."""
    if anecdote is not None:
        return "catalog/anecdotes/_form.html"
    return "catalog/anecdotes/_tell.html"


def _question_context(anecdote, posted=None, poll=0):
    """The game question block (docs/spec/anecdote-voice-and-question.md): its state, the
    question and whether to keep refreshing it while the AI is proposing it."""
    state = anecdote_question.view_state(anecdote)
    question = anecdote.question if anecdote is not None else ""
    return {
        "question_state": state,
        "question": question,
        "question_value": question if posted is None else posted,
        "question_max": anecdote_question.QUESTION_MAX,
        "question_engine": anecdote_question.engine_available(),
        "question_poll": poll + 1
        if anecdote is not None and state == "pending" and poll < anecdote_question.POLL_TIMES
        else 0,
        "question_left": max(
            0, anecdote_question.DAILY_MAX - anecdote_question.attempts_today(anecdote)
        )
        if anecdote is not None
        else 0,
    }


def _title_context(anecdote, posted=None):
    """The title block (story mode): the AI's or the author's title, the beginning of the
    text while there is none, and the field to change it."""
    state = anecdote_title.view_state(anecdote)
    title = anecdote.title if anecdote is not None and state == "ready" else ""
    return {
        "title_state": state,
        "title": title,
        "title_value": title if posted is None else posted,
        "title_fallback": anecdote_title.fallback(anecdote.text) if anecdote is not None else "",
        "title_max": anecdote_title.TITLE_MAX,
    }


def _shown_title(anecdote):
    """The title the form showed (to know whether it was changed)."""
    if anecdote is None:
        return ""
    return anecdote_title.view_state(anecdote) == "ready" and anecdote.title or ""


def anecdote_form(request):
    """The sheet's form: new (with a person or a photo already chosen) or editing."""
    values = {}
    anecdote = None
    if request.GET.get("pk", "").isdigit():
        anecdote = get_object_or_404(Anecdote, pk=request.GET["pk"])
        if not anecdotes.can_change(request.user, anecdote):
            return HttpResponse(status=403)
        values = {
            "protagonists": list(anecdote.protagonists.all()),
            "text": anecdote.text,
            "era_year": anecdote.era_year,
            "era_precision": anecdote.era_precision,
            "told_by": anecdote.told_by,
            "photo": anecdote.photo,
        }
        if request.GET.get("from_narration") and anecdote.narration_transcript.strip():
            values["text"] = narration.transcript_as_text(anecdote)
            values["previous_text"] = anecdote.text
            values["from_narration"] = True
    else:
        ids = request.GET.getlist("person")
        photo_id = request.GET.get("photo", "")
        if photo_id.isdigit():
            from catalog.models import Photo

            photo = Photo.objects.visible().filter(pk=photo_id).first()
            if photo is not None:
                values["photo"] = photo
                ids += [p.pk for p in stories.default_persons(photo, request.user)]
        values["protagonists"] = anecdotes._persons(ids)
    context = _form_context(request, values, anecdote)
    context["focus_title"] = request.GET.get("focus") == "title"
    return render(request, _form_template(anecdote), context)


def _posted(request):
    teller = request.POST.get("teller", "me")
    return {
        "protagonist_ids": request.POST.getlist("persons"),
        "text": request.POST.get("text", ""),
        "era_year": request.POST.get("era_year", "").strip() or None,
        "era_precision": request.POST.get("era_precision", ""),
        "told_by_id": request.POST.get("told_by_id") if teller == "person" else None,
        "photo_id": request.POST.get("photo", "") or None,
    }


def _posted_question(request):
    """The question field, if the form had it (None if not; always None in story mode)."""
    if not anecdotes.game_enabled():
        return None
    return request.POST.get("question") if "question" in request.POST else None


def _posted_title(request):
    """The title field (story mode), if the form had it (None if not)."""
    if anecdotes.game_enabled():
        return None
    return request.POST.get("title") if "title" in request.POST else None


@require_POST
def anecdote_save(request):
    """Checks the form and shows the preview; with «confirm», publishes (or saves)."""
    anecdote = None
    if request.POST.get("pk", "").isdigit():
        anecdote = get_object_or_404(Anecdote, pk=request.POST["pk"])
        if not anecdotes.can_change(request.user, anecdote):
            return HttpResponse(status=403)
    posted = _posted(request)
    question = _posted_question(request)
    title = _posted_title(request)
    mood = request.POST.get("mood") if "mood" in request.POST else None
    from_narration = anecdote is not None and request.POST.get("from_narration") == "1"
    teller_missing = request.POST.get("teller") == "person" and not posted["told_by_id"]
    upload = None
    if anecdote is None:
        upload = narration.upload_for(request.user, request.POST.get("narration_upload"))
    try:
        values = anecdotes.clean(**posted)
        if teller_missing:
            raise ValidationError({"told_by": _("Elige quién la cuenta.")})
        if anecdote is None and upload is None:
            raise ValidationError({"narration": _("Cuéntala en voz alta antes de publicarla.")})
        current = anecdote.question if anecdote is not None else ""
        if question is not None and question.strip() and question.strip() != current:
            anecdote_question.clean_author_question(question, values["protagonists"])
        wanted = anecdote_title.tidy(title) if title is not None else ""
        if wanted and wanted != _shown_title(anecdote):
            anecdote_title.clean_author_title(wanted)
    except ValidationError as exc:
        partial = {
            "protagonists": anecdotes._persons(posted["protagonist_ids"]),
            "text": posted["text"],
            "era_year": posted["era_year"],
            "era_precision": posted["era_precision"],
            "question": question,
            "title": title,
            "mood": mood,
            "narration_upload": upload,
            "from_narration": from_narration,
            "previous_text": anecdote.text if from_narration else "",
        }
        errors = {field: messages_[0] for field, messages_ in exc.message_dict.items()}
        context = _form_context(request, partial, anecdote, errors)
        # 200: HTMX only swaps successful responses; the form comes back with its errors.
        return render(request, _form_template(anecdote), context)
    values_with_question = values | {
        "question": question,
        "title": title,
        "mood": mood,
        "narration_upload": upload,
        "from_narration": from_narration,
        "previous_text": anecdote.text if from_narration else "",
    }
    if request.POST.get("action") == "edit":
        return render(
            request,
            _form_template(anecdote),
            _form_context(request, values_with_question, anecdote),
        )
    if not request.POST.get("confirm"):
        game = anecdotes.game_enabled()
        preview = anecdotes.mask(values["text"], values["protagonists"]) if game else values["text"]
        era = Anecdote(era_year=values["era_year"], era_precision=values["era_precision"])
        context = _form_context(request, values_with_question, anecdote) | {
            "preview": preview,
            "era_label": era.era_label,
            "preview_fallback": anecdote_title.fallback(values["text"]),
        }
        if not game:
            from catalog.services.avatars import avatar_faces

            faces = avatar_faces({p.pk for p in values["protagonists"]})
            for person in values["protagonists"]:
                person.avatar_id = faces.get(person.pk)
        return render(request, "catalog/anecdotes/_preview.html", context)
    protagonists = values["protagonists"]
    before = anecdote.question if anecdote is not None else ""
    before_title = _shown_title(anecdote)
    if anecdote is None:
        anecdote = anecdotes.create(request.user, **values)
        narration.attach(anecdote, upload)
        messages.success(request, _("Anécdota publicada."))
    else:
        old_text = anecdote.text
        anecdotes.edit(request.user, anecdote, **values)
        if from_narration and anecdote.text != old_text:
            audit.log(request.user, "anecdote.text_from_narration", anecdote)
        if anecdotes.open_reports(anecdote).exists():
            anecdotes.correct(request.user, anecdote, [p.pk for p in protagonists])
        messages.success(request, _("Anécdota guardada."))
    anecdote_question.apply_posted(request.user, anecdote, question, protagonists, before)
    anecdote_title.apply_posted(request.user, anecdote, title, before_title)
    anecdote_mood.apply_posted(request.user, anecdote, mood)
    response = HttpResponse(status=204)
    response["HX-Redirect"] = reverse("anecdote_detail", args=[anecdote.pk])
    return response


def anecdote_question_block(request, pk):
    """The question block, refreshed every few seconds while the AI proposes it (HTMX)."""
    anecdote = get_object_or_404(Anecdote, pk=pk)
    if not anecdotes.can_change(request.user, anecdote):
        return HttpResponse(status=403)
    poll = request.GET.get("poll", "")
    context = _question_context(anecdote, poll=int(poll) if poll.isdigit() else 0)
    return render(request, "catalog/anecdotes/_question.html", context | {"anecdote": anecdote})


@require_POST
def anecdote_question_again(request, pk):
    """«Proponer otra»: the AI proposes a new one (it counts for the daily maximum)."""
    anecdote = get_object_or_404(Anecdote, pk=pk)
    error = ""
    try:
        anecdote_question.propose_again(request.user, anecdote)  # PermissionDenied → 403
    except ValidationError as exc:
        error = exc.messages[0]
    context = _question_context(anecdote) | {"anecdote": anecdote, "question_error": error}
    return render(request, "catalog/anecdotes/_question.html", context)


@require_POST
def anecdote_dictate(request):
    """«Dictar»: the recording to text with the local model; the audio is never kept."""
    from django.http import JsonResponse

    upload = request.FILES.get("audio")
    try:
        text = stt.transcribe_upload(upload)
    except stt.Busy:
        return JsonResponse(
            {"error": _("El dictado está ocupado, prueba en unos segundos.")}, status=429
        )
    except stt.BadAudio as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    except stt.Unavailable:
        return JsonResponse(
            {"error": _("No se ha podido pasar a texto. Vuelve a intentarlo o escríbela.")},
            status=503,
        )
    return JsonResponse({"text": text})


def anecdote_photos(request):
    """Photos of the chosen protagonists to pick the related one from (HTMX)."""
    ids = request.GET.getlist("persons")
    event_type = request.GET.get("event_type", "")
    photos = anecdotes.photos_of(ids, request.user, event_type)
    event_types = EventType.objects.filter(
        pk__in=PhotoEvent.objects.filter(photo__in=anecdotes.photos_of(ids, request.user)).values(
            "event_type_id"
        )
    ).order_by("name")
    chosen = request.GET.get("photo", "")
    return render(
        request,
        "catalog/anecdotes/_photos.html",
        {
            "photos": photos[: anecdotes.PHOTO_CHOICES],
            "event_types": event_types,
            "event_type": event_type,
            "chosen": int(chosen) if chosen.isdigit() else None,
            "has_persons": bool(ids),
        },
    )


# ---------------------------------------------------------------------------
# Reading, guessing, reports, privacy
# ---------------------------------------------------------------------------


def _visible_or_404(user, pk):
    return get_object_or_404(anecdotes.visible_for(user), pk=pk)


@require_POST
def anecdote_reveal(request, pk):
    """«Ver sin jugar»: complete from now on (it counts as seen)."""
    _game_only()
    anecdote = _visible_or_404(request.user, pk)
    anecdotes.mark_seen(request.user, [anecdote], AnecdoteSeen.Source.PAGE)
    return redirect(_back(request) + f"#anecdote-{anecdote.pk}")


@require_POST
def anecdote_guess(request, pk):
    """«Adivinar»: a quiz of this one question, without points."""
    _game_only()
    from gamification.services import quiz

    anecdote = _visible_or_404(request.user, pk)
    try:
        attempt = quiz.start_single(request.user, anecdote)
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
        return redirect(_back(request))
    return redirect("quiz_play", pk=attempt.pk)


@require_POST
def anecdote_delete(request, pk):
    anecdote = _visible_or_404(request.user, pk)
    anecdotes.delete(request.user, anecdote)  # PermissionDenied → 403
    messages.success(request, _("Anécdota borrada."))
    return redirect(_back(request))


@require_POST
def anecdote_report(request, pk):
    anecdote = _visible_or_404(request.user, pk)
    try:
        anecdotes.report(request.user, anecdote, request.POST.get("reason", ""))
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
    else:
        messages.success(
            request, _("Gracias: avisaremos a quien la escribió y mientras no saldrá en el juego.")
        )
    return redirect(_back(request) + f"#anecdote-{anecdote.pk}")


@require_POST
def anecdote_keep(request, pk):
    """The author (or an administrator) keeps the protagonists: reports dismissed."""
    anecdote = _visible_or_404(request.user, pk)
    anecdotes.keep(request.user, anecdote)  # PermissionDenied → 403
    messages.success(request, _("Protagonistas mantenidos: vuelve al juego."))
    return redirect(_back(request) + f"#anecdote-{anecdote.pk}")


@require_POST
def anecdote_hide(request, pk):
    _game_only()
    anecdote = _visible_or_404(request.user, pk)
    hidden = request.POST.get("hidden", "1") == "1"
    anecdotes.hide_from_quiz(request.user, anecdote, hidden)  # PermissionDenied → 403
    messages.success(
        request,
        _("Esta anécdota ya no saldrá en el juego.")
        if hidden
        else _("Esta anécdota vuelve al juego."),
    )
    return redirect(_back(request) + f"#anecdote-{anecdote.pk}")


@admin_required
def admin_anecdotes(request):
    """Anecdotes with reports the author has not answered in 14 days (or no author); with
    «Sin narrar», the ones written before narrating (docs/spec/anecdote-videos.md, 1.4)."""
    unnarrated = request.GET.get("filter") == "unnarrated"
    if unnarrated:
        rows = (
            Anecdote.objects.filter(narration_status=Anecdote.NarrationStatus.NONE)
            .select_related("author", "told_by", "photo")
            .prefetch_related("protagonists")
            .order_by("-created_at", "-pk")[:PAGE_SIZE]
        )
    else:
        rows = anecdotes.for_administrators()
    rows = decorate(request.user, rows, revealed=None)
    for anecdote in rows:
        anecdote.complete = True
        anecdote.shown_text = anecdote.text
        anecdote.open_reports = list(anecdotes.open_reports(anecdote))
    return render(
        request,
        "catalog/admin/anecdotes.html",
        {
            "anecdotes": rows,
            "unnarrated": unnarrated,
            "unnarrated_count": Anecdote.objects.filter(
                narration_status=Anecdote.NarrationStatus.NONE
            ).count(),
            "people_json": presenters.people_json(user=request.user),
        },
    )
