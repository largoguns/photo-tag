"""Family anecdotes (docs/spec/anecdotes.md): the page, the writing sheet with its preview,
the photo picker, revealing and guessing, reports and taking one out of the quiz."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from accounts.permissions import admin_required
from catalog import presenters
from catalog.models import Anecdote, AnecdoteSeen, EventType, Person, PhotoEvent
from catalog.services import anecdotes, stories

PAGE_SIZE = 200


def _back(request, default=None):
    url = request.POST.get("next") or request.GET.get("next") or ""
    if url and url_has_allowed_host_and_scheme(
        url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return url
    return default or reverse("anecdote_list")


def decorate(user, rows, revealed=None, playable=None):
    """Each anecdote with what the user may see of it: complete (their own, seen or out of
    the quiz) or with the names hidden, and the actions they have."""
    rows = list(rows)
    ids = [a.pk for a in rows]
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
        anecdote.complete = anecdote.pk in revealed or anecdote.hidden_from_quiz
        anecdote.shown_text = anecdote.text if anecdote.complete else anecdotes.masked(anecdote)
        anecdote.can_play = anecdote.pk in playable and not anecdote.complete
        anecdote.editable = anecdotes.can_change(user, anecdote)
        anecdote.can_hide = anecdote.complete and anecdotes.can_hide(user, anecdote)
        anecdote.has_report = anecdote.pk in reported
        anecdote.open_reports = (
            list(anecdotes.open_reports(anecdote))
            if anecdote.has_report and anecdotes.can_decide(user, anecdote)
            else []
        )
        anecdote.can_report = anecdote.complete and anecdote.author_id != user.pk
    return rows


def anecdote_list(request):
    """All anecdotes, newest first; the ones the user has not seen keep the names hidden
    so the page never spoils the game."""
    user = request.user
    rows = anecdotes.visible_for(user)
    person = None
    if request.GET.get("person", "").isdigit():
        person = Person.objects.filter(pk=request.GET["person"]).first()
    revealed = anecdotes.revealed_ids(user)
    if person is not None:
        rows = rows.filter(protagonists=person)
    rows = decorate(user, rows[:PAGE_SIZE], revealed=revealed)
    if person is not None:
        rows = [a for a in rows if a.complete]  # filtering by person must not give it away
    filter_persons = (
        Person.objects.filter(anecdotes__in=[a for a in revealed])
        .distinct()
        .order_by("display_name")
    )
    return render(
        request,
        "catalog/anecdotes/list.html",
        {
            "anecdotes": rows,
            "person": person,
            "filter_persons": filter_persons,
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
    return {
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
        "max_protagonists": anecdotes.MAX_PROTAGONISTS,
        "next": _back(request, request.headers.get("HX-Current-URL")),
    }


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
    else:
        ids = request.GET.getlist("person")
        photo_id = request.GET.get("photo", "")
        if photo_id.isdigit():
            from catalog.models import Photo

            photo = Photo.objects.visible().filter(pk=photo_id).first()
            if photo is not None:
                values["photo"] = photo
                ids += [p.pk for p in stories.default_persons(photo, request.user)]
        values["protagonists"] = anecdotes._persons(ids)[: anecdotes.MAX_PROTAGONISTS]
    return render(request, "catalog/anecdotes/_form.html", _form_context(request, values, anecdote))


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


@require_POST
def anecdote_save(request):
    """Checks the form and shows the preview; with «confirm», publishes (or saves)."""
    anecdote = None
    if request.POST.get("pk", "").isdigit():
        anecdote = get_object_or_404(Anecdote, pk=request.POST["pk"])
        if not anecdotes.can_change(request.user, anecdote):
            return HttpResponse(status=403)
    posted = _posted(request)
    teller_missing = request.POST.get("teller") == "person" and not posted["told_by_id"]
    try:
        values = anecdotes.clean(**posted)
        if teller_missing:
            raise ValidationError({"told_by": _("Elige quién la cuenta.")})
    except ValidationError as exc:
        partial = {
            "protagonists": anecdotes._persons(posted["protagonist_ids"]),
            "text": posted["text"],
            "era_year": posted["era_year"],
            "era_precision": posted["era_precision"],
        }
        errors = {field: messages_[0] for field, messages_ in exc.message_dict.items()}
        context = _form_context(request, partial, anecdote, errors)
        # 200: HTMX only swaps successful responses; the form comes back with its errors.
        return render(request, "catalog/anecdotes/_form.html", context)
    if request.POST.get("action") == "edit":
        return render(
            request, "catalog/anecdotes/_form.html", _form_context(request, values, anecdote)
        )
    if not request.POST.get("confirm"):
        preview = anecdotes.mask(values["text"], values["protagonists"])
        era = Anecdote(era_year=values["era_year"], era_precision=values["era_precision"])
        context = _form_context(request, values, anecdote) | {
            "preview": preview,
            "era_label": era.era_label,
        }
        return render(request, "catalog/anecdotes/_preview.html", context)
    if anecdote is None:
        anecdote = anecdotes.create(request.user, **values)
        messages.success(request, _("Anécdota publicada."))
    else:
        anecdotes.edit(request.user, anecdote, **values)
        if anecdotes.open_reports(anecdote).exists():
            anecdotes.correct(request.user, anecdote, [p.pk for p in values["protagonists"]])
        messages.success(request, _("Anécdota guardada."))
    response = HttpResponse(status=204)
    response["HX-Redirect"] = _back(request) + f"#anecdote-{anecdote.pk}"
    return response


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
    anecdote = _visible_or_404(request.user, pk)
    anecdotes.mark_seen(request.user, [anecdote], AnecdoteSeen.Source.PAGE)
    return redirect(_back(request) + f"#anecdote-{anecdote.pk}")


@require_POST
def anecdote_guess(request, pk):
    """«Adivinar»: a quiz of this one question, without points."""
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
    """Anecdotes with reports the author has not answered in 14 days (or no author)."""
    rows = decorate(request.user, anecdotes.for_administrators(), revealed=None)
    for anecdote in rows:
        anecdote.complete = True
        anecdote.shown_text = anecdote.text
        anecdote.open_reports = list(anecdotes.open_reports(anecdote))
    return render(
        request,
        "catalog/admin/anecdotes.html",
        {"anecdotes": rows, "people_json": presenters.people_json(user=request.user)},
    )
