"""Query helpers that shape catalog data for templates."""

from django.db.models import Count, OuterRef, Q, Subquery

from catalog.models import Face, Photo, Proposal, Vote
from catalog.services import photo_events, photo_suggestions, vetoes
from catalog.services.similarity import IdentityIndex


def with_tally(proposals, user):
    return proposals.annotate(
        ups=Count("votes", filter=Q(votes__value=Vote.UP)),
        downs=Count("votes", filter=Q(votes__value=Vote.DOWN)),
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


def photo_context(photo, user, selected_face=None, nav_query=""):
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
    if room or not (photo.date_value and photo.location_id):
        scene = photo_suggestions.suggestions_for_photo(photo, photo_suggestions.SceneIndex())
        photo_suggestions.attach_references(scene)
    return {
        "photo": photo,
        "faces": faces,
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
        "location_proposals": [p for p in open_proposals if p.kind == Proposal.Kind.LOCATION],
        "event_suggestions": scene[photo_suggestions.EVENT],
        "date_suggestions": scene[photo_suggestions.DATE],
        "location_suggestions": scene[photo_suggestions.LOCATION],
        **_neighbour_urls(photo, user, nav_query),
        "has_open_proposals": bool(open_proposals),
    }


def _neighbour_urls(photo, user, nav_query):
    """prev/next photo in the gallery's order, their URLs carrying the filters, and the
    query string (`nav`) the other links of the page carry too."""
    from urllib.parse import urlencode

    from django.urls import reverse

    from catalog.services import gallery

    previous, following = gallery.neighbours(photo, nav_query, user)
    nav = urlencode({"g": nav_query})

    def url(pk):
        return f"{reverse('photo_detail', args=[pk])}?{nav}" if pk else ""

    return {
        "prev_photo": previous,
        "next_photo": following,
        "prev_url": url(previous),
        "next_url": url(following),
        "nav": nav,
        "nav_query": nav_query,
    }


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
    from django.utils.translation import gettext as _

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
    from django.urls import reverse

    from catalog.models import Face, Person

    people = list(
        vetoes.hide(Person.objects.active(), user)
        .exclude(pk=exclude)
        .annotate(
            photo_count=Count(
                "faces__photo",
                filter=Q(faces__status=Face.Status.ACTIVE, faces__photo__discarded=False),
                distinct=True,
            )
        )
        .order_by("display_name")
        .only("pk", "display_name", "honorific", "is_pet")
    )
    ids = [person.pk for person in people]
    avatars = person_avatars(ids)
    nicknames = person_nicknames(ids)
    face_url = reverse("face_image", args=[0]).replace("/0/", "/{id}/")
    return [
        {
            "id": person.pk,
            "name": person.display_name,
            "shown": person.shown_name,
            "pet": person.is_pet,
            "photos": person.photo_count,
            "nicknames": nicknames.get(person.pk, []),
            "avatar": face_url.replace("{id}", str(avatars[person.pk]))
            if person.pk in avatars
            else "",
        }
        for person in people
    ]


def person_sheet_context(person, user=None):
    """Nicknames and relationships shown in the person sheet (without persons `user`
    vetoed)."""
    from django.utils.translation import gettext as _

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
        "family_roles": []
        if person.is_pet
        else [(role, kinship.role_label(role)) for role in kinship.FAMILY_ROLES],
        "social_roles": [("owner", kinship.role_label("owner"))]
        if person.is_pet
        else [(role, kinship.role_label(role)) for role in kinship.SOCIAL_ROLES if role != "owner"],
    }


# ---------------------------------------------------------------------------
# Colour version of a photo (docs/spec/colorize.md, 4.1)
# ---------------------------------------------------------------------------


def color_variant(photo):
    """The colorized variant shown for `photo`: the newest one, so whoever has just made
    one (with any engine) sees it."""
    from catalog.models import PhotoVariant

    return (
        PhotoVariant.objects.filter(photo=photo, kind=PhotoVariant.Kind.COLORIZED)
        .order_by("-created_at", "-pk")
        .first()
    )


def stage_urls(photo, user, variant=None):
    """URLs of the image shown on the photo page, by size: the original or its variant."""
    from django.urls import reverse

    from catalog.services import vetoes

    key = vetoes.image_key(user)
    if variant is None:
        name, version = "photo_image", f"{photo.image_version}{key}"
    else:
        name = "color_image"
        version = f"c{variant.pk}-{int(variant.created_at.timestamp())}{key}"
    return {
        size: f"{reverse(name, args=[photo.pk, size])}?v={version}"
        for size in ("400", "1600", "full")
    }


def colorize_context(photo, user, color_view=False, in_view=False):
    """Everything the colorize box of the photo page needs (docs/spec/colorize.md, 4.1).

    `in_view`: the box is in the information panel of the immersive view, whose top bar
    has the «Original / Color» switch; its requests say so (`in=view`) to keep it out.
    """
    from urllib.parse import urlencode

    from catalog.models import ColorizeJob
    from catalog.services import colorize_jobs
    from scanner.services import colorize

    variant = color_variant(photo)
    jobs = ColorizeJob.objects.filter(photo=photo)
    job = jobs.filter(status__in=ColorizeJob.ACTIVE_STATUSES).order_by("-created_at").first()
    position = None
    if job is not None and job.status == ColorizeJob.Status.QUEUED:
        ahead = ColorizeJob.objects.filter(status=ColorizeJob.Status.QUEUED).filter(
            Q(created_at__lt=job.created_at) | Q(created_at=job.created_at, pk__lt=job.pk)
        )
        position = ahead.count() + 1
    latest = jobs.order_by("-created_at", "-pk").first()
    failed = (
        latest.error
        if latest is not None and latest.status == ColorizeJob.Status.FAILED and not job
        else ""
    )
    engines = colorize.available_engines() if colorize_jobs.is_monochrome(photo) else []
    return {
        "variant": variant,
        "job": job,
        "position": position,
        "failed": failed,
        "engines": colorize.engine_choices(engines),
        "engine_label": colorize.engine_label(variant.engine) if variant else "",
        "can_generate": bool(engines) and job is None,
        "can_cancel": job is not None and colorize_jobs.can_cancel(user, job),
        "can_delete": variant is not None and colorize_jobs.can_delete_variant(user, variant),
        "color_view": color_view and variant is not None,
        "visible": bool(variant or job or engines),
        "in_view": in_view,
        # Query string of the box's own requests: what it shows (colour, immersive view).
        "params": urlencode(
            [("v", "color")] * bool(color_view and variant) + [("in", "view")] * bool(in_view)
        ),
    }
