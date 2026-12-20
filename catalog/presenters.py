"""Query helpers that shape catalog data for templates."""

from django.conf import settings
from django.db.models import Count, OuterRef, Q, Subquery
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from catalog.models import Face, Photo, Proposal, Vote
from catalog.services import photo_events, photo_suggestions, photo_work, vetoes
from catalog.services.avatars import face_url
from catalog.services.similarity import IdentityIndex


def with_tally(proposals, user):
    return proposals.annotate(
        ups=Count("votes", filter=Q(votes__value=Vote.UP)),
        downs=Count("votes", filter=Q(votes__value=Vote.DOWN)),
        # Votes of others: while there are none, the author can withdraw it.
        other_votes=Count("votes", filter=~Q(votes__user=user)),
        my_vote=Subquery(
            Vote.objects.filter(proposal=OuterRef("pk"), user=user).values("value")[:1]
        ),
    ).select_related("person", "event_type", "author", "decided_by")


def _protagonists(event, photo, vetoed):
    """Events of persons (docs/spec/events.md): the chips of its protagonists (not the
    vetoed ones), or «Sin enlazar a sus personas» with the persons its description
    suggests, ready in the «Enlazar» form."""
    from catalog.services import event_people

    event.protagonists, event.unlinked = [], False
    if not event.event_type.subjects:
        return
    if event.subjects:
        event.protagonists = [p for p in event.subjects if p.pk not in vetoed]
        avatars = person_avatars([p.pk for p in event.protagonists])
        for person in event.protagonists:
            person.avatar_id = avatars.get(person.pk)
        return
    event.unlinked = True
    suggestion = event_people.suggest(event.event_type, event.description, [photo])
    event.subjects = [p if p is not None and p.pk not in vetoed else None for p in suggestion]


def photo_context(photo, user, selected_face=None, nav_query="", editing=False):
    """Everything the photo page shows. `nav_query`: the gallery filters it was opened with
    (`?g=…`); anterior/siguiente follow the gallery's order (docs/spec/screens.md)."""

    open_proposals = list(
        with_tally(
            Proposal.objects.filter(photo=photo, status=Proposal.Status.OPEN), user
        ).order_by("created_at", "id")
    )
    faces = list(
        photo.faces.filter(status__in=[Face.Status.ACTIVE, Face.Status.PROPOSED])
        .select_related("person")
        .order_by("x", "id")
    )
    by_face = {}
    for proposal in open_proposals:
        if proposal.face_id:
            by_face.setdefault(proposal.face_id, []).append(proposal)
    # Faces of persons the user vetoed: no box, name, panel or proposals (they are blurred
    # in the image, docs/spec/vetoes.md).
    for face in faces:
        face.identity_proposals = [
            p for p in by_face.get(face.pk, []) if p.kind == Proposal.Kind.FACE_IDENTITY
        ]
    hidden = vetoes.hidden_face_ids(user, faces)
    if hidden:
        faces = [face for face in faces if face.pk not in hidden]
        open_proposals = [p for p in open_proposals if p.face_id not in hidden]
    vetoed = vetoes.vetoed_ids(user)
    # Ignored faces («No sugerir esta cara», «Limpiar caras») are not drawn on the photo
    # nor listed: only in the viewer's «Mostrar caras» and in «Caras quitadas». They are
    # numbered after the others.
    ignored = [face for face in faces if face.ignored and not face.person_id]
    faces = [face for face in faces if face not in ignored]
    for number, face in enumerate(ignored, start=len(faces) + 1):
        face.number = number
        face.box = face.as_percent()
    index = IdentityIndex() if any(not f.person_id for f in faces) else None
    for number, face in enumerate(faces, start=1):
        face.number = number
        face.box = face.as_percent()
        face.open_proposals = by_face.get(face.pk, [])
        # Accepted person and nothing open: its panel starts folded, number in green.
        face.consolidated = bool(face.person_id and not face.open_proposals)
        face.identity_proposals = [
            p for p in face.open_proposals if p.kind == Proposal.Kind.FACE_IDENTITY
        ]
        face.other_proposals = [
            p for p in face.open_proposals if p.kind != Proposal.Kind.FACE_IDENTITY
        ]
        face.suggestions = [
            suggestion
            for suggestion in (index.suggestions_for_face(face) if index else [])
            if suggestion.person.pk not in vetoed
        ]
    suggestion_faces([s for face in faces for s in face.suggestions], user)
    # Age of each person in the photo, when both dates are known (life-dates.md).
    from catalog.services import date_estimate, life_dates

    when = life_dates.photo_period(photo)
    for face in faces:
        face.age_label = (
            life_dates.age_text(
                life_dates.age_range(face.person, when),
                months=life_dates.month_range(face.person, when),
            )
            if face.person and when
            else ""
        )
    events = photo_events.events_of(photo)
    event_proposals = [p for p in open_proposals if p.kind == Proposal.Kind.EVENT]
    for event in events:
        # «Cambiar por…» and «Quitar este evento», under the event they are about.
        event.open_proposals = [p for p in event_proposals if p.target_event_id == event.pk]
        event.subjects = photo_events.persons_of(event)  # to fill «Cambiar»
        event.form_id = f"event-{event.pk}"
        _protagonists(event, photo, vetoed)
    room = photo_events.has_room(photo, events)
    scene = {field: [] for field in photo_suggestions.FIELDS}
    index = None
    if room or not (photo.date_value and photo.location_id):
        index = photo_suggestions.SceneIndex()
        scene = photo_suggestions.suggestions_for_photo(photo, index)
        photo_suggestions.attach_references(scene)
    # Photos from the same moment (photo-suggestions.md): one event for all of them.
    moment = None
    if editing and room:
        from catalog.services import moments

        candidates = photo_suggestions.same_moment(photo, index, user)
        suggested = scene[photo_suggestions.EVENT]
        moment = moments.sheet_for(
            photo, candidates, suggested[0].event_type if suggested else None
        )
    return {
        "photo": photo,
        "faces": faces,
        "ignored_faces": ignored,
        "viewer_faces": faces + ignored,
        "selected_face": selected_face,
        "event_proposals": event_proposals,
        "photo_events": events,
        "event_summary": ", ".join(dict.fromkeys(str(event.event_type) for event in events)),
        # Proposals to add an event (the others are shown under their event).
        "add_event_proposals": [p for p in event_proposals if not p.target_event_id],
        "event_room": room,
        "max_events": photo_events.max_events(),
        # Types without protagonists the photo has: choosing one changes that event.
        "event_replaces": {
            event.event_type_id: photo_events.label(event)
            for event in events
            if not event.event_type.subjects
        },
        "date_proposals": [p for p in open_proposals if p.kind == Proposal.Kind.DATE],
        # When it can be, by who is in it (docs/spec/life-dates.md).
        "life_suggestion": life_dates.suggestion(photo),
        # «¿De cuándo es esta foto?» (photo-date-estimate.md, 1): something to compare.
        "date_estimate_available": date_estimate.available(photo, user),
        "location_proposals": [p for p in open_proposals if p.kind == Proposal.Kind.LOCATION],
        "event_suggestions": scene[photo_suggestions.EVENT],
        "moment": moment,
        "date_suggestions": scene[photo_suggestions.DATE],
        "location_suggestions": scene[photo_suggestions.LOCATION],
        **_neighbour_urls(photo, user, nav_query, editing),
        "has_open_proposals": bool(open_proposals),
        # Rounded corners filled or cropped out (docs/spec/rounded-corners.md, 4): a chip
        # of the editing header only.
        "corners": _corners(photo, user) if editing else None,
        # A crop, rotation or reprocessing still being applied: the photo is locked.
        "busy": photo_work.pending(photo),
        "busy_text": photo_work.busy_text(photo),
        "busy_corners": photo_work.filling_corners(photo),
        # Where the screens that leave the photo (crop, then and now) come back to: the
        # same mode and gallery filters; the view adds the version shown (?v=).
        "here_url": here_url(photo, nav_query, editing),
    }


def here_url(photo, nav_query="", editing=False, version=""):
    from urllib.parse import urlencode

    from django.urls import reverse

    query = {"edit": "1"} if editing else {}
    if nav_query or editing:
        query["g"] = nav_query
    if version and version != "original":
        query["v"] = version
    url = reverse("photo_detail", args=[photo.pk])
    return f"{url}?{urlencode(query)}" if query else url


def _corners(photo, user):
    if not (user and user.is_authenticated and user.is_catalog_admin):
        return None
    from catalog.services import corner_views

    return corner_views.summary(photo)


def _neighbour_urls(photo, user, nav_query, editing=False):
    """prev/next photo in the gallery's order, their URLs carrying the filters, and the
    query string (`nav`) the other links of the page carry too. When `editing`, moving to
    another photo keeps the editing view (photo-view-edit-redesign.md, 1.1)."""
    from urllib.parse import urlencode

    from django.urls import reverse

    from catalog.services import gallery

    # One walk gives prev/next and the desktop strip (docs/spec/desktop-layout.md, 2.2).
    around = gallery.strip(photo, nav_query, user)
    previous = around.before[-1] if around.before else None
    following = around.after[0] if around.after else None
    nav = urlencode({"g": nav_query})

    mode = "edit=1&" if editing else ""

    def url(pk):
        return f"{reverse('photo_detail', args=[pk])}?{mode}{nav}" if pk else ""

    # The 1600 px image of both, prefetched by app.js to show them at once (fix-image-cache).
    from catalog.services import vetoes

    key = vetoes.image_key(user)
    strip_pks = [*around.before, photo.pk, *around.after]
    rows = {
        pk: (version, color, width, height)
        for pk, version, color, width, height in Photo.objects.filter(pk__in=strip_pks).values_list(
            "pk", "image_version", "ph_color", "width", "height"
        )
    }
    versions = {pk: row[0] for pk, row in rows.items()}
    # The version the user sees instead of the original, as in the gallery
    # (photo-page-preferred-version.md): the same URLs the photo page then uses.
    preferred = gallery.preferred_versions(strip_pks, user)

    def image(pk, size):
        kind, stem, engine = preferred.get(pk, ("", "", ""))
        if kind == "color":
            return f"{reverse('color_image', args=[pk, size])}?v={stem}{key}&engine={engine}"
        if kind == "restored":
            return f"{reverse('restored_image', args=[pk, size])}?v={stem}{key}"
        return f"{reverse('photo_image', args=[pk, size])}?v={versions[pk]}{key}"

    prefetch = [image(pk, "1600") for pk in (previous, following) if pk in versions]
    strip = [
        {
            "pk": pk,
            "url": url(pk),
            "thumb": image(pk, "400"),
            "current": pk == photo.pk,
            # Placeholder colour and size: the strip keeps its place while it loads.
            "color": rows[pk][1],
            "width": rows[pk][2],
            "height": rows[pk][3],
        }
        for pk in strip_pks
        if pk in versions
    ]
    return {
        "photo_strip": strip if len(strip) > 1 else [],
        "photo_number": around.number,
        "photo_total": around.total,
        "prefetch_urls": " ".join(prefetch),
        "prev_photo": previous,
        "next_photo": following,
        "prev_url": url(previous),
        "next_url": url(following),
        "nav": nav,
        "nav_query": nav_query,
        # Back to the gallery with its filters, never the navigation-only ones (home.md).
        "gallery_query": gallery.gallery_filters(nav_query),
        # …opened around this photo (?focus=, docs/spec/screens.md «Volver desde una foto»).
        "gallery_back_url": _gallery_back_url(gallery.gallery_filters(nav_query), photo.pk),
    }


def _gallery_back_url(filters, pk):
    from django.urls import reverse

    return f"{reverse('gallery')}?{f'{filters}&' if filters else ''}focus={pk}"


def photo_is_complete(photo, has_open_proposals, open_questions):
    """Nothing left to do (spec 5.5, view mode): cataloged (every face with an accepted
    person and the event), with date and location, and nothing open (proposals, questions)."""
    return (
        photo.status == Photo.Status.CATALOGED
        and photo.date_value is not None
        and photo.location_id is not None
        and not has_open_proposals
        and not open_questions
    )


def missing_items(photo, has_open_proposals, open_questions):
    """What keeps the photo from being complete, in the order the chip names it
    (photo-view-edit-redesign.md, 2.1)."""
    items = []
    unknown = photo.faces.filter(
        status=Face.Status.ACTIVE, person__isnull=True, ignored=False
    ).count()
    if unknown:
        items.append(
            ngettext("%(n)s cara sin identificar", "%(n)s caras sin identificar", unknown)
            % {"n": unknown}
        )
    if not photo.events.exists():
        items.append(_("falta el evento"))
    if photo.date_value is None:
        items.append(_("falta la fecha"))
    if photo.location_id is None:
        items.append(_("falta el lugar"))
    if open_questions:
        items.append(
            ngettext("%(n)s pregunta abierta", "%(n)s preguntas abiertas", open_questions)
            % {"n": open_questions}
        )
    if has_open_proposals:
        items.append(_("propuestas por votar"))
    if not items and photo.status != Photo.Status.CATALOGED:
        items.append(_("por catalogar"))  # nothing specific, yet not catalogued
    return items


def missing_summary(photo, has_open_proposals, open_questions):
    """At most two of the missing items joined with «y», «…» when there are more; "" when
    the photo is complete."""
    items = missing_items(photo, has_open_proposals, open_questions)
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    text = _("%(first)s y %(second)s") % {"first": items[0], "second": items[1]}
    return f"{text}…" if len(items) > 2 else text


def next_uncataloged(after=None):
    base = Photo.objects.visible().exclude(status=Photo.Status.CATALOGED).order_by("pk")
    if after is not None:
        photo = base.filter(pk__gt=after).first()
        if photo:
            return photo
    return base.first()


# ---------------------------------------------------------------------------
# Gallery: sections by year and filter chips
# ---------------------------------------------------------------------------


def suggestion_faces(suggestions, user):
    """The face each identity suggestion shows: the one that matched best, else the person's
    main photo, else none (an initial). Never a face `user` may not see (vetoes)."""
    if not suggestions:
        return
    avatars = person_avatars({s.person.pk for s in suggestions})
    hidden = vetoes.hidden_among(user, {s.face_id for s in suggestions} | set(avatars.values()))
    for suggestion in suggestions:
        if suggestion.face_id in hidden:
            suggestion.face_id = None
        if not suggestion.face_id:
            avatar = avatars.get(suggestion.person.pk)
            suggestion.face_id = avatar if avatar not in hidden else None


def person_avatars(person_ids):
    """{person_id: face_id} with the main photo of each person."""
    from catalog.services.avatars import avatar_faces

    return avatar_faces(person_ids)


def person_nicknames(person_ids):
    """{person_id: [nickname, ...]} of the given people."""
    from catalog.models import PersonNickname

    result = {}
    rows = PersonNickname.objects.filter(person_id__in=person_ids).values_list("person_id", "text")
    for person_id, text in rows:
        result.setdefault(person_id, []).append(text)
    return result


def proposal_activity(proposals, params, viewer):
    """Context for a filterable, paginated list of proposals (audit screen)."""
    from django.core.paginator import Paginator

    from catalog.models import Proposal

    proposals = with_tally(proposals, viewer).select_related("photo")
    status, kind = params.get("status", ""), params.get("kind", "")
    if status in Proposal.Status.values:
        proposals = proposals.filter(status=status)
    if kind in Proposal.Kind.values:
        proposals = proposals.filter(kind=kind)
    page = Paginator(proposals.order_by("-created_at"), 30).get_page(params.get("page"))
    return {
        "page": page,
        "params": params,
        "statuses": Proposal.Status.choices,
        "kinds": Proposal.Kind.choices,
        "selected_status": Proposal.Status(status).label
        if status in Proposal.Status.values
        else None,
        "selected_kind": Proposal.Kind(kind).label if kind in Proposal.Kind.values else None,
    }


def family_milestone(percent):
    """The collective goal: a message at 25, 50, 75 and 100 % of the album catalogued."""

    if percent >= 100:
        return _("¡La familia ha catalogado todo el álbum!")
    if percent >= 75:
        return _("¡Ya tenéis tres cuartas partes del álbum catalogadas!")
    if percent >= 50:
        return _("¡La familia ha catalogado la mitad del álbum!")
    if percent >= 25:
        return _("¡Un cuarto del álbum ya está catalogado!")
    return ""


def people_json(exclude=None, user=None):
    """Active people for the name autocomplete. Names can repeat, so choosing one sends its
    `id`; `name` is what a typed name is matched against (voting.resolve_person); `shown`,
    `nicknames` and `photos` are for display, search and telling namesakes apart. Avatars
    are face crops behind the login."""
    from django.db.models import Count, Q

    from catalog.models import Face, Person

    people = list(
        vetoes.hide(Person.objects.active(), user)
        .exclude(pk=exclude)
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
        .order_by("display_name")
        .only("pk", "display_name", "honorific", "is_pet", "sex", "sex_source")
    )
    ids = [person.pk for person in people]
    avatars = person_avatars(ids)
    nicknames = person_nicknames(ids)
    return [
        {
            "id": person.pk,
            "name": person.display_name,
            "shown": person.shown_name,
            "pet": person.is_pet,
            "sex": person.known_sex,  # the role picker shows «Madre», «Tía»… for them
            "photos": person.photo_count,
            "nicknames": nicknames.get(person.pk, []),
            "avatar": face_url(avatars.get(person.pk)),
        }
        for person in people
    ]


def role_choices(roles):
    """(role, generic, female, male) for the role picker: it keeps the generic label and
    shows the gendered form once the person chosen has a sex (family-tree.md)."""
    from catalog.services import kinship

    return [
        (
            role,
            kinship.role_label(role),
            kinship.role_label(role, "female"),
            kinship.role_label(role, "male"),
        )
        for role in roles
    ]


def person_sheet_context(person, user=None):
    """Nicknames and relationships shown in the person sheet (without persons `user`
    vetoed)."""

    from catalog.services import kinship

    relations = kinship.relations_for(person, hidden=vetoes.vetoed_ids(user))
    avatars = person_avatars([relation.person.pk for relation in relations])
    for relation in relations:
        relation.avatar_id = avatars.get(relation.person.pk)
    family = [r for r in relations if r.tree == kinship.FAMILY]
    social = [r for r in relations if r.tree == kinship.SOCIAL]
    return {
        "nicknames": list(person.nicknames.all()),
        "relation_count": len(relations),
        "family_relations": family,
        "social_relations": social,
        "relation_groups": [(_("Familia"), family), (_("Relaciones"), social)],
        # A pet only has owners; a person can have pets but is nobody's pet (spec 5.16).
        "family_roles": [] if person.is_pet else role_choices(kinship.FAMILY_ROLES),
        "social_roles": role_choices(["owner"])
        if person.is_pet
        else role_choices([role for role in kinship.SOCIAL_ROLES if role != "owner"]),
    }


# ---------------------------------------------------------------------------
# Colour version of a photo (docs/spec/colorize.md, 4.1)
# ---------------------------------------------------------------------------


def color_variants(photo):
    """The colour versions of `photo`, one per style, the newest first."""
    from catalog.models import PhotoVariant

    return list(
        PhotoVariant.objects.filter(photo=photo, kind=PhotoVariant.Kind.COLORIZED).order_by(
            "-created_at", "-pk"
        )
    )


def color_variant(photo, engine=None):
    """The colorized variant shown for `photo`: the one of `engine` if it has one
    (?engine=, docs/spec/colorize-engines.md, «Comparar estilos»), else the newest, so
    whoever has just made one (with any engine) sees it."""
    variants = color_variants(photo)
    chosen = next((v for v in variants if engine and v.engine == engine), None)
    return chosen or (variants[0] if variants else None)


def variant_stem(variant):
    # The image key too: correcting the eyes changes the image, not the date.
    key = (variant.image_key or "").rsplit("/", 1)[-1][:8]
    return f"c{variant.pk}-{int(variant.created_at.timestamp())}-{key}"


def image_version(photo, user, variant=None):
    """Current ``?v=`` of the image of a photo (or of its variant) as seen by `user`:
    changes when the image changes or the user's vetoes do (catalog/http.py)."""
    from catalog.services import vetoes

    stem = str(photo.image_version) if variant is None else variant_stem(variant)
    return f"{stem}{vetoes.image_key(user)}"


def stage_urls(photo, user, variant=None):
    """URLs of the image shown on the photo page, by size: the original or its variant."""
    from django.urls import reverse

    version = image_version(photo, user, variant)
    if variant is None:
        name = "photo_image"
    else:
        name = "restored_image" if variant.kind == "restored" else "color_image"
        if variant.kind == "colorized":
            version += f"&engine={variant.engine}"
    return {
        size: f"{reverse(name, args=[photo.pk, size])}?v={version}"
        for size in ("400", "800", "1600", "full")
    }


def colorize_context(photo, user, color_view=False, in_view=False, engine=None):
    """Everything the colorize box of the photo page needs (docs/spec/colorize.md, 4.1).

    `in_view`: the box is in the information panel of the immersive view, whose top bar
    has the «Original / Color» switch; its requests say so (`in=view`) to keep it out.
    """
    from urllib.parse import urlencode

    from catalog.models import ColorizeJob
    from catalog.services import colorize_engines, colorize_jobs
    from scanner.services import colorize

    is_admin = bool(user and user.is_authenticated and user.is_catalog_admin)
    variants = color_variants(photo)
    variant = color_variant(photo, engine)
    job, position, failed = _job_state(
        photo, (ColorizeJob.Operation.COLORIZE,), exclude_engines=(colorize_jobs.GEMINI_ENGINE,)
    )
    styles = colorize_engines.choices(user) if colorize_jobs.is_monochrome(photo) else []
    # Google's AI (docs/spec/ai-editing-gemini.md): one more style, administrators only.
    from catalog.services import ai_edit_jobs

    paid = (
        ai_edit_sheet(photo, "colorize")
        if colorize_jobs.is_monochrome(photo) and ai_edit_jobs.can_use(user)
        else None
    )
    if paid:
        styles = [*styles, paid["style"]]
    paid_job = ai_edit_jobs.active(photo, ColorizeJob.Operation.COLORIZE)
    engines = [style["name"] for style in styles]
    made = {v.engine for v in variants}
    restored = colorize_jobs.restored_variant(photo)
    guided = next(
        (v for v in variants if getattr(colorize.ENGINES.get(v.engine), "hints", False)), None
    )
    options = (variant.options or {}) if variant else {}
    return {
        # Several styles (docs/spec/colorize-engines.md): every colour version, the styles
        # offered with their time, those the photo does not have yet, and the hints of
        # the «Guiado» version to start from when making it again.
        "variants": variants,
        "styles": styles,
        "missing_styles": [style for style in styles if style["name"] not in made],
        "chosen_engine": variant.engine if variant else (engines[0] if engines else ""),
        "hints": (guided.options or {}).get("hints", []) if guided else [],
        "retouch": {"clean": options.get("clean", True), "skin": options.get("skin", True)},
        "hint_palette": HINT_PALETTE(),
        # «Usar la versión restaurada» (docs/spec/restore.md) and the stale notice.
        "restored": restored,
        "from_older_restoration": variant is not None
        and colorize_jobs.from_older_restoration(variant, restored),
        "from_restored": variant is not None and bool((variant.options or {}).get("restored_at")),
        "variant": variant,
        "job": job,
        "position": position,
        "failed": failed,
        "engines": colorize.engine_choices(engines),
        "engine_label": colorize.engine_label(variant.engine) if variant else "",
        "paid": paid,
        "paid_job": paid_job,
        "paid_admin": is_admin,
        "is_paid": variant is not None and variant.engine == ai_edit_jobs.ENGINE,
        "paid_facts": paid_facts(variant) if variant is not None else [],
        **external_context(variant),
        "can_generate": is_admin and bool(engines) and job is None and paid_job is None,
        "can_cancel": is_admin and job is not None and colorize_jobs.can_cancel(user, job),
        "can_delete": is_admin
        and variant is not None
        and colorize_jobs.can_delete_variant(user, variant),
        "color_view": color_view and variant is not None,
        # Eye colour (docs/spec/eye-color.md): whose eyes were set and the engine's image.
        **(eye_context(variant, user) if is_admin else {}),
        "visible": bool(variant or job or engines or paid_job),
        "in_view": in_view,
        # Query string of the box's own requests: what it shows (colour, immersive view).
        "params": urlencode(
            [("v", "color")] * bool(color_view and variant)
            + ([("engine", variant.engine)] if color_view and variant and len(variants) > 1 else [])
            + [("in", "view")] * bool(in_view)
        ),
    }


def eye_context(variant, user):
    """«Ojos ajustados: Mamá, Aly» and «Ver sin ajustar» of a coloured version."""
    from django.urls import reverse

    from catalog.services import eye_colors

    if variant is None:
        return {"eye_names": [], "eye_raw": None}
    raw = None
    if variant.raw_key:
        raw = {
            size: f"{reverse('eye_raw_image', args=[variant.pk, size])}?v={variant.raw_key[-16:-4]}"
            for size in ("400", "800", "1600", "full")
        }
    return {"eye_names": eye_colors.corrected_names(variant), "eye_raw": raw}


def _job_state(photo, operations, exclude_engines=()):
    """(active job, its place in the queue, error of the latest one if it failed)."""
    from catalog.models import ColorizeJob

    jobs = ColorizeJob.objects.filter(photo=photo, operation__in=operations)
    queue = ColorizeJob.objects.filter(status=ColorizeJob.Status.QUEUED, operation__in=operations)
    if exclude_engines:
        jobs = jobs.exclude(engine__in=exclude_engines)
        queue = queue.exclude(engine__in=exclude_engines)
    job = jobs.filter(status__in=ColorizeJob.ACTIVE_STATUSES).order_by("-created_at").first()
    position = None
    if job is not None and job.status == ColorizeJob.Status.QUEUED:
        ahead = queue.filter(
            Q(created_at__lt=job.created_at) | Q(created_at=job.created_at, pk__lt=job.pk)
        )
        position = ahead.count() + 1
    latest = jobs.order_by("-created_at", "-pk").first()
    failed = (
        latest.error
        if latest is not None and latest.status == ColorizeJob.Status.FAILED and not job
        else ""
    )
    return job, position, failed


def HINT_PALETTE():  # noqa: N802 - a constant, translated when asked for
    """Colours offered for a hint of the «Guiado» style (colorize-engines.md)."""
    return [
        ("#c62828", _("Rojo")),
        ("#ef6c00", _("Naranja")),
        ("#f9d71c", _("Amarillo")),
        ("#2e7d32", _("Verde")),
        ("#1565c0", _("Azul")),
        ("#6a1b9a", _("Morado")),
        ("#ec407a", _("Rosa")),
        ("#6d4c41", _("Marrón")),
        ("#111111", _("Negro")),
        ("#f5f5f5", _("Blanco")),
        ("#8a8a8a", _("Gris")),
        ("#f1c8a8", _("Piel clara")),
        ("#d19a72", _("Piel media")),
        ("#8d5a3b", _("Piel oscura")),
    ]


def DUST_STRENGTHS():  # noqa: N802 - a constant, translated when asked for
    return [("low", _("Baja")), ("medium", _("Media")), ("high", _("Alta"))]


def DETAIL_STRENGTHS():  # noqa: N802 - a constant, translated when asked for
    """«Detalle y grano» of the AI mode (docs/spec/restore-ai.md)."""
    return [("no", _("No")), ("low", _("Baja")), ("medium", _("Media")), ("high", _("Alta"))]


def restore_ai_steps(options):
    """The steps an AI restoration applied, in one line, for the panel."""
    from catalog.services.restore_ai_steps import LABELS

    options = options or {}
    done = options.get("steps") or []
    strengths = dict(DETAIL_STRENGTHS())
    steps = []
    if "damage" in done:
        steps.append(str(LABELS["damage"]).lower())
    if "color" in done or "contrast" in done:
        steps.append(_("color y contraste"))
    if "detail" in done:
        steps.append(
            _("detalle y grano (intensidad %(strength)s)")
            % {"strength": str(strengths.get(options.get("detail"), "")).lower()}
        )
    if "faces" in done:
        count = options.get("faces_restored", 0)
        steps.append(
            ngettext("%(count)s cara reconstruida", "%(count)s caras reconstruidas", count)
            % {"count": count}
        )
    return (" · ".join(steps) or _("ninguno")).capitalize()


def restore_options(options):
    """The steps a restoration applied, in one line, for the panel (docs/spec/restore.md)."""
    from scanner.services import restore

    if (options or {}).get("mode") == "ai":
        return restore_ai_steps(options)
    if (options or {}).get("mode") == "gemini":  # docs/spec/ai-editing-gemini.md
        return _("Restaurada con IA de Google")
    if (options or {}).get("mode") == "external":  # docs/spec/external-versions.md
        return _("Editada fuera con IA")
    options = restore.options_from(options or {})
    strengths = {"low": _("baja"), "medium": _("media"), "high": _("alta")}
    steps = []
    if options["dust"]:
        steps.append(
            _("polvo y motas (intensidad %(strength)s)")
            % {"strength": strengths[options["dust_strength"]]}
        )
    for key, label in (
        ("scratches", _("arañazos")),
        ("color", _("color")),
        ("contrast", _("contraste")),
        ("grain", _("grano")),
        ("sharpen", _("nitidez")),
    ):
        if options[key]:
            steps.append(label)
    return (" · ".join(steps) or _("ninguno")).capitalize()


def restore_context(photo, user, restored_view=False, in_view=False):
    """Everything the restore box and the restored panel need (docs/spec/restore.md)."""
    from urllib.parse import urlencode

    from catalog.models import ColorizeJob
    from catalog.services import colorize_jobs, restore_ai_jobs, restore_ai_steps
    from scanner.services import restore

    variant = colorize_jobs.restored_variant(photo)
    job, position, failed = _job_state(
        photo, (ColorizeJob.Operation.RESTORE,), exclude_engines=colorize_jobs.OWN_TURNS
    )
    ai_job = restore_ai_jobs.active(photo)
    from catalog.services import ai_edit_jobs

    paid_job = ai_edit_jobs.active(photo, ColorizeJob.Operation.RESTORE)
    is_admin = bool(user and user.is_authenticated and user.is_catalog_admin)
    ai_offered = restore_ai_steps.offered() if is_admin else []
    ai_options = (variant.options or {}) if variant is not None and variant.engine == "ai" else {}
    color_photo = not colorize_jobs.is_monochrome(photo)
    return {
        "variant": variant,
        "job": job,
        "position": position,
        "failed": failed,
        "color_photo": color_photo,
        "options": restore.options_from((variant.options if variant else None) or {}),
        "steps": restore_options(variant.options) if variant else "",
        "strengths": DUST_STRENGTHS(),
        # Restoring, colorizing and their deletions are administrators' work.
        "can_generate": is_admin and job is None and ai_job is None and paid_job is None,
        "can_cancel": is_admin and job is not None and colorize_jobs.can_cancel(user, job),
        # Restoring with AI (docs/spec/restore-ai.md): administrators, if a step is offered.
        "ai_job": ai_job,
        "ai_admin": is_admin,
        "is_ai": variant is not None and variant.engine == "ai",
        "faces_rebuilt": bool(variant is not None and ai_options.get("faces_restored")),
        "fidelity": ai_options.get("fidelity") if "faces" in ai_options.get("steps", []) else None,
        "ai": _restore_ai_sheet(photo, ai_offered) if ai_offered else None,
        # Google's AI (docs/spec/ai-editing-gemini.md).
        "paid": ai_edit_sheet(photo, "restore") if ai_edit_jobs.can_use(user) else None,
        "paid_job": paid_job,
        "is_paid": variant is not None and variant.engine == ai_edit_jobs.ENGINE,
        "paid_facts": paid_facts(variant) if variant is not None else [],
        **external_context(variant),
        "can_delete": is_admin
        and variant is not None
        and colorize_jobs.can_delete_variant(user, variant),
        "restored_view": restored_view and variant is not None,
        "in_view": in_view,
        "params": urlencode(
            [("v", "restored")] * bool(restored_view and variant) + [("in", "view")] * bool(in_view)
        ),
    }


def ai_edit_sheet(photo, kind):
    """What the «IA de Google» part of a sheet needs: the qualities with their prices
    (tonight and now), whether «now» can be asked and why not, and for colorizing the
    style card (docs/spec/ai-editing-gemini.md, «Interfaz»)."""
    from catalog.services import ai_edit_jobs, colorize_jobs

    row = ai_edit_jobs.status()
    monochrome = colorize_jobs.is_monochrome(photo)
    operations = ["restore", "restore_colorize"] if kind == "restore" else ["colorize"]
    qualities = []
    for quality, label in ai_edit_jobs.qualities(row):
        prices = {
            operation: {
                "night": ai_edit_jobs.money(ai_edit_jobs.price(quality, operation, True, row)),
                "now": ai_edit_jobs.money(ai_edit_jobs.price(quality, operation, False, row)),
                "now_value": ai_edit_jobs.price(quality, operation, False, row),
            }
            for operation in operations
        }
        qualities.append({"value": quality, "label": label, "prices": prices})
    first = qualities[0]["prices"][operations[0]]
    now = ai_edit_jobs.now_state(ai_edit_jobs.NORMAL, operations[0], row)
    sheet = {
        "kind": kind,
        "monochrome": monochrome,
        "qualities": qualities,
        "night_text": first["night"],
        "now_text": first["now"],
        "now": now,
        "left": ai_budget_left(),
        "paused": ai_edit_jobs.paused(row)[0],
    }
    if kind == "colorize":
        sheet["style"] = {
            "name": ai_edit_jobs.ENGINE,
            "label": _("IA de Google"),
            "estimate": _("%(night)s de noche · %(now)s ahora")
            % {"night": first["night"], "now": first["now"]},
            "warning": "",
            "heavy": False,
            "hints": False,
            "paid": True,
            "seconds": None,
        }
    return sheet


def ai_edit_sheet_for_batch(kind):
    """The quality choice of a batch with Google's AI: the prices of tonight only."""
    from catalog.services import ai_edit_jobs

    row = ai_edit_jobs.status()
    operation = "restore" if kind == "restore" else "colorize"
    return [
        {
            "value": quality,
            "label": label,
            "night": ai_edit_jobs.money(ai_edit_jobs.price(quality, operation, True, row)),
        }
        for quality, label in ai_edit_jobs.qualities(row)
    ]


def external_context(variant):
    """A version made outside PhotoTag (docs/spec/external-versions.md): its notice and
    facts for the panel."""
    from catalog.services import external_versions

    external = variant is not None and variant.engine == external_versions.ENGINE
    return {
        "is_external": external,
        "external_notice": external_versions.notice(variant) if external else "",
        "external_facts": external_versions.facts(variant) if external else [],
    }


def ai_budget_left():
    from catalog.services import ai_budget

    return ai_budget.remaining()


def paid_facts(variant):
    """[(icon, label, value)] of a version made with Google's AI, for its panel."""
    from catalog.services import ai_edit_jobs

    if variant is None or variant.engine != ai_edit_jobs.ENGINE:
        return []
    options = variant.options or {}
    quality = dict(ai_edit_jobs.qualities()).get(options.get("quality"), options.get("quality"))
    rows = [
        ("wand_stars", _("Modelo"), f"{options.get('model', '')} · {quality or ''}".strip(" ·"))
    ]
    if options.get("hint"):
        rows.append(("palette", _("Pista"), options["hint"]))
    if options.get("cost") is not None:
        rows.append(("sell", _("Coste"), ai_edit_jobs.money(float(options["cost"]))))
    return rows


def _restore_ai_sheet(photo, offered):
    """The AI part of the restore sheet: the steps offered and the estimate of «ahora»."""
    from catalog.models import Face
    from catalog.services import restore_ai_steps
    from scanner.services import restore_ai

    faces = Face.objects.filter(
        photo=photo, status=Face.Status.ACTIVE, h__gte=settings.RESTORE_AI_FACE_MIN_PX
    ).count()
    return {
        "offered": offered,
        "options": restore_ai.options_from({}, offered),
        "details": DETAIL_STRENGTHS(),
        "estimate": restore_ai_steps.estimate(offered, faces),
        "unavailable": restore_ai_steps.unavailable(),
    }


DISPLAYS = ("original", "restored", "color")
# A version whose shape differs more than this from the photo's would misplace the boxes.
ASPECT_TOLERANCE = 0.01
_aspect_fits = {}  # (image_key, width, height) → bool: logged once per variant


def variant_fits(photo, variant):
    """Whether `variant` keeps the photo's geometry (its aspect ratio within 1 %), so the
    face boxes, in percentages, land on the faces. An image that cannot be read now (the
    archive away) is given the benefit of the doubt and checked again next time."""
    import logging

    from PIL import Image

    from catalog.services import variant_storage

    if not photo.width or not photo.height:
        return True
    cache_key = (variant.image_key, photo.width, photo.height)
    if cache_key in _aspect_fits:
        return _aspect_fits[cache_key]
    try:
        with Image.open(variant_storage.path(variant.image_key)) as image:
            width, height = image.size
    except (OSError, ValueError):
        return True
    expected = photo.width / photo.height
    fits = bool(height) and abs(width / height - expected) / expected <= ASPECT_TOLERANCE
    if not fits:
        logging.getLogger(__name__).warning(
            "event=variant_aspect_mismatch photo=%s variant=%s size=%sx%s photo_size=%sx%s",
            photo.pk,
            variant.pk,
            width,
            height,
            photo.width,
            photo.height,
        )
    _aspect_fits[cache_key] = fits
    return fits


def default_display(photo, user, colorize, restore):
    """The image the photo page shows first (photo-page-preferred-version.md): the same
    version the gallery shows to `user`, colour over restored, if it keeps the photo's
    geometry; else the original."""
    colour, restored = colorize["variant"], restore["variant"]
    if getattr(user, "gallery_colorized", False) and colour and variant_fits(photo, colour):
        return "color"
    if getattr(user, "gallery_restored", False) and restored and variant_fits(photo, restored):
        return "restored"
    return "original"


def versions(photo, colorize, restore, shown=None):
    """The versions of the photo for the switch (docs/spec/restore.md): «Original ·
    Restaurada · Color», only those that exist; and the one shown (`shown`, the displayed
    image, if it exists; else the version view's)."""
    from django.urls import reverse

    url = reverse("photo_detail", args=[photo.pk])
    rows = [{"key": "original", "label": _("Original"), "icon": "image", "url": url}]
    if restore["variant"]:
        rows.append(
            {
                "key": "restored",
                "label": _("Restaurada"),
                "icon": "healing",
                "url": f"{url}?v=restored",
            }
        )
    if colorize["variant"]:
        color_url = f"{url}?v=color"
        if len(colorize["variants"]) > 1:
            color_url += f"&engine={colorize['variant'].engine}"
        rows.append({"key": "color", "label": _("Color"), "icon": "palette", "url": color_url})
    keys = [row["key"] for row in rows]
    if shown not in keys:
        shown = (
            "color"
            if colorize["color_view"]
            else "restored"
            if restore["restored_view"]
            else "original"
        )
    for index, row in enumerate(rows):
        row["index"] = index
    active = next(row["index"] for row in rows if row["key"] == shown)
    return {"rows": rows, "shown": shown, "active": active, "count": len(rows)}


def version_choices(photo, versions, colorize, stages):
    """Rows of «¿Qué versión quieres compartir/descargar?» (photo-view-edit-redesign.md 3.1):
    the version shown first (preselected), then colour, restored and original, each with its
    thumbnail, its download and its share URLs. `stages`: {key: stage_urls} of each one."""
    from django.urls import reverse

    engine = f"&engine={colorize['variant'].engine}" if colorize["variant"] else ""
    share = f"{reverse('download_photos')}?ids={photo.pk}"
    texts = {
        "color": (_("Coloreada"), _("La que se ve por defecto")),
        "restored": (_("Restaurada"), _("Sin arañazos ni motas")),
        "original": (_("Original"), _("Tal como se escaneó")),
    }
    downloads = {
        "original": reverse("photo_download", args=[photo.pk]),
        "restored": reverse("restored_download", args=[photo.pk]),
        "color": f"{reverse('color_download', args=[photo.pk])}?{engine[1:]}",
    }
    keys = [row["key"] for row in versions["rows"]]
    order = sorted(
        keys,
        key=lambda key: (key != versions["shown"], ["color", "restored", "original"].index(key)),
    )
    return [
        {
            "key": key,
            "label": texts[key][0],
            "hint": texts[key][1],
            "thumb": stages[key]["400"],
            "download": downloads[key],
            "share": share
            if key == "original"
            else f"{share}&variant={key}{engine if key == 'color' else ''}",
            "selected": key == versions["shown"],
        }
        for key in order
        if stages.get(key)
    ]


def birthdays(user, today=None, upcoming=True):
    """Inicio (docs/spec/life-dates.md): today's birthdays (face, age, a few photos and the
    birthday video) and the next days' ones. Never persons `user` vetoed; those who are gone
    and pets only with the user's notification preferences."""
    from django.conf import settings
    from django.utils import timezone

    from catalog.services import life_dates
    from notifications.models import NotificationSettings
    from videos.services import birthdays as birthday_videos

    today = today or timezone.localdate()
    prefs = NotificationSettings.for_user(user)
    filters = {
        "deceased": prefs.birthdays_deceased,
        "pets": prefs.birthdays_pets,
        "exclude": set(vetoes.vetoed_ids(user)),
    }
    people = life_dates.birthdays_on(today, **filters)
    avatars = person_avatars([p.pk for p in people])
    rows = []
    for person in people:
        photos = (
            Photo.objects.visible()
            .filter(faces__person=person, faces__status=Face.Status.ACTIVE)
            .distinct()
            .order_by("-date_value", "-pk")[:3]
        )
        rows.append(
            {
                "person": person,
                "age": life_dates.age_on(person, today),
                "gone": bool(person.death_date),
                "avatar_id": avatars.get(person.pk),
                "photos": list(photos),
                "video": birthday_videos.video_for(person, today),
            }
        )
    if not upcoming:  # Inicio only shows today's (docs/spec/home.md)
        return {"today": rows, "upcoming": []}
    upcoming = life_dates.upcoming_birthdays(today, settings.BIRTHDAY_UPCOMING_DAYS, **filters)
    return {"today": rows, "upcoming": upcoming}


# ---------------------------------------------------------------------------
# Person page on desktop (docs/spec/desktop-layout.md, 3.2)
# ---------------------------------------------------------------------------

OFTEN_WITH_LIMIT = 8
SIDE_FAMILY_ROLES = ("parent", "sibling", "partner", "child")


def often_with(person, user, limit=OFTEN_WITH_LIMIT):
    """The people who appear most often in the same photos as `person`, with the number
    of photos they share: [(person, photos, avatar_id)], without anyone `user` vetoed."""
    from catalog.models import Person

    shared = (
        Face.objects.filter(
            status=Face.Status.ACTIVE,
            person__isnull=False,
            photo__in=Photo.objects.visible().filter(
                faces__person=person, faces__status=Face.Status.ACTIVE
            ),
        )
        .exclude(person=person)
        .exclude(person__in=vetoes.vetoed_ids(user))
        .values("person")
        .annotate(photos=Count("photo", distinct=True))
        .order_by("-photos", "person")[: limit * 2]
    )
    counts = {row["person"]: row["photos"] for row in shared}
    persons = Person.objects.filter(is_provisional=False, merged_into__isnull=True).in_bulk(counts)
    ranked = [pk for pk in counts if pk in persons][:limit]
    avatars = person_avatars(ranked)
    return [(persons[pk], counts[pk], avatars.get(pk)) for pk in ranked]


def side_family(family_relations):
    """Parents, siblings, partners and children, in that order (no deduced cousins…)."""
    order = {role: i for i, role in enumerate(SIDE_FAMILY_ROLES)}
    rows = [r for r in family_relations if r.role in order]
    return sorted(rows, key=lambda r: (order[r.role], r.person.shown_name))


def sex_label(person):
    """The known sex as shown on the person page: «Masculino»/«Femenino», or
    «Macho»/«Hembra» for a pet. Empty when unknown (an AI guess does not count)."""
    if person.is_pet:
        labels = {"female": _("Hembra"), "male": _("Macho")}
    else:
        labels = {"female": _("Femenino"), "male": _("Masculino")}
    return labels.get(person.known_sex, "")


def kinship_to_viewer(family_relations, user):
    """«Tío», «Abuela»…: what `person` is to `user`, read from the relation `user`'s
    person has in `person`'s family (its inverse role). Empty if none."""
    from catalog.services import kinship

    mine = getattr(getattr(user, "person", None), "pk", None)  # no person: no attribute
    if not mine:
        return ""
    for relation in family_relations:
        if relation.person.pk == mine:
            try:
                role = kinship.inverse_role(relation.role)
                # `person` is the other here, and the viewer's person the subject.
                sex = kinship.label_sex(role, relation.subject_sex, relation.person.known_sex)
                return kinship.role_label(role, sex)
            except KeyError:
                return ""
    return ""
