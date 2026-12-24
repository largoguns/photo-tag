import datetime
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, F, Max, Min, Q
from django.http import (
    FileResponse,
    Http404,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponsePermanentRedirect,
    JsonResponse,
    StreamingHttpResponse,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import formats, timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.text import get_text_list
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.decorators.http import require_POST

from accounts.models import User
from accounts.permissions import admin_required
from accounts.services import audit
from catalog import busy, presenters
from catalog.http import image_response, photo_image_response
from catalog.models import (
    EventType,
    Face,
    FaceCandidateSkip,
    LifePrecision,
    Location,
    Person,
    Photo,
    PhotoEvent,
    Proposal,
    Question,
    Scan,
    Vote,
)
from catalog.person_views import data_sheet_url
from catalog.services import (
    anecdotes,
    archive,
    avatars,
    batch_tagging,
    compare,
    date_estimate,
    display,
    event_people,
    focal,
    image_cache,
    life_dates,
    moments,
    person_details,
    photo_events,
    photo_suggestions,
    photo_work,
    questions,
    selection_events,
    sharing,
    similarity,
    stories,
    then_now,
    vetoes,
    voting,
)
from catalog.services import home as home_service

QUESTIONS_STATUS = "questions"  # gallery «Estado»: photos with open questions (5.17)
PERSON_PREVIEW_PHOTOS = 10  # person page; «Ver todas las fotos» opens the gallery
IMAGE_CACHE = "private, max-age=86400"  # images without a version (then and now)
IMAGE_SIZES = ("400", "800", "1600", "full")


# ---------------------------------------------------------------------------
# Home, gallery, persons, activity
# ---------------------------------------------------------------------------


def home(request):
    """Inicio (docs/spec/home.md): first a memory; then, what can I do today."""
    from videos.services import listing

    user = request.user
    shared = home_service.together()
    birthdays = presenters.birthdays(user, upcoming=False)["today"]
    return render(
        request,
        "catalog/home.html",
        {
            "memory": home_service.memory_for(user),
            "birthdays": birthdays,
            "step": home_service.next_step(user, home_service.skipped(request.session)),
            "votes_waiting": home_service.votes_waiting(user),
            "usage": _usage_question(user),
            "together": shared,
            "milestone": presenters.family_milestone(shared["percent"]),
            "progress": home_service.progress(user),
            "games": home_service.games(user),
            "new_videos": listing.new_videos(user),
            "recent_stories": stories.recent(user),
            "decades": home_service.decade_cards(user),
            "greeting": _greeting(),
        },
    )


def _usage_question(user):
    """«¿Has probado …?» below «Tu siguiente paso» (docs/spec/feature-usage.md)."""
    from catalog.services import feature_usage

    question = feature_usage.question_for(user)
    return feature_usage.card(question) if question else None


def _greeting():
    hour = timezone.localtime().hour
    if 6 <= hour < 13:
        return _("Buenos días")
    if 13 <= hour < 21:
        return _("Buenas tardes")
    return _("Buenas noches")


@require_POST
def home_next_step(request):
    """«Otra foto» / «Otra»: the next candidate of «Tu siguiente paso» (HTMX)."""
    item = request.POST.get("skip", "")
    if item:
        home_service.skip(request.session, item)
    step = home_service.next_step(request.user, home_service.skipped(request.session))
    return render(
        request,
        "catalog/home/_next_step.html",
        {"step": step, "votes_waiting": home_service.votes_waiting(request.user)},
    )


def gallery(request):
    """Skeleton of every block; the browser loads each block near the screen (?block=i)."""
    from catalog.services import gallery as gallery_service

    # Old links and the phone's sheets (status=, color=, mine=1…) in the current form.
    params = gallery_service.normalize(request.GET, request.user)
    photos = gallery_service.gallery_queryset(params, request.user)
    all_blocks = gallery_service.blocks(photos)
    if request.htmx_partial and "block" in params:
        index = params.get("block", "")
        if not index.isdigit() or int(index) >= len(all_blocks):
            raise Http404
        block = all_blocks[int(index)]
        block.photos = gallery_service.block_photos(
            block, request.user, show_origin=gallery_service.show_origin(params)
        )
        return render(
            request,
            "catalog/_gallery_block.html",
            {"block": block, "query": gallery_service.filters_query(params)},
        )

    # Sent filled with the page: the first blocks, or those around where the user was
    # (?anchor=<block>), or around a photo (?focus=<photo>, «← Galería» from a photo).
    anchor = params.get("anchor", "")
    anchor = min(int(anchor), len(all_blocks) - 1) if anchor.isdigit() and all_blocks else 0
    focus = params.get("focus", "")
    focus = int(focus) if focus.isdigit() else None
    if focus is not None:
        index = gallery_service.focus_block(all_blocks, focus)
        anchor = anchor if index is None else index
        focus = None if index is None else focus
    show_origin = gallery_service.show_origin(params)
    for block in all_blocks[max(0, anchor - 1) : anchor + 2]:
        block.photos = gallery_service.block_photos(block, request.user, show_origin=show_origin)

    people = list(vetoes.hide(Person.objects.active(), request.user).filter(is_provisional=False))
    avatars = presenters.person_avatars([p.pk for p in people])
    nicknames = presenters.person_nicknames([p.pk for p in people])
    for person in people:
        person.avatar_id = avatars.get(person.pk)
        # The sheet's search also finds people by honorific and nicknames.
        person.search_text = " ".join([person.shown_name, *nicknames.get(person.pk, [])])
    chosen = gallery_service.selected_people(params, request.user)
    for person in chosen:
        person.avatar_id = avatars.get(person.pk)
    event_types = list(EventType.objects.filter(is_provisional=False))
    chosen_events = gallery_service.selected_event_types(params)
    places = gallery_service.selected_locations(params)
    decades = sorted(
        {d.year // 10 * 10 for d in Photo.objects.visible().dates("date_value", "year")},
        reverse=True,
    )
    statuses = [*Photo.Status.choices, (QUESTIONS_STATUS, _("Con preguntas abiertas"))]
    color_modes = gallery_service.color_options(request.user)

    def label(options, value):
        if value == gallery_service.MANY:
            return _("Varios")
        return next((text for option, text in options if str(option) == value), None)

    # Desktop filter panel (gallery-filters-desktop-redesign.md): what each option would
    # give, and the summary line («238 fotos · Yolanda y Mamá · 1980»).
    facets = gallery_service.facet_counts(params, request.user)
    panel = gallery_service.filter_panel(params, request.user, facets, event_types)
    origin = gallery_service.origin_filter(params, request.user, facets)
    from django.utils.text import get_text_list

    photo_count = sum(block.count for block in all_blocks)
    summary = [ngettext("%(count)s foto", "%(count)s fotos", photo_count) % {"count": photo_count}]
    if chosen:
        summary.append(get_text_list([person.shown_name for person in chosen], _("y")))
    if chosen_events:
        summary.append(get_text_list([str(event_type) for event_type in chosen_events], _("y")))
    if params.get("decade"):
        summary.append(params["decade"])
    summary.extend(place.name for place in places)
    summary.extend(str(chip["label"]) for chip in origin["origin_chips"])
    for block in ("statuses", "missing", "has", "engines", "tones", "work"):
        summary.extend(str(option["label"]) for option in panel[block] if option["chosen"])

    statuses_on = params.getlist(gallery_service.STATUS)
    has_on = params.getlist(gallery_service.HAS)
    single_status = gallery_service.single_status(params)
    single_missing = gallery_service.single_missing(params)
    missing_options = list(gallery_service.missing_labels().items())
    single_color = gallery_service.legacy_color(params)
    return render(
        request,
        "catalog/gallery.html",
        {
            "params": params,
            "blocks": all_blocks,
            "sections": gallery_service.sections(all_blocks),
            "photo_count": photo_count,
            "gallery_summary": " · ".join(summary),
            "panel": panel,
            "filter_events": panel["events"],
            "anchor": anchor,
            "focus": focus,
            # Also what its photos carry (?g=…) to move in its order (screens.md).
            "query": gallery_service.filters_query(params),
            # Plus the photos with open questions (spec 5.17), as one more state.
            "statuses": statuses,
            "persons": people,
            "chosen_people": chosen,
            "chosen_ids": [person.pk for person in chosen],
            "event_types": event_types,
            "locations": gallery_service.location_options(),
            "decades": decades,
            # The phone's filter bar and sheets, single-choice as before (spec 4).
            "selected_status": label(statuses, single_status),
            "status_current": single_status,  # MANY: no option ticked, «Todos» neither
            "status_params": gallery_service.status_sheet_params(params),
            # «Le falta» (what is left to catalogue), one option on the phone.
            "missing_options": missing_options,
            "selected_missing": label(missing_options, single_missing),
            "missing_current": single_missing,
            "mine_on": gallery_service.MINE in statuses_on,
            "stories_on": gallery_service.STORIES in has_on,
            "then_now_on": gallery_service.THEN_NOW in has_on,
            "chosen_events": chosen_events,
            "chosen_event_ids": [event_type.pk for event_type in chosen_events],
            "selected_location": (
                f"{places[0].name} +{len(places) - 1}" if len(places) > 1 else places[0].name
            )
            if places
            else None,
            "location_param": (str(places[0].pk) if len(places) == 1 else gallery_service.MANY)
            if places
            else "",
            "selected_decade": params.get("decade"),
            "color_modes": color_modes,
            "selected_color": label(color_modes, single_color)
            or (_("Varios") if single_color else None),
            "color_current": single_color,
            "color_params": gallery_service.color_sheet_params(params),
            "share_max": settings.SHARE_MAX_PHOTOS,
            "batch_max": settings.BATCH_MAX_PHOTOS,
            "has_filters": bool(chosen)
            or any(params.get(k) for k in gallery_service.FILTER_PARAMS),
            **origin,
            # Undated photos that fit the chosen decade by who is in them (life-dates.md).
            "maybe_in_decade": (
                len(life_dates.possible_in_decade(int(params["decade"])))
                if params.get("decade", "").isdigit()
                else 0
            ),
        },
    )


UPCOMING_BIRTHDAY_DAYS = 30  # «Próximos cumpleaños» in Personas (docs/spec/home.md)


def _upcoming_birthdays(user):
    """The next birthdays (30 days), with the user's preferences and vetoes, as in the
    birthday notification (docs/spec/life-dates.md)."""
    from notifications.models import NotificationSettings

    today = timezone.localdate()
    prefs = NotificationSettings.for_user(user)
    rows = life_dates.upcoming_birthdays(
        today,
        UPCOMING_BIRTHDAY_DAYS,
        deceased=prefs.birthdays_deceased,
        pets=prefs.birthdays_pets,
        exclude=set(vetoes.vetoed_ids(user)),
    )
    avatars = presenters.person_avatars([person.pk for _day, person, _age in rows])
    return [
        {
            "day": day,
            "in_days": (day - today).days,
            "person": person,
            "age": age,
            "avatar_id": avatars.get(person.pk),
        }
        for day, person, age in rows
    ]


def persons(request):
    query = request.GET.get("q", "").strip()
    if request.GET.get("filter") == "birthdays":
        return render(
            request,
            "catalog/persons_birthdays.html",
            {
                "rows": _upcoming_birthdays(request.user),
                "days": UPCOMING_BIRTHDAY_DAYS,
                "has_pets": Person.objects.active().filter(is_pet=True).exists(),
            },
        )
    # Pets have their own tab (spec 5.16), shown once there is any.
    accepted = vetoes.hide(Person.objects.active(), request.user).filter(is_provisional=False)
    has_pets = accepted.filter(is_pet=True).exists()
    show_pets = has_pets and request.GET.get("type") == "pets"
    people = (
        accepted.filter(is_pet=show_pets)
        .annotate(
            photo_count=Count(
                "faces__photo",
                filter=Q(
                    faces__status=Face.Status.ACTIVE,
                    faces__photo__discarded=False,
                    faces__photo__scan__reviewed=True,
                ),
                distinct=True,
            )
        )
        .order_by("display_name", "id")
    )
    if query:
        # By name, honorific or nickname; a match by nickname is shown ("Tito Paco · Pico").
        found = []
        for person, nickname in person_details.search_persons(people, query):
            person.nickname_hint = nickname
            found.append(person)
        people = found
    # A–Z or «Por familia» (persons-by-kinship.md): the user's choice, remembered.
    view, viewer_person, family_unavailable = _persons_view(request)
    groups, total = [], 0
    family = view == request.user.PersonsView.FAMILY and not show_pets
    if family:
        from catalog.services import kin_groups

        groups = kin_groups.groups_for(
            viewer_person, list(people), hidden=vetoes.vetoed_ids(request.user)
        )
        rest = next((group for group in groups if group.key == "none"), None)
        if rest is not None:  # only the people out of the tree are paginated
            total = rest.count
            page = Paginator(rest.rows, PERSONS_PAGE_SIZE).get_page(request.GET.get("page"))
            rest.rows = list(page)
        else:
            page = Paginator([], PERSONS_PAGE_SIZE).get_page(1)
        shown = [person for group in groups for person, _label in group.rows]
    else:
        page = Paginator(people, PERSONS_PAGE_SIZE).get_page(request.GET.get("page"))
        shown = list(page)
    page_ids = [person.pk for person in shown]
    avatars = presenters.person_avatars(page_ids)
    candidates = similarity.candidate_counts(page_ids)
    for person in shown:
        person.avatar_id = avatars.get(person.pk)
        person.candidate_count = candidates.get(person.pk, 0)
    return render(
        request,
        "catalog/persons.html",
        {
            "page": page,
            "query": query,
            "has_pets": has_pets,
            "show_pets": show_pets,
            "params": request.GET,  # pagination keeps the search and the tab
            "persons_view": "family" if family else "alpha",
            "viewer_person": viewer_person,
            "family_unavailable": family_unavailable,
            "kin_groups": groups,
            "none_total": total,
            # How many people the view lists (all pages; in groups, the whole «none» too).
            "people_total": (
                sum(group.count for group in groups if group.key != "none") + total
                if family
                else page.paginator.count
            ),
        },
    )


PERSONS_PAGE_SIZE = 60


def _persons_view(request):
    """(view, the user's own person, whether «Por familia» is unavailable): `?view=` is
    saved as the user's choice; without it, the saved one. «Por familia» needs the user's
    own person: without it the list is A–Z."""
    user = request.user
    wanted = request.GET.get("view", "")
    if wanted in user.PersonsView.values and wanted != user.persons_view:
        user.persons_view = wanted
        user.save(update_fields=["persons_view"])
    view = user.persons_view
    person = Person.objects.filter(user=user).first()
    if person is None:
        return user.PersonsView.ALPHA, None, True
    return view, person, False


def _person_anecdotes(user, person):
    """Anecdotes about `person`, complete: being on their page already says who one of
    the protagonists is, so they count as seen (out of the quiz for a while)."""
    from catalog.anecdote_views import decorate
    from catalog.models import AnecdoteSeen

    rows = list(anecdotes.visible_for(user).filter(protagonists=person))
    anecdotes.mark_seen(user, rows, AnecdoteSeen.Source.PERSON)
    return decorate(user, rows)


def person_detail(request, pk):
    from videos.services import listing

    person = get_object_or_404(Person, pk=pk)
    if vetoes.person_hidden(request.user, person):
        raise Http404  # vetoed by this user (docs/spec/vetoes.md)
    if person.merged_into_id:
        return redirect("person_detail", pk=person.resolved().pk)
    # A preview: the most recent photos; all of them are in the gallery filtered by person.
    photos = (
        Photo.objects.visible()
        .filter(faces__person=person, faces__status=Face.Status.ACTIVE)
        .distinct()
        .order_by(F("date_value").desc(nulls_last=True), "-pk")
    )
    sheet = presenters.person_sheet_context(person, request.user)
    years = photos.aggregate(first=Min("date_value"), last=Max("date_value"))
    return render(
        request,
        "catalog/person_detail.html",
        {
            "person": person,
            # Desktop only (docs/spec/desktop-layout.md, 3.2): header facts and side column.
            "kinship_label": presenters.kinship_to_viewer(sheet["family_relations"], request.user),
            # «Masculino», «Hembra»…: first on the header's data line (person-page-redesign.md).
            "sex_label": presenters.sex_label(person),
            "photo_years": [d.year for d in (years["first"], years["last"]) if d],
            "side_family": presenters.side_family(sheet["family_relations"]),
            "often_with": presenters.often_with(person, request.user),
            "photos": focal.annotate(
                photos.prefetch_related("events__event_type")[:PERSON_PREVIEW_PHOTOS], request.user
            ),
            "photo_count": photos.count(),
            "candidates": similarity.candidate_faces_for_person(person),
            # «Caras descartadas como …» with «Deshacer» (administrators).
            "dismissed_faces": (
                list(
                    FaceCandidateSkip.objects.filter(person=person)
                    .select_related("face")
                    .order_by("-created_at")
                )
                if request.user.is_catalog_admin
                else []
            ),
            "avatar_id": avatars.avatar_face_id(person),
            "avatar_choices": avatars.selectable_faces(person),
            "people_json": presenters.people_json(exclude=person.pk, user=request.user),
            "videos": listing.for_person(person),
            "can_veto": not (person.user_id and person.user_id == request.user.pk),
            # Birthdays, weddings… of this person (docs/spec/events.md).
            "person_events": event_people.events_of(person),
            # Birth and death dates (docs/spec/life-dates.md).
            "life_label": life_dates.life_label(person),
            "age_label": life_dates.current_age_label(person),
            "life_proposals": life_dates.open_proposals(person, request.user),
            "life_precisions": LifePrecision.choices,
            "months": [
                (number, formats.date_format(datetime.date(2000, number, 1), "F"))
                for number in range(1, 13)
            ],
            # Voice stories: «Voces», told by them (visits.md), and the ones that mention
            # them (voice-stories.md).
            **stories.for_person_page(person, request.user),
            "person_anecdotes": _person_anecdotes(request.user, person),
            **sheet,
            # Eye colour (docs/spec/eye-color.md, 2): administrators only.
            **(_eye_section(person) if request.user.is_catalog_admin else {}),
        },
    )


def _eye_section(person):
    from catalog.eye_views import person_section

    return person_section(person)


@require_POST
def person_claim(request, pk):
    """«Soy yo»: the signed-in user identifies as this person."""
    from accounts.services.users import claim_person

    person = get_object_or_404(Person, pk=pk, merged_into__isnull=True)
    try:
        claim_person(request.user, person)
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
    else:
        messages.success(
            request,
            _("Ahora eres %(name)s en el álbum. Elige tu foto de perfil en «Mi perfil».")
            % {"name": person.shown_name},
        )
    return redirect("person_detail", pk=person.pk)


@require_POST
def person_unclaim(request, pk):
    from accounts.services.users import unclaim_person

    person = get_object_or_404(Person, pk=pk)
    if person.user_id == request.user.pk:
        unclaim_person(request.user)
        messages.success(request, _("Ya no estás vinculado a %(name)s.") % {"name": person})
    return redirect("person_detail", pk=person.pk)


@admin_required
@require_POST
def person_rename(request, pk):
    from catalog.services.persons import rename_person

    person = get_object_or_404(Person, pk=pk, merged_into__isnull=True)
    try:
        rename_person(request.user, person, request.POST.get("display_name", ""))
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
    else:
        messages.success(request, _("Nombre actualizado."))
        if voting.people_named(person.display_name, exclude=person.pk):
            messages.warning(
                request,
                _(
                    "Ya hay otra persona llamada «%(name)s». "
                    "Si son la misma, usa «Fusionar personas»."
                )
                % {"name": person.display_name},
            )
    return redirect(data_sheet_url(person.pk, "person-data-name"))


@require_POST
def person_avatar(request, pk):
    person = get_object_or_404(Person, pk=pk, merged_into__isnull=True)
    try:
        avatars.set_avatar(request.user, person, request.POST.get("face"))
    except (ValueError, TypeError):
        messages.error(request, _("Esa cara no es de esta persona."))
    else:
        messages.success(request, _("Foto principal actualizada."))
    return redirect("person_detail", pk=person.pk)


# ---------------------------------------------------------------------------
# Photo screen
# ---------------------------------------------------------------------------


PHOTO_NAV_KEY = "photo_nav"


def _photo_nav(request):
    """The gallery filters a photo was opened with (?g=…, docs/spec/screens.md).

    Kept in the session for the actions (POST, HTMX) of that photo; a plain visit without
    it (from anywhere else) forgets them: the whole gallery's order.
    """
    if "g" in request.GET:
        request.session[PHOTO_NAV_KEY] = request.GET["g"]
        return request.GET["g"]
    if request.method == "POST" or request.htmx_partial:
        return request.session.get(PHOTO_NAV_KEY, "")
    request.session.pop(PHOTO_NAV_KEY, None)
    return ""


def _render_photo(request, photo, status=200):
    selected = request.GET.get("face") or request.POST.get("selected_face")
    # «Ver» is the default (photo-view-edit-redesign.md, 2): a photo opens just to look at
    # it, complete or not; editing is ?edit=1, and actions (POST / HTMX) always answer with
    # the editing view so the mode never changes in the middle of editing.
    view_mode = request.method == "GET" and not request.htmx_partial and not request.GET.get("edit")
    context = presenters.photo_context(
        photo,
        request.user,
        selected_face=selected,
        nav_query=_photo_nav(request),
        editing=not view_mode,
    )
    # Adding an event of a type without protagonists the photo has changes that event.
    context["event_types"] = list(voting.event_types())
    for event_type in context["event_types"]:
        event_type.replaces = context["event_replaces"].get(event_type.pk, "")
    # Panels start folded; the one just used stays open (its result or error shows).
    panel = request.POST.get("panel") or request.GET.get("panel", "")
    context["open_panel"] = panel if panel in ("event", "date", "location", "questions") else ""
    # «Limpiar caras» (faces-cleanup): its notice, its mode (?panel=clean-faces) and the
    # «… caras quitadas · Deshacer» toast after applying it.
    if not view_mode:
        from catalog import face_cleanup_views
        from catalog.services import face_cleanup

        context["faces_notice"] = face_cleanup.notice_count(photo, request.user)
        context["can_clean_faces"] = face_cleanup.can_clean(photo, request.user)
        if panel == "clean-faces" and context["can_clean_faces"]:
            context["clean_faces"] = face_cleanup.grid(context["faces"])
        context["clean_undo"] = face_cleanup_views.undo_toast(request, photo)
    # A non-specific event suggestion was just used: offer the same moment (a toast).
    context["moment_prompt"] = getattr(request, "moment_prompt", False)
    # Questions (spec 5.17): the panel opens when there are open ones or one is being asked.
    context["questions"] = questions.for_photo(photo, request.user)
    context["open_questions"] = sum(1 for q in context["questions"] if q.is_open)
    context["question_topics"] = Question.Topic.choices
    ask_face = request.GET.get("ask_face", "")
    context["ask_face"] = int(ask_face) if ask_face.isdigit() else None
    if context["ask_face"]:
        context["open_panel"] = "questions"
    context["question_users"] = User.objects.filter(is_active=True).exclude(pk=request.user.pk)
    complete = presenters.photo_is_complete(
        photo, context["has_open_proposals"], context["open_questions"]
    )
    context["photo_complete"] = complete
    context["view_mode"] = view_mode
    # What is missing, for the «Incompleta» chip of «Ver» (2.1).
    context["missing_summary"] = (
        ""
        if complete
        else presenters.missing_summary(
            photo, context["has_open_proposals"], context["open_questions"]
        )
    )
    if not request.htmx_partial:  # name fields (editor, voice stories)
        context["people_json"] = presenters.people_json(user=request.user)
        context["locations_json"] = [
            {"name": name} for name in voting.locations().values_list("name", flat=True)
        ]
    context["date_precisions"] = Photo.DatePrecision.choices
    # Voice stories (docs/spec/voice-stories.md).
    context["stories"] = stories.for_photo(photo, request.user)
    context["ready_stories"] = sum(1 for s in context["stories"] if s.status == "ready")
    context["story_persons"] = stories.default_persons(photo, request.user)
    context["story_max_seconds"] = settings.STORY_MAX_SECONDS
    # Then and now (docs/spec/then-and-now.md).
    context["now_photos"] = then_now.ready_for(photo)
    # The version view (docs/spec/colorize.md 4.1, restore.md): only on request (?v=color,
    # ?v=restored) and only to look at it; actions (POST) answer outside it, where
    # cataloguing is. The page holds every image and app.js fades between them; when
    # editing, the rest of the page follows with an HTMX GET that keeps the images
    # (hx-preserve).
    wanted = request.GET.get("v") if request.method == "GET" else None
    engine = request.GET.get("engine") if request.method == "GET" else None
    if not engine and photo.display_kind == display.COLOR and photo.display_variant:
        engine = photo.display_variant.engine  # the colour version every screen shows
    colorize = presenters.colorize_context(
        photo,
        request.user,
        color_view=wanted == "color",
        in_view=context["view_mode"],
        engine=engine,
    )
    restore = presenters.restore_context(
        photo, request.user, restored_view=wanted == "restored", in_view=context["view_mode"]
    )
    context["colorize"] = colorize
    context["restore"] = restore
    context["color_view"] = colorize["color_view"]
    context["restored_view"] = restore["restored_view"]
    view_version = presenters.versions(photo, colorize, restore)["shown"]
    context["variant_view"] = view_version != "original"
    # The image the frame shows (photo-page-preferred-version.md): the version view's, or
    # the one chosen with the switch (X-Photo-Display, kept by app.js for the session),
    # or the user's preferred version, the gallery's; the same for GET and POST, so an
    # edit never changes the image.
    context["display"] = (
        view_version
        if context["variant_view"]
        else _chosen_display(request, colorize, restore) or display.best_kind(photo, request.user)
    )
    context["versions"] = presenters.versions(photo, colorize, restore, context["display"])
    context["here_url"] = presenters.here_url(
        photo, context["nav_query"], not view_mode, view_version
    )
    context["stage"] = presenters.stage_urls(photo, request.user)
    context["color_stage"] = (
        presenters.stage_urls(photo, request.user, colorize["variant"])
        if colorize["variant"]
        else None
    )
    # Every style's colour version, to fade between them (colorize-engines.md).
    context["color_stages"] = [
        (variant, presenters.stage_urls(photo, request.user, variant))
        for variant in colorize["variants"]
    ]
    context["restored_stage"] = (
        presenters.stage_urls(photo, request.user, restore["variant"])
        if restore["variant"]
        else None
    )
    context["stages"] = {
        "original": context["stage"],
        "restored": context["restored_stage"],
        "color": context["color_stage"],
    }
    # «Compartir» and «Descargar» ask which version when there are several (3.1).
    context["version_choices"] = presenters.version_choices(
        photo, context["versions"], colorize, context["stages"]
    )
    if request.user.is_catalog_admin:
        from scanner.services import color

        context["color_modes"] = [
            choice for choice in Photo.ColorMode.choices if choice[0] != Photo.ColorMode.UNKNOWN
        ]
        detected = color.automatic_mode(photo)
        context["color_detected"] = Photo.ColorMode(detected).label if detected else ""
    if not request.htmx_partial and not archive.available():
        # The archive in Drive is not mounted (docs/spec/drive-storage.md): images and
        # changes may fail until it is back.
        messages.warning(request, _("El archivo no está disponible ahora mismo."))
    # «Ver» is the immersive view (docs/spec/screens.md, «Modo vista»).
    if context["view_mode"]:
        template = "catalog/photo_view.html"
    elif request.htmx_partial:
        template = "catalog/_photo_workspace.html"
    else:
        template = "catalog/photo.html"
    return render(request, template, context, status=status)


def _chosen_display(request, colorize, restore):
    """The image chosen with the version switch (X-Photo-Display), if the photo has it."""
    chosen = request.headers.get("X-Photo-Display", "")
    exists = {
        "original": True,
        "restored": restore["variant"] is not None,
        "color": colorize["variant"] is not None,
    }
    return chosen if exists.get(chosen) else ""


def photo_detail(request, pk):
    photo = get_object_or_404(Photo.objects.select_related("scan", "display_variant"), pk=pk)
    # Until its scan is accepted in the review queue, only administrators see the photo.
    if not photo.scan.reviewed and not request.user.is_catalog_admin:
        raise Http404
    return _render_photo(request, photo)


def photo_work_status(request, pk):
    """Polled while a crop, a rotation or a reprocessing is pending: 204 (HTMX swaps
    nothing) until it is done, then 200 with the «photo-work-done» event, on which app.js
    reloads the workspace once. `kind` is what was pending, for the message it then shows."""
    photo = get_object_or_404(Photo.objects.select_related("scan"), pk=pk)
    if not photo.scan.reviewed and not request.user.is_catalog_admin:
        raise Http404
    if photo_work.photo_busy(photo):
        return HttpResponse(status=204)
    text = photo_work.done_text(request.GET.get("kind", ""))
    if text:
        messages.success(request, text)
    response = HttpResponse("")
    response["HX-Trigger"] = "photo-work-done"
    return response


COMPARE_ACTIONS = {
    compare.EVENT: "propose_event",
    compare.DATE: "propose_date",
    compare.LOCATION: "propose_location",
}
_GONE = (Face.Status.REMOVED, Face.Status.REJECTED)


def photo_compare(request, pk):
    """A suggestion side by side with the photo (suggestions-faces-withdraw-compare.md, 3):
    the content of the comparison sheet. A reference, face or match the user cannot see
    answers 404."""
    photo = get_object_or_404(Photo.objects.select_related("scan", "location"), pk=pk)
    if not photo.scan.reviewed and not request.user.is_catalog_admin:
        raise Http404
    field = request.GET.get("field", "")
    if field not in compare.FIELDS:
        raise Http404
    context = {"photo": photo, "field": field, "image_key": vetoes.image_key(request.user)}
    # Opened from elsewhere (an event's candidates, event-matching.md 3.2): «Sí, es este
    # evento» goes back there instead of updating the photo's panel.
    back = request.GET.get("next", "")
    if back and url_has_allowed_host_and_scheme(
        back, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        context["next"] = back
    if field == compare.FACE:
        face = get_object_or_404(
            photo.faces.exclude(status__in=_GONE), pk=_digits(request.GET.get("face"))
        )
        match = compare.visible_face(_digits(request.GET.get("match")), request.user)
        if vetoes.hidden_among(request.user, [face.pk]) or not match.person_id:
            raise Http404
        matches = compare.more_faces(face, match, request.user)
        context.update(
            mine=compare.describe([photo], request.user, {photo.pk: face})[0],
            others=[compare.describe([m.photo], request.user, {m.photo_id: m})[0] for m in matches],
            person=match.person,
            face=face,
        )
    else:
        reference = get_object_or_404(
            Photo.objects.visible().select_related("location"), pk=_digits(request.GET.get("ref"))
        )
        if field == compare.EVENT and request.GET.get("moment"):
            # A photo of the «Crear evento para este momento» sheet: just side by side.
            context.update(
                mine=compare.describe([photo], request.user)[0],
                others=compare.describe([reference], request.user),
                moment_view=True,
            )
            return render(request, "catalog/_photo_compare.html", context)
        found = compare.suggestion(request.GET, field)
        others = compare.more_photos(photo, reference, found)
        if field == compare.EVENT:
            # «Crear evento para este momento» when the reference is from the same moment.
            candidates = photo_suggestions.same_moment(
                photo, photo_suggestions.SceneIndex(), request.user
            )
            context["same_moment"] = photo_events.has_room(photo) and any(
                c.photo_id == reference.pk for c in candidates
            )
        sides = compare.describe(others, request.user)
        if field == compare.EVENT:
            # «También»: the date and place of each similar photo (compare-accept-date-location.md).
            # An event's candidate without a date is offered the event's year.
            event_year = (
                compare.event_year(found.event_type, found.description)
                if request.GET.get("candidate")
                else None
            )
            also = compare.also_options(
                photo, others, request.user, found.event_type, event_year=event_year
            )
            for side, options in zip(sides, also, strict=True):
                side.also = options if options["date"] or options["location"] else None
            context["others_also"] = any(side.also for side in sides)
        context.update(
            mine=compare.describe([photo], request.user)[0],
            others=sides,
            suggestion=found,
            action=reverse(COMPARE_ACTIONS[field], args=[photo.pk]),
        )
    return render(request, "catalog/_photo_compare.html", context)


def photo_date_estimate(request, pk):
    """«¿De cuándo es esta foto?» (photo-date-estimate.md, 5): the content of the comparison
    sheet, comparing the people in the photo with their dated photos."""
    photo = get_object_or_404(Photo.objects.select_related("scan", "location"), pk=pk)
    if not photo.scan.reviewed and not request.user.is_catalog_admin:
        raise Http404
    context = date_estimate.sheet(photo, request.user)
    context.update(
        photo=photo,
        image_key=vetoes.image_key(request.user),
        mine=compare.describe([photo], request.user)[0],
    )
    return render(request, "catalog/_date_estimate_sheet.html", context)


def _digits(value):
    return int(value) if value and value.isdigit() else 0


def next_uncataloged(request):
    after = request.GET.get("after")
    photo = presenters.next_uncataloged(int(after) if after and after.isdigit() else None)
    if photo is None:
        messages.success(request, _("¡No quedan fotos sin catalogar!"))
        return redirect("home")
    # «Siguiente sin catalogar» opens it ready to edit (photo-view-edit-redesign.md, 2).
    return redirect(f"{reverse('photo_detail', args=[photo.pk])}?edit=1")


def _after_action(request, photo, error=None):
    if error:
        messages.error(request, error)
    next_url = request.POST.get("next")
    if next_url and url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(next_url)
    if request.htmx_partial:
        return _render_photo(request, Photo.objects.get(pk=photo.pk))
    url = reverse("photo_detail", args=[photo.pk])
    # Back to the editing view the action came from (photo-view-edit-redesign.md, 2).
    query = {"edit": "1"}
    if PHOTO_NAV_KEY in request.session:
        query["g"] = request.session[PHOTO_NAV_KEY]
    if request.POST.get("selected_face"):
        query["face"] = request.POST["selected_face"]
    return redirect(f"{url}?{urlencode(query)}")


def _run(request, photo, action):
    try:
        action()
    except ValidationError as exc:
        return _after_action(request, photo, error=" ".join(exc.messages))
    return _after_action(request, photo)


@require_POST
@busy.refuse_while_busy(busy.by_face)
def propose_identity(request, face_pk):
    face = get_object_or_404(Face, pk=face_pk)
    person_id = request.POST.get("person_id", "")
    person = (
        get_object_or_404(Person.objects.active(), pk=person_id) if person_id.isdigit() else None
    )
    return _run(
        request,
        face.photo,
        lambda: voting.create_proposal(
            request.user,
            face.photo,
            Proposal.Kind.FACE_IDENTITY,
            face=face,
            person=person,
            person_name=request.POST.get("name", ""),
            new_person=request.POST.get("new_person") == "1",
            # Chosen among the automatic suggestions: scores less (the AI helped).
            value={"suggested": True} if request.POST.get("suggested") else None,
        ),
    )


@require_POST
@busy.refuse_while_busy(busy.by_face)
def propose_remove_face(request, face_pk):
    face = get_object_or_404(Face, pk=face_pk)
    return _run(
        request,
        face.photo,
        lambda: voting.create_proposal(
            request.user, face.photo, Proposal.Kind.REMOVE_FACE, face=face
        ),
    )


@require_POST
@busy.refuse_while_busy(busy.by_photo)
def propose_add_face(request, pk):
    photo = get_object_or_404(Photo, pk=pk)
    box = {k: request.POST.get(k) for k in ("x", "y", "w", "h")}
    return _run(
        request,
        photo,
        lambda: voting.create_proposal(request.user, photo, Proposal.Kind.ADD_FACE, value=box),
    )


@require_POST
def propose_event(request, pk):
    photo = get_object_or_404(Photo, pk=pk)

    def action():
        # Add an event, or change / remove one of the photo's (multiple-events.md).
        event_action = request.POST.get("action") or Proposal.EventAction.ADD
        if event_action not in Proposal.EventAction.values:
            raise ValidationError(_("Acción no válida."))
        target_id = request.POST.get("target", "")
        target = (
            PhotoEvent.objects.filter(pk=target_id, photo=photo).first()
            if target_id.isdigit()
            else None
        )
        if event_action != Proposal.EventAction.ADD and target is None:
            raise ValidationError(_("Ese evento ya no está en la foto."))
        if event_action == Proposal.EventAction.REMOVE:
            voting.create_proposal(
                request.user,
                photo,
                Proposal.Kind.EVENT,
                event_action=event_action,
                target_event=target,
            )
            return
        # «Otro…» sends a typed name: an existing type or a new one for review.
        selected = request.POST.get("event_type", "")
        event_name = request.POST.get("event_name", "").strip() if selected == "new" else ""
        event_type = (
            voting.event_types().filter(pk=selected).first() if selected.isdigit() else None
        )
        proposal = voting.create_proposal(
            request.user,
            photo,
            Proposal.Kind.EVENT,
            event_type=event_type,
            event_name=event_name,
            # Birthdays, weddings…: the persons chosen make the description.
            event_persons=event_people.from_form(request.POST, event_type, request.user),
            event_action=event_action,
            target_event=target,
            value={"description": request.POST.get("description", "")},
        )
        # A suggestion that is not a specific event («¿Misceláneo?»): the photos of the same
        # moment are offered one event of their own (photo-suggestions.md).
        if request.POST.get("suggested") and not photo_events.is_specific(
            proposal.event_type, proposal.value.get("description", "")
        ):
            request.moment_prompt = True
        if request.POST.get("suggested"):
            _propose_also(request, photo)

    def in_one_go():
        with transaction.atomic():
            action()

    return _run(request, photo, in_one_go)


def _propose_also(request, photo):
    """«También» of «Sí, es este evento» (compare-accept-date-location.md, 2): the similar
    photo's date and place as ordinary proposals, in the event's transaction."""
    done = [_("evento")]
    if request.POST.get("with_date") == "1":
        _propose_date(request, photo, _date_value(request.POST, prefix="date_"))
        done.append(_("fecha"))
    pk = request.POST.get("with_location", "")
    location = Location.objects.enabled().filter(pk=pk).first() if pk.isdigit() else None
    if location is not None:
        voting.create_proposal(
            request.user,
            photo,
            Proposal.Kind.LOCATION,
            location_name=location.name,
            locality="",
        )
        done.append(_("ubicación"))
    if len(done) > 1:
        messages.success(
            request,
            _("Propuesto: %(items)s") % {"items": get_text_list(done, _("y"))},
        )


@require_POST
def moment_event(request, pk):
    """«Crear evento para este momento» (photo-suggestions.md): one event for the photo and
    the photos of the same moment ticked in the sheet."""
    photo = get_object_or_404(Photo.objects.visible(), pk=pk)

    def action():
        selected = request.POST.get("event_type", "")
        event_type = (
            voting.event_types().filter(pk=selected, subjects=0).first()
            if selected.isdigit()
            else None
        )
        ids = [int(v) for v in request.POST.getlist("photos") if v.isdigit()]
        date = None
        if request.POST.get("with_date") and request.POST.get("year", "").isdigit():
            date = (request.POST.get("precision"), int(request.POST["year"]))
        location = None
        if request.POST.get("with_location", "").isdigit():
            location = Location.objects.enabled().filter(pk=request.POST["with_location"]).first()
        description = request.POST.get("description", "")
        result = moments.create_for_moment(
            request.user, photo, ids, event_type, description, date=date, location=location
        )
        messages.success(request, result.message(request.user, " ".join(description.split())))

    return _run(request, photo, action)


def selection_event_sheet(request):
    """«Crear evento» from the gallery selection (event-from-selection.md): the sheet, for
    every user, with the selected photos and the similar ones."""
    try:
        ids = batch_tagging.parse_ids(request.GET.get("ids"))
    except ValidationError as exc:
        return HttpResponseBadRequest(" ".join(exc.messages))
    photos = batch_tagging.photos_for(ids)
    if not photos:
        raise Http404
    sheet = selection_events.build(photos, request.user)
    return render(
        request,
        "catalog/_selection_event_sheet.html",
        {
            "sheet": sheet,
            "photo": sheet.photo,
            "event_types": voting.event_types().filter(subjects=0),
            "location_names": selection_events.location_names(sheet),
            "sample_size": selection_events.SAMPLE_SIZE,
        },
    )


def _selection_event_values(post):
    """(event type, description) of the sheet: typed (new) or an existing event."""
    if post.get("mode") == "existing":
        type_id, _sep, description = post.get("existing", "").partition(":")
    else:
        type_id, description = post.get("event_type", ""), post.get("description", "")
    event_type = (
        voting.event_types().filter(pk=type_id, subjects=0).first() if type_id.isdigit() else None
    )
    return event_type, " ".join(description.split())


@require_POST
def selection_event(request):
    """Save «Crear evento» from the gallery selection: one proposal per ticked photo."""
    next_url = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        next_url = reverse("gallery")
    existing = request.POST.get("mode") == "existing"
    try:
        ids = batch_tagging.parse_ids(
            request.POST.getlist("photos"),
            limit=settings.BATCH_MAX_PHOTOS + selection_events.SELECTION_EVENT_SUGGESTIONS,
        )
        photos = batch_tagging.photos_for(ids)
        if not photos:
            raise ValidationError(_("Marca al menos una foto."))
        event_type, description = _selection_event_values(request.POST)
        date = None
        if request.POST.get("with_date") and request.POST.get("year", "").isdigit():
            precision = request.POST.get("precision")
            if precision != Photo.DatePrecision.DECADE:
                precision = Photo.DatePrecision.YEAR
            date = (precision, int(request.POST["year"]))
        location = None
        if request.POST.get("with_location", "").isdigit():
            location = Location.objects.enabled().filter(pk=request.POST["with_location"]).first()
        result = moments.create_for_photos(
            request.user, photos, event_type, description, date=date, location=location
        )
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect(next_url)
    audit.log(
        request.user,
        "event.selection",
        None,
        photos=len(result.proposed),
        skipped_open=result.skipped_open,
        skipped_done=result.skipped_done,
        skipped_other=result.skipped_other,
        event_type=event_type.pk,
        description=description,
        existing=existing,
    )
    name = f"{event_type} — {description}"
    messages.success(request, result.selection_message(request.user, name, existing=existing))
    return redirect(next_url)


@require_POST
def propose_location(request, pk):
    photo = get_object_or_404(Photo, pk=pk)
    return _run(
        request,
        photo,
        lambda: voting.create_proposal(
            request.user,
            photo,
            Proposal.Kind.LOCATION,
            location_name=request.POST.get("location", ""),
            locality=request.POST.get("locality", ""),
        ),
    )


def _date_value(post, prefix=""):
    """The value of a date proposal from a form: `{prefix}precision`, `{prefix}year` and, for
    exact dates, `{prefix}date` (YYYY-MM-DD). Shared by «Fecha» and the comparison's «También»."""
    precision = post.get(f"{prefix}precision")
    value = {"precision": precision, "year": post.get(f"{prefix}year")}
    if precision == Photo.DatePrecision.EXACT:
        parts = (post.get(f"{prefix}date") or "").split("-")
        if len(parts) != 3:
            raise ValidationError(_("Indica la fecha completa."))
        value.update(year=parts[0], month=parts[1], day=parts[2])
    return value


def _propose_date(request, photo, value):
    voting.create_proposal(request.user, photo, Proposal.Kind.DATE, value=value)
    # Out of what who is in it allows: a warning, never a block (life-dates.md).
    normalized = voting.normalize_date(
        value["precision"], value["year"], value.get("month"), value.get("day")
    )
    warning = life_dates.out_of_range_warning(photo, normalized)
    if warning:
        messages.warning(request, warning)


@require_POST
def propose_date(request, pk):
    photo = get_object_or_404(Photo, pk=pk)
    return _run(request, photo, lambda: _propose_date(request, photo, _date_value(request.POST)))


@admin_required
def batch_tag(request):
    """Tag the photos selected in the gallery at once (administrators, spec 5.5)."""
    if request.method == "POST":
        return _batch_tag_save(request)
    try:
        ids = batch_tagging.parse_ids(request.GET.get("ids"))
    except ValidationError as exc:
        return HttpResponseBadRequest(" ".join(exc.messages))
    photos = batch_tagging.photos_for(ids)
    if not photos:
        raise Http404
    suggestions = photo_suggestions.suggestions_for_selection(
        photos, photo_suggestions.SceneIndex()
    )
    photo_suggestions.attach_references(suggestions)
    return render(
        request,
        "catalog/_batch_sheet.html",
        {
            "photos": photos,
            "with_event": Photo.objects.filter(pk__in=[p.pk for p in photos])
            .with_any_event()
            .count(),
            "with_date": sum(1 for p in photos if p.date_value),
            "with_location": sum(1 for p in photos if p.location_id),
            "suggestions": suggestions,
            "event_types": voting.event_types(),
            "date_precisions": Photo.DatePrecision.choices,
            "locations_json": [
                {"name": name} for name in voting.locations().values_list("name", flat=True)
            ],
            # Birthdays, weddings…: the protagonists are chosen among the persons.
            "people_json": presenters.people_json(user=request.user),
        },
    )


def _batch_values(post, user):
    """The event, date and location filled in the batch form (empty ones are left as they are)."""
    event = date = location = None
    selected = post.get("event_type", "")
    if selected:
        event_type = (
            voting.event_types().filter(pk=selected).first() if selected.isdigit() else None
        )
        event = {
            "event_type": event_type,
            "event_name": post.get("event_name", "") if selected == "new" else "",
            "description": post.get("description", ""),
            "persons": event_people.from_form(post, event_type, user),
        }
    precision = post.get("precision", "")
    if precision == Photo.DatePrecision.EXACT and post.get("date"):
        parts = post["date"].split("-")
        if len(parts) != 3:
            raise ValidationError(_("Indica la fecha completa."))
        date = {"precision": precision, "year": parts[0], "month": parts[1], "day": parts[2]}
    elif precision != Photo.DatePrecision.EXACT and post.get("year", "").strip():
        date = {"precision": precision, "year": post["year"].strip()}
    if post.get("location", "").strip():
        location = {"name": post["location"], "locality": post.get("locality", "")}
    return event, date, location


def _batch_summary(results):
    labels = {"event": _("Evento"), "date": _("Fecha"), "location": _("Ubicación")}
    parts = []
    for name, result in results.items():
        if name == "event":
            bits = [_("añadido en %(count)s") % {"count": result.saved}]
        else:
            bits = [_("guardado en %(count)s") % {"count": result.saved}]
        if result.already:
            text = ngettext("%(count)s ya lo tenía", "%(count)s ya lo tenían", result.already)
            bits.append(text % {"count": result.already})
        if result.other and name == "event":
            text = ngettext(
                "%(count)s tenía otro de ese tipo",
                "%(count)s tenían otro de ese tipo",
                result.other,
            )
            bits.append(text % {"count": result.other})
        elif result.other:
            text = ngettext("%(count)s tiene otro", "%(count)s tienen otro", result.other)
            bits.append(text % {"count": result.other})
        if result.full:
            bits.append(_("%(count)s sin hueco") % {"count": result.full})
        if result.failed:
            bits.append(_("%(count)s con error") % {"count": len(result.failed)})
        parts.append(f"{labels[name]}: {', '.join(bits)}")
    return ". ".join(parts) + "."


def _batch_tag_save(request):
    next_url = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        next_url = reverse("gallery")
    try:
        ids = batch_tagging.parse_ids(request.POST.get("ids"))
        event, date, location = _batch_values(request.POST, request.user)
        results = batch_tagging.apply(
            request.user,
            ids,
            event=event,
            date=date,
            location=location,
            overwrite=bool(request.POST.get("overwrite")),
        )
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    else:
        messages.success(request, _batch_summary(results))
    return redirect(next_url)


def download_photos(request):
    """One photo as JPEG or several as a ZIP (when the browser cannot share files), as the
    user sees them: in their best version (docs/spec/display.md).

    `?variant=original|restored|color` (one photo, photo-view-edit-redesign.md 3.1): that
    version, as «Descargar» gives it; a version the photo lacks is a 404."""
    photos = sharing.photos_for(sharing.parse_ids(request.GET.get("ids")))
    if not photos:
        raise Http404
    variant = request.GET.get("variant") or None
    if variant not in (None, *display.KINDS) or (variant and len(photos) != 1):
        raise Http404
    if variant in display.VARIANT_KINDS:
        return _variant_download(request, photos[0], variant)
    audit.log(request.user, "photo.download", None, count=len(photos), ids=[p.pk for p in photos])
    if len(photos) == 1:
        response = FileResponse(
            sharing.open_photo(photos[0], request.user, variant),
            content_type="image/jpeg",
            as_attachment=True,
            filename=sharing.download_name(photos[0]),
        )
    else:
        response = StreamingHttpResponse(
            sharing.zip_stream(photos, user=request.user), content_type="application/zip"
        )
        response["Content-Disposition"] = 'attachment; filename="PhotoTag.zip"'
    response["Cache-Control"] = "private, no-store"
    return response


def _variant_download(request, photo, variant):
    from catalog.external_views import download_response
    from catalog.services import colorize_jobs, variant_storage

    if variant == "restored":
        found = colorize_jobs.restored_variant(photo)
    else:
        found = presenters.color_variant(photo, request.GET.get("engine"))
    if found is None:
        raise Http404
    return download_response(request, photo, variant_storage.path(found.image_key), variant)


@require_POST
def log_share(request):
    """Audit trail for photos sent with the device's share sheet."""
    ids = [p.pk for p in sharing.photos_for(sharing.parse_ids(request.POST.get("ids")))]
    if ids:
        audit.log(request.user, "photo.share", None, count=len(ids), ids=ids)
    return HttpResponse(status=204)


@admin_required
@require_POST
@busy.refuse_while_busy(busy.by_photo)
def set_color_mode(request, pk):
    """An administrator corrects the detected colour mode, or goes back to it."""
    from scanner.services import color

    photo = get_object_or_404(Photo, pk=pk)
    mode = request.POST.get("mode", "")
    if mode == "auto":
        color.set_automatic(photo)
    elif mode in Photo.ColorMode.values and mode != Photo.ColorMode.UNKNOWN:
        color.set_manual(photo, mode)
    else:
        return _after_action(request, photo, error=_("Modo de color no válido."))
    audit.log(request.user, "photo.color_mode", photo, mode=mode)
    return _after_action(request, photo)


@admin_required
@require_POST
@busy.refuse_while_busy(busy.by_photo)
def rotate_photo(request, pk):
    from scanner.services.rotation import DIRECTION_DEGREES, request_rotation

    photo = get_object_or_404(Photo, pk=pk)
    direction = request.POST.get("direction") or "right"
    if direction not in DIRECTION_DEGREES:
        return HttpResponseBadRequest()
    request_rotation(request.user, photo, direction)
    return _after_action(request, photo)


@admin_required
@require_POST
@busy.refuse_while_busy(busy.by_photo)
def photo_corners_mode(request, pk):
    """«Rellenar con IA» or «Quitar relleno» from the photo's chip
    (docs/spec/rounded-corners.md, 4): the crop is made again, filled or not."""
    from scanner.services import recrop

    photo = get_object_or_404(Photo.objects.select_related("scan"), pk=pk)
    mode = request.POST.get("mode", "")
    if mode not in (Photo.CornersMode.FILL, Photo.CornersMode.KEEP):
        return HttpResponseBadRequest()  # «Recortar» is no longer offered
    try:
        recrop.request_corners_mode(request.user, photo, mode)
    except recrop.CropError:
        return HttpResponseBadRequest()
    return _after_action(request, photo)


@admin_required
@require_POST
@busy.refuse_while_busy(busy.by_photo)
def photo_corners_refill(request, pk):
    """«Volver a rellenar» (docs/spec/rounded-corners.md, 4): the photo is left for the
    worker, which fills its corners again with LaMa, same crop. Locked meanwhile."""
    from catalog.services import corner_views
    from scanner.services import corner_jobs

    photo = get_object_or_404(Photo.objects.select_related("scan"), pk=pk)
    summary = corner_views.summary(photo)
    if not summary or not summary["can_refill"]:
        return HttpResponseBadRequest()
    corner_jobs.request_refill(request.user, photo)
    return _after_action(request, photo)


@admin_required
def photo_unfilled(request, pk):
    """«Ver sin rellenar»: the crop as it was before filling its corners, made again from
    the scan's preview (the scan itself is only in the worker)."""
    from catalog.services import corner_views

    photo = get_object_or_404(Photo.objects.select_related("scan"), pk=pk)
    body = corner_views.unfilled_jpeg(photo)
    if body is None:
        raise Http404
    response = HttpResponse(body, content_type="image/jpeg")
    response["Cache-Control"] = "private, no-store"
    return response


@admin_required
@require_POST
def dismiss_crop_covers(request, pk):
    """Close the «this crop covers photo N» notice without touching that photo."""
    photo = get_object_or_404(Photo, pk=pk)
    Photo.objects.filter(pk=photo.pk).update(crop_covers=None)
    return _after_action(request, photo)


def _corners_mode(post):
    """The editor's «Rellenar esquinas redondeadas con IA» checkbox: fill when ticked,
    keep (exactly the box) otherwise (fix-corners-on-demand-checkbox.md, 2)."""
    return Photo.CornersMode.FILL if post.get("corners") == "fill" else Photo.CornersMode.KEEP


@admin_required
@busy.refuse_while_busy(busy.by_photo)
def crop_photo(request, pk):
    """Editor to move the edges of a photo over its scan and straighten it."""
    from catalog.services import corner_views
    from scanner.services import recrop

    photo = get_object_or_404(Photo.objects.select_related("scan"), pk=pk)
    # Back where it was opened from: the photo being edited (its toolbar passes `next`, with
    # the mode, filters and version) or the review queue (desktop-layout.md 4.2). Without
    # `next`, the editing view, since cropping is only reached from editing.
    back = _safe_next(
        request,
        presenters.here_url(photo, request.session.get(PHOTO_NAV_KEY, ""), editing=True),
    )
    error = None
    ready = recrop.editor_ready(photo)
    corners_choice = ready and not photo.crop_quad and recrop.corners_apply(photo)
    if request.method == "POST":
        try:
            if request.POST.get("mode") == "quad":
                points = [
                    [float(request.POST[f"q{i}x"]), float(request.POST[f"q{i}y"])] for i in range(4)
                ]
                recrop.request_quad(request.user, photo, points)
            else:
                box = [float(request.POST[k]) for k in ("x0", "y0", "x1", "y1")]
                angle = float(request.POST["angle"])
                corners_mode = _corners_mode(request.POST) if corners_choice else None
                if corners_mode == Photo.CornersMode.FILL and not corner_views.box_rounded(
                    photo, box, angle
                ):
                    corners_mode = Photo.CornersMode.KEEP
                    messages.info(
                        request,
                        _("No se han encontrado esquinas redondeadas: no se ha rellenado nada."),
                    )
                recrop.request_crop(request.user, photo, box, angle, corners_mode=corners_mode)
        except (KeyError, ValueError):
            error = _("No se puede recortar así: el recuadro se sale del escaneo o es muy pequeño.")
        else:
            messages.success(request, _("Recorte guardado. Se aplica en unos segundos."))
            return redirect(back)
    rect = photo.crop_rect
    quad = None
    if ready:
        current, _size = recrop.photo_geometry(photo)
        quad = recrop.photo_order_to_view([list(p) for p in current], photo.rotation)
        # Phone photos of a print: start from the detected corners (only a suggestion).
        if not photo.crop_manual and recrop.is_single_upload(photo):
            quad = recrop.suggest_quad(photo) or quad
    return render(
        request,
        "catalog/crop.html",
        {
            "photo": photo,
            "scan": photo.scan,
            "ready": ready,
            "perspective": bool(photo.crop_quad),
            "error": error,
            "corners_choice": corners_choice,
            "page_title": _("Recortar foto"),
            "back_url": back,
            "back_label": _("Volver a la foto"),
            "save_label": _("Guardar recorte"),
            "crop": {
                "cx": rect.get("cx"),
                "cy": rect.get("cy"),
                "w": rect.get("w"),
                "h": rect.get("h"),
                "angle": rect.get("angle", 0),
                "inset": recrop.inset(photo) if rect.get("w") else 0,
                "rotation": photo.rotation,
                "width": photo.width,
                "height": photo.height,
                "scanWidth": photo.scan.width,
                "scanHeight": photo.scan.height,
                "maxAngle": recrop.MAX_STRAIGHTEN,
                "minSide": recrop.MIN_SIDE,
                "quad": [[round(x, 1), round(y, 1)] for x, y in quad] if quad else None,
                "detectUrl": reverse("crop_detect", args=[photo.pk]),
                "others": _other_photos(photo.scan, exclude=photo.pk) if ready else [],
            },
        },
        status=400 if error else 200,
    )


def _other_photos(scan, exclude=None):
    """Photos of the scan already cut (and being added), drawn in the crop editor."""
    from scanner.services import recrop

    return [
        {"label": label, "corners": corners}
        for label, corners in recrop.scan_polygons(scan, exclude=exclude)
    ]


def _safe_next(request, default):
    """`next` (GET or POST) when it is a URL of this site, else `default`."""
    url = request.POST.get("next") or request.GET.get("next")
    if url and url_has_allowed_host_and_scheme(
        url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return url
    return default


ADDITIONS_SHOWN_MINUTES = 30  # photos added by hand stay listed this long after


@admin_required
def scan_additions(request, pk):
    """Status of the photos being added by hand to a scan (polled while any is pending):
    «Añadiendo…», links to those just created and errors."""
    import datetime

    from django.utils import timezone

    from catalog.models import PhotoAddition

    scan = get_object_or_404(Scan, pk=pk)
    since = timezone.now() - datetime.timedelta(minutes=ADDITIONS_SHOWN_MINUTES)
    additions = list(
        PhotoAddition.objects.filter(scan=scan)
        .filter(Q(done_at__isnull=True) | Q(done_at__gte=since))
        .select_related("photo")
    )
    return render(
        request,
        "catalog/_scan_additions.html",
        {
            "scan": scan,
            "pending": sum(1 for a in additions if a.done_at is None),
            "added": [a.photo for a in additions if a.photo_id],
            "failed": [a for a in additions if a.error],
        },
    )


@admin_required
def add_scan_photo(request, pk):
    """Add by hand a photo the detection missed (docs/spec/scanner.md, «Añadir una foto a
    mano»): the crop editor over the whole scan, starting from its largest free area."""
    from scanner.services import images, recrop

    scan = get_object_or_404(Scan, pk=pk)
    first = scan.photos.filter(discarded=False).order_by("index").first()
    default = reverse("photo_detail", args=[first.pk]) if first else reverse("admin_review_queue")
    back = _safe_next(request, default)
    error = None
    if request.method == "POST":
        try:
            base = {key: float(request.POST[f"base_{key}"]) for key in ("cx", "cy", "w", "h")}
            base["angle"] = 0
            if request.POST.get("mode") == "quad":
                points = [
                    [float(request.POST[f"q{i}x"]), float(request.POST[f"q{i}y"])] for i in range(4)
                ]
                recrop.request_addition(request.user, scan, base, points=points)
            else:
                box = [float(request.POST[k]) for k in ("x0", "y0", "x1", "y1")]
                angle = float(request.POST["angle"])
                recrop.request_addition(
                    request.user,
                    scan,
                    base,
                    box=box,
                    angle=angle,
                    corners_fill=_corners_mode(request.POST) == Photo.CornersMode.FILL,
                )
        except (KeyError, ValueError):
            error = _("No se puede añadir así: el recuadro se sale del escaneo o es muy pequeño.")
        else:
            messages.success(request, _("Foto añadida al escaneo. Aparecerá en unos segundos."))
            return redirect(back)
    ready = bool(scan.width) and images.preview_path(scan.sha256).exists()
    rect = recrop.free_box(scan) if ready else None
    corners_choice = ready and recrop.scan_has_lid(scan)
    return render(
        request,
        "catalog/crop.html",
        {
            "scan": scan,
            "adding": True,
            "ready": ready,
            "perspective": False,
            "error": error,
            "corners_choice": corners_choice,
            "page_title": _("Añadir foto del escaneo"),
            "back_url": back,
            "back_label": _("Volver"),
            "save_label": _("Añadir foto"),
            "crop": {
                "adding": True,
                "cx": rect["cx"],
                "cy": rect["cy"],
                "w": rect["w"],
                "h": rect["h"],
                "angle": 0,
                "inset": 0,
                "rotation": 0,
                "width": rect["w"],
                "height": rect["h"],
                "scanWidth": scan.width,
                "scanHeight": scan.height,
                "maxAngle": recrop.MAX_STRAIGHTEN,
                "minSide": recrop.MIN_SIDE,
                "quad": [[round(x, 1), round(y, 1)] for x, y in recrop.rect_quad(rect, 0)],
                "detectUrl": None,
                "others": _other_photos(scan),
            }
            if rect
            else None,
        },
        status=400 if error else 200,
    )


@admin_required
def crop_detect(request, pk):
    """Suggested corners of the print in the photo's scan (perspective mode)."""
    from scanner.services import recrop

    photo = get_object_or_404(Photo.objects.select_related("scan"), pk=pk)
    return JsonResponse({"quad": recrop.suggest_quad(photo)})


@admin_required
def scan_preview(request, pk):
    from scanner.services.images import preview_path

    scan = get_object_or_404(Scan, pk=pk)
    path = preview_path(scan.sha256)
    if not path.exists():
        raise Http404
    return image_response(request, version=scan.sha256[:16], path=path)


def _run_about_person(request, proposal, action):
    """Votes and decisions on a person's dates go back to their page (life-dates.md)."""
    try:
        action()
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    return redirect(data_sheet_url(proposal.person_id, "life-dates"))


@require_POST
def vote(request, pk):
    proposal = get_object_or_404(Proposal, pk=pk)
    value = Vote.UP if request.POST.get("value") == "up" else Vote.DOWN
    action = lambda: voting.cast_vote(request.user, proposal, value)  # noqa: E731
    if proposal.about_person:
        return _run_about_person(request, proposal, action)
    return _run(request, proposal.photo, action)


@require_POST
def withdraw_proposal(request, pk):
    """«Retirar»: the author takes back an open proposal nobody else has voted
    (suggestions-faces-withdraw-compare.md, 2.2)."""
    proposal = get_object_or_404(Proposal, pk=pk)
    action = lambda: voting.withdraw(request.user, proposal)  # noqa: E731
    if proposal.about_person:
        return _run_about_person(request, proposal, action)
    return _run(request, proposal.photo, action)


@admin_required
@require_POST
def decide(request, pk):
    proposal = get_object_or_404(Proposal, pk=pk)
    accept = request.POST.get("decision") == "accept"
    action = lambda: voting.admin_decide(request.user, proposal, accept)  # noqa: E731
    if proposal.about_person:
        return _run_about_person(request, proposal, action)
    return _run(request, proposal.photo, action)


@require_POST
def propose_life_date(request, pk):
    """Propose a person's birth or death date (docs/spec/life-dates.md)."""
    person = get_object_or_404(Person.objects.active(), pk=pk)
    if vetoes.person_hidden(request.user, person):
        raise Http404
    which = request.POST.get("which")
    if which not in life_dates.KINDS:
        return HttpResponseBadRequest()
    try:
        _proposal, warnings = life_dates.propose(
            request.user,
            person,
            which,
            request.POST.get("precision"),
            request.POST.get("year"),
            request.POST.get("month"),
            request.POST.get("day"),
        )
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    else:
        for warning in warnings:
            messages.warning(request, warning)
    return redirect(data_sheet_url(person.pk, "life-dates"))


# ---------------------------------------------------------------------------
# Images: always through an authenticated view, never as public static files
# ---------------------------------------------------------------------------


def photo_image(request, pk, size, kind=None):
    """The image of a photo: its best version for the user or, with `kind`, that version
    (docs/spec/display.md). Which one is only decided by catalog/services/display.py."""
    if size not in IMAGE_SIZES or kind not in (None, *display.KINDS):
        raise Http404
    photo = get_object_or_404(Photo.objects.select_related("display_variant"), pk=pk)
    shown = _exact_version(photo, kind, request.GET.get("engine")) or display.resolve(
        photo, kind, user=request.user
    )
    path, stand_in = shown.pick(size)
    if not path.exists() and shown.variant is not None:
        # The files of the version are missing: the original meanwhile, never kept.
        shown = display.resolve(photo, display.ORIGINAL)
        path, stand_in = shown.pick(size)[0], True
    if not path.exists():
        raise Http404
    key = vetoes.image_key(request.user)
    response = photo_image_response(
        request,
        photo=photo,
        path=path,
        version=f"{shown.stamp}{key}",
        stem=shown.stem,
        size=size,
        stand_in=stand_in,
        kind=shown.kind,
    )
    if kind is not None:
        response["Content-Location"] = display.kind_url(pk, size, shown.kind, shown.stamp, key)
    if settings.DEBUG:
        response["X-Display-Kind"] = shown.kind
    return response


def _exact_version(photo, kind, engine):
    """The version of one style (`?engine=`, colorize-engines.md, «Comparar estilos»), if
    the photo has it: whoever names it wants to see that one, whatever its shape."""
    if not engine or kind not in display.VARIANT_KINDS:
        return None
    variant = photo.variants.filter(kind=display.VARIANT_KINDS[kind], engine=engine).first()
    return display.Resolved(photo, kind, variant) if variant else None


def photo_image_alias(request, pk, size, kind):
    """The old addresses of the colour and restored versions, for one release."""
    if size not in IMAGE_SIZES:
        raise Http404
    query = request.GET.urlencode()
    url = reverse("photo_image_kind", args=[pk, size, kind])
    return HttpResponsePermanentRedirect(f"{url}?{query}" if query else url)


def face_image(request, pk):
    """Square-ish crop around a face, used as person avatar (made once, then cached), cut
    from the version of the photo the user sees."""
    face = get_object_or_404(Face.objects.select_related("photo__display_variant"), pk=pk)
    photo = face.photo
    source = display.path(photo, 1600, user=request.user)
    if not source.exists():
        raise Http404
    boxes = vetoes.faces_to_blur(request.user, photo)
    version = image_cache.face_version(
        face, display.stamp(photo, user=request.user), vetoes.image_key(request.user)
    )
    return image_response(
        request,
        version=version,
        tag_parts=("face", face.pk, image_cache.boxes_key(boxes) if boxes else ""),
        mtime=source.stat().st_mtime,
        body=lambda: image_cache.face_avatar(face, request.user, boxes),
    )
