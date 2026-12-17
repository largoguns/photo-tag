"""Gallery in blocks: a light skeleton of every block up front, photos loaded per block.

Like Google Photos and Immich: the page gets the list of blocks (section, count and the sum
of aspect ratios, enough to estimate each block's height), and the browser loads a block
when it gets close and frees it when it goes far, so memory stays flat with any number
of photos.
"""

from dataclasses import dataclass, field

from django.db.models import Case, Count, F, IntegerField, Q, Value, When
from django.utils.translation import gettext, ngettext
from django.utils.translation import gettext_lazy as _

from catalog.models import Face, Location, Person, Photo, PhotoVariant, Question
from catalog.services import photo_origin, voting

BLOCK_SIZE = 120
QUESTIONS_STATUS = "questions"  # «Estado» option: photos with open questions (5.17)

# «En curso», merged into «Por catalogar» (docs/spec/change-photo-status-merge.md).
LEGACY_IN_PROGRESS = "in_progress"


def selected_people(params, user=None):
    """Active people chosen in the filter (merged ones resolved), without duplicates.

    Persons `user` vetoed are ignored (docs/spec/vetoes.md).
    """
    from catalog.services import vetoes

    ids = [int(v) for v in params.getlist("person") if str(v).isdigit()]
    people = []
    for person in Person.objects.filter(pk__in=ids):
        person = person.resolved()
        if person not in people and not vetoes.is_vetoed(user, person):
            people.append(person)
    return people


def selected_event_types(params):
    """Event types chosen in the filter (?event=3&event=7), in order, without duplicates."""
    from catalog.models import EventType

    ids = []
    for value in params.getlist("event"):
        if str(value).isdigit() and int(value) not in ids:
            ids.append(int(value))
    found = EventType.objects.in_bulk(ids)
    return [found[pk] for pk in ids if pk in found]


def selected_locations(params):
    """The locations chosen in the filter (merged ones resolved to their target), in order."""
    ids = [int(v) for v in params.getlist("location") if str(v).isdigit()]
    found = Location.objects.in_bulk(ids)
    chosen = []
    for pk in ids:
        if pk in found and found[pk].resolved() not in chosen:
            chosen.append(found[pk].resolved())
    return chosen


def location_options():
    """Locations with visible photos, with how many each one has."""
    return list(
        Location.objects.filter(merged_into__isnull=True, is_provisional=False)
        .annotate(
            photo_count=Count(
                "photos", filter=Q(photos__discarded=False, photos__scan__reviewed=True)
            )
        )
        .filter(photo_count__gt=0)
        .order_by("name")
    )


# Colour modes offered by the gallery filter, in the order of docs/spec/colorize.md 4.2.
COLOR_FILTERS = [
    Photo.ColorMode.COLOR,
    Photo.ColorMode.SEPIA,
    Photo.ColorMode.GRAYSCALE,
    Photo.ColorMode.TINTED,
]


# Photos that have a colour version (docs/spec/colorize.md 4.2), last in the filter; then
# the restored ones and those to restore (docs/spec/restore.md).
COLORIZED = "colorized"
RESTORED = "restored"
TO_RESTORE = "to_restore"
# Restoring with AI (docs/spec/restore-ai.md); the queue and last night, administrators only.
RESTORED_AI = "restored_ai"
RESTORE_QUEUE = "restore_queue"
RESTORED_TONIGHT = "restored_tonight"
# Google's AI (docs/spec/ai-editing-gemini.md): only while the engine exists.
RESTORED_PAID = "restored_gemini"
COLORIZED_PAID = "colorized_gemini"
# Made outside PhotoTag (docs/spec/external-versions.md); «Para editar fuera» for admins.
RESTORED_EXTERNAL = "restored_external"
COLORIZED_EXTERNAL = "colorized_external"
TO_EDIT_OUTSIDE = "to_edit_outside"


def color_options(user=None):
    """The phone's «Modo de color» sheet: one value of the old `color` parameter, which
    `normalize` turns into `tone`, `has`, `engine` or `work`."""
    options = [(mode.value, mode.label) for mode in COLOR_FILTERS] + [
        (COLORIZED, _("Coloreadas")),
        (RESTORED, _("Restauradas")),
        (RESTORED_AI, _("Restauradas · IA en el NAS")),
    ]
    from catalog.services import ai_edit_jobs

    if ai_edit_jobs.offered():
        options += [
            (RESTORED_PAID, _("Restauradas · IA de Google")),
            (COLORIZED_PAID, _("Coloreadas · IA de Google")),
        ]
    if PhotoVariant.objects.filter(engine="external").exists():
        options += [
            (RESTORED_EXTERNAL, _("Restauradas · Hechas fuera")),
            (COLORIZED_EXTERNAL, _("Coloreadas · Hechas fuera")),
        ]
    if _is_admin(user):  # «Trabajo de edición»: administrators only
        options += [
            (TO_RESTORE, _("Para restaurar")),
            (TO_EDIT_OUTSIDE, _("Para editar fuera")),
            (RESTORE_QUEUE, _("En cola para esta noche")),
            (RESTORED_TONIGHT, _("Restauradas esta noche")),
        ]
    return options


# --- Filter parameters (docs/spec/gallery-filters-desktop-redesign.md, 4) -----------------
# Every block takes several values: OR inside a block, AND across blocks.
STATUS, HAS, ENGINE, TONE, WORK = "status", "has", "engine", "tone", "work"
# «Le falta» (what is left to catalogue): faces without a name, the event, date and place.
MISSING = "missing"
MISSING_FACES, MISSING_EVENT, MISSING_DATE, MISSING_PLACE = "faces", "event", "date", "place"
MISSING_OPTIONS = (MISSING_FACES, MISSING_EVENT, MISSING_DATE, MISSING_PLACE)
MINE = "mine"  # «Pendientes de mi voto», one more state
STATUS_OPTIONS = (Photo.Status.PENDING.value, Photo.Status.CATALOGED.value, QUESTIONS_STATUS, MINE)
STORIES, THEN_NOW = "stories", "then_now"
HAS_OPTIONS = (STORIES, THEN_NOW, COLORIZED, RESTORED)
VARIANT_KINDS = {COLORIZED: PhotoVariant.Kind.COLORIZED, RESTORED: PhotoVariant.Kind.RESTORED}
# «Hecha con»: on the NAS (any engine of ours), Google's AI, or made outside PhotoTag.
NAS, GEMINI, EXTERNAL = "ai", "gemini", "external"
ENGINES = (NAS, GEMINI, EXTERNAL)
TONES = tuple(mode.value for mode in COLOR_FILTERS)
WORK_OPTIONS = (TO_RESTORE, TO_EDIT_OUTSIDE, RESTORE_QUEUE, RESTORED_TONIGHT)
# Old single-value parameters, still sent by the phone's sheets, bookmarks and links.
LEGACY_FLAGS = {"mine": (STATUS, MINE), "stories": (HAS, STORIES), "then_now": (HAS, THEN_NOW)}
LEGACY_COLOR = {
    **{tone: ((TONE, tone),) for tone in TONES},
    COLORIZED: ((HAS, COLORIZED),),
    RESTORED: ((HAS, RESTORED),),
    RESTORED_AI: ((HAS, RESTORED), (ENGINE, NAS)),
    RESTORED_PAID: ((HAS, RESTORED), (ENGINE, GEMINI)),
    RESTORED_EXTERNAL: ((HAS, RESTORED), (ENGINE, EXTERNAL)),
    COLORIZED_PAID: ((HAS, COLORIZED), (ENGINE, GEMINI)),
    COLORIZED_EXTERNAL: ((HAS, COLORIZED), (ENGINE, EXTERNAL)),
    **{work: ((WORK, work),) for work in WORK_OPTIONS},
}
VALID = {
    STATUS: STATUS_OPTIONS,
    HAS: HAS_OPTIONS,
    ENGINE: ENGINES,
    TONE: TONES,
    WORK: WORK_OPTIONS,
    MISSING: MISSING_OPTIONS,
    "origin": photo_origin.ORIGINS,
}
# Gallery filters besides the people: any of them shows «Limpiar» / «Borrar filtros».
FILTER_PARAMS = (
    STATUS,
    HAS,
    ENGINE,
    TONE,
    WORK,
    MISSING,
    "event",
    "location",
    "decade",
    "maybe_decade",
    "origin",
    "uploader",
)


def _is_admin(user):
    return bool(getattr(user, "is_catalog_admin", False))


def _unique(values):
    found = []
    for value in values:
        if value not in found:
            found.append(value)
    return found


def _add(query, key, value):
    values = query.getlist(key)
    if value not in values:
        query.setlist(key, [*values, value])


def normalize(params, user=None):
    """The gallery's parameters in their current form: the old single-value ones
    (`mine=1`, `stories=1`, `then_now=1`, `color=…`, `status=in_progress`) turned into the
    multi-value blocks, unknown values dropped, a block with every option chosen taken as
    none, and the administrators' `work` dropped for anyone else (`user` given). The rest
    (people, position, navigation) is kept as it is. Idempotent."""
    from django.http import QueryDict

    query = QueryDict(mutable=True)
    for key, values in params.lists():
        if key != "color" and key not in LEGACY_FLAGS:
            query.setlist(key, _unique(values))
    statuses = [
        Photo.Status.PENDING.value if v == LEGACY_IN_PROGRESS else v for v in query.getlist(STATUS)
    ]
    query.setlist(STATUS, _unique(statuses))
    for flag, (key, value) in LEGACY_FLAGS.items():
        if params.get(flag):
            _add(query, key, value)
    picked = LEGACY_COLOR.get(params.get("color", ""))
    if picked:
        # The phone's «Modo de color» sheet picks one option: it replaces what it shows.
        for key in (TONE, ENGINE, WORK):
            query.pop(key, None)
        query.setlist(HAS, [v for v in query.getlist(HAS) if v not in VARIANT_KINDS])
        for key, value in picked:
            _add(query, key, value)
    for key, valid in VALID.items():
        query.setlist(key, [v for v in query.getlist(key) if v in valid])
    query.setlist(
        "uploader",
        [v for v in query.getlist("uploader") if v.isdigit() or v == photo_origin.SCANNER],
    )
    for key in ("location", "event"):
        query.setlist(key, [v for v in query.getlist(key) if v.isdigit()])
    decades = [v for v in query.getlist("decade") if v.isdigit()]
    query.setlist("decade", decades[-1:])
    if not any(v in VARIANT_KINDS for v in query.getlist(HAS)):
        query.pop(ENGINE, None)  # an engine only narrows «Coloreada» and «Restaurada»
    if user is not None and not _is_admin(user):
        query.pop(WORK, None)
    # Every option of an exhaustive block is the same as none (spec 2).
    if set(query.getlist("origin")) == set(photo_origin.ORIGINS):
        query.pop("origin")
    if (
        set(query.getlist(TONE)) == set(TONES)
        and not Photo.objects.visible().filter(color_mode=Photo.ColorMode.UNKNOWN).exists()
    ):
        query.pop(TONE)
    for key in [key for key, values in query.lists() if not values]:
        query.pop(key)
    return query


def _status_q(values, user):
    q = Q()
    states = [v for v in values if v in Photo.Status.values]
    if states:
        q |= Q(status__in=states)
    if QUESTIONS_STATUS in values:
        q |= Q(pk__in=Question.objects.filter(status=Question.Status.OPEN).values("photo_id"))
    if MINE in values:
        q |= Q(pk__in=voting.photos_pending_for_user(user).values("pk"))
    return q


def _engine_q(engines):
    q = Q()
    if NAS in engines:
        q |= ~Q(engine__in=(GEMINI, EXTERNAL))
    for engine in (GEMINI, EXTERNAL):
        if engine in engines:
            q |= Q(engine=engine)
    return q


def _has_q(values, engines=()):
    """«Tiene»: any of `values`; `engines` narrows only the colour and restored versions."""
    q = Q()
    if STORIES in values:
        q |= Q(pk__in=_story_photos())
    if THEN_NOW in values:
        q |= Q(pk__in=_then_now_photos())
    for key, kind in VARIANT_KINDS.items():
        if key in values:
            variants = PhotoVariant.objects.filter(kind=kind)
            if engines:
                variants = variants.filter(_engine_q(engines))
            q |= Q(pk__in=variants.values("photo_id"))
    return q


def _work_q(values):
    """«Trabajo de edición» (administrators)."""
    q = Q()
    if TO_RESTORE in values or TO_EDIT_OUTSIDE in values:
        # TODO: «Para restaurar» and «Para editar fuera» run the same query (duplicated).
        q |= Q(needs_restore=True) & ~Q(pk__in=_variants(PhotoVariant.Kind.RESTORED))
    if RESTORE_QUEUE in values or RESTORED_TONIGHT in values:
        from catalog.services import restore_ai_jobs

        if RESTORE_QUEUE in values:
            q |= Q(pk__in=restore_ai_jobs.queued_night().values("photo_id"))
        if RESTORED_TONIGHT in values:
            q |= Q(pk__in=restore_ai_jobs.restored_tonight().values("photo_id"))
    return q


def unnamed_faces():
    """Faces still waiting for a name: active, without a person, not marked «Sin
    identificar» and with no name proposed (a proposal waits for votes, not for a name)."""
    from catalog.models import Proposal

    proposed = Proposal.objects.filter(
        kind=Proposal.Kind.FACE_IDENTITY, status=Proposal.Status.OPEN, face__isnull=False
    ).values("face_id")
    return Face.objects.filter(
        status=Face.Status.ACTIVE, person__isnull=True, ignored=False
    ).exclude(pk__in=proposed)


def _missing_q(values):
    """«Le falta»: any of `values`."""
    from catalog.models import PhotoEvent

    q = Q()
    if MISSING_FACES in values:
        q |= Q(pk__in=unnamed_faces().values("photo_id"))
    if MISSING_EVENT in values:
        q |= ~Q(pk__in=PhotoEvent.objects.values("photo_id"))
    if MISSING_DATE in values:
        q |= Q(date_value__isnull=True)
    if MISSING_PLACE in values:
        q |= Q(location__isnull=True)
    return q


def _filtered(photos, params, user, skip=()):
    """`photos` with the filters of normalised `params`, but those of the blocks in `skip`
    (`facet_counts` counts a block's options without its own filter)."""
    people = selected_people(params, user) if "person" not in skip else []
    if people:
        # Every chosen person appears in the photo («salen todas juntas»).
        ids = [person.pk for person in people]
        photos = photos.annotate(
            chosen=Count(
                "faces__person",
                distinct=True,
                filter=Q(faces__person__in=ids, faces__status=Face.Status.ACTIVE),
            )
        ).filter(chosen=len(ids))
    event_types = selected_event_types(params) if "event" not in skip else []
    if event_types:
        # Every chosen type, together or with other events (multiple-events.md).
        photos = photos.with_event_types(event_types)
    if STATUS not in skip and params.getlist(STATUS):
        photos = photos.filter(_status_q(params.getlist(STATUS), user))
    if HAS not in skip and params.getlist(HAS):
        engines = params.getlist(ENGINE) if ENGINE not in skip else ()
        photos = photos.filter(_has_q(params.getlist(HAS), engines))
    if TONE not in skip and params.getlist(TONE):
        photos = photos.filter(color_mode__in=params.getlist(TONE))
    if WORK not in skip and params.getlist(WORK) and _is_admin(user):
        photos = photos.filter(_work_q(params.getlist(WORK)))
    if MISSING not in skip and params.getlist(MISSING):
        photos = photos.filter(_missing_q(params.getlist(MISSING)))
    if "location" not in skip and params.getlist("location"):
        locations = selected_locations(params)
        photos = photos.filter(location__in=locations) if locations else photos.none()
    if params.get("decade", "").isdigit():
        decade = int(params["decade"])
        photos = photos.filter(date_value__year__gte=decade, date_value__year__lt=decade + 10)
    if params.get("maybe_decade", "").isdigit():  # undated, but fits (life-dates.md)
        from catalog.services import life_dates

        photos = photos.filter(pk__in=life_dates.possible_in_decade(int(params["maybe_decade"])))
    # «Origen» and «Subidas por» (docs/spec/admin-stats.md, 1).
    if {"origin", "uploader"} & set(skip):
        params = params.copy()
        for key in {"origin", "uploader"} & set(skip):
            params.pop(key, None)
    return photo_origin.filter_photos(photos, params)


def gallery_queryset(params, user):
    """Visible photos with the filters of `params`, in the gallery's order (`ordered`)."""
    params = normalize(params, user)
    photos = _filtered(Photo.objects.visible(), params, user)
    return ordered(_navigation_filters(photos, params, selected_event_types(params)))


def ordered(queryset):
    """The photos of `queryset` in the gallery's order (gallery-order-by-event-and-place.md).

    The sections as always: newest year first, decade-only dates after the precise ones of
    their year, undated last. Inside a section, year → event type → description → place:
    first the photos with an event, by type (in the types' order, «Misceláneo» last) and,
    inside a type, the described events before the ones without a description; each event
    is a group. Then the photos without one, grouped by place. Groups of the same rank go
    where their latest date and then where they start in the albums put them; inside a
    group, by date and then in the order of the scan. A photo without event nor place is a
    group of one.
    """
    from django.db.models import CharField, Max, Min, Window
    from django.db.models.functions import (
        Cast,
        Coalesce,
        Concat,
        ExtractYear,
        LPad,
        StrIndex,
        Substr,
    )

    text = CharField()

    def flag(condition):
        return Case(When(condition, then=Value("1")), default=Value("0"), output_field=text)

    # Its event: one of a proper type before a catch-all («Misceláneo»), a described one
    # before one without a description, then the first accepted. The smallest of
    # «<catch-all><blank><accepted at>|<key>» over its events picks it in one join (the
    # database computes it once however often it is used); the key, after «|», sorts by
    # the type's order, the type, described first and the description, and is the same
    # for every photo of that event in the year:
    # «e:<order 5>:<type 10>:<0 described | 1 not>:<description>».
    blank = Q(events__description_key="")
    picked = Min(
        Concat(
            flag(Q(events__event_type__is_catch_all=True)),
            flag(blank),
            Cast("events__accepted_at", text),
            LPad(Cast("events__pk", text), 12, Value("0")),
            Value("|e:"),
            LPad(Cast("events__event_type__order", text), 5, Value("0")),
            Value(":"),
            LPad(Cast("events__event_type_id", text), 10, Value("0")),
            Value(":"),
            flag(blank),
            Value(":"),
            "events__description_key",
            output_field=text,
        ),
        filter=Q(events__isnull=False),  # NULL without events (Concat turns NULL into "")
    )
    photos = Photo.objects.filter(pk__in=queryset.order_by().values("pk")).annotate(
        decade_only=Case(
            When(date_precision=Photo.DatePrecision.DECADE, then=Value(1)),
            default=Value(0),
            output_field=IntegerField(),
        ),
        section_year=ExtractYear("date_value"),
        # Album position, as text that sorts like (scan, index) and never collides.
        album_key=Concat(
            LPad(Cast("scan_id", text), 10, Value("0")),
            LPad(Cast("index", text), 5, Value("0")),
            output_field=text,
        ),
    )
    # The event («e:…»), else the place («l:…»), else the photo alone («p:…»).
    photos = photos.annotate(picked=picked).annotate(
        group=Coalesce(
            Substr("picked", StrIndex("picked", Value("|")) + 1),
            Case(
                When(
                    location__isnull=False,
                    then=Concat(Value("l:"), Cast("location_id", text), output_field=text),
                ),
                default=Concat(Value("p:"), Cast("pk", text), output_field=text),
                output_field=text,
            ),
            output_field=text,
        )
    )
    partition = [F("section_year"), F("decade_only"), F("group")]
    with_event = Q(group__startswith="e:")
    photos = photos.annotate(
        group_date=Window(Max("date_value"), partition_by=partition),
        group_start=Window(Min("album_key"), partition_by=partition),
        # Events first; among them by type's order, type and described first (the first
        # 20 characters of the key, digits only besides the fixed «e:» and colons).
        without_event=Case(
            When(with_event, then=Value(0)), default=Value(1), output_field=IntegerField()
        ),
        rank=Case(
            When(with_event, then=Substr("group", 1, 20)), default=Value(""), output_field=text
        ),
    )
    return photos.order_by(
        F("section_year").desc(nulls_last=True),
        "decade_only",
        "without_event",
        "rank",
        F("group_date").desc(nulls_last=True),
        "group_start",
        "group",
        F("date_value").desc(nulls_last=True),
        "scan_id",
        "index",
        "pk",
    )


def _facet_base(params, user, skip):
    photos = _filtered(Photo.objects.visible(), params, user, skip=skip)
    event_types = selected_event_types(params) if "event" not in skip else []
    photos = _navigation_filters(photos, params, event_types)
    return Photo.objects.filter(pk__in=photos.order_by().values("pk")).order_by()


def _aggregate(photos, options):
    """{key: photos matching options[key]} in one query."""
    if not options:
        return {}
    names = {key: f"n{i}" for i, key in enumerate(options)}
    rows = photos.aggregate(**{names[key]: Count("pk", filter=q) for key, q in options.items()})
    return {key: rows[names[key]] for key in options}


def facet_counts(params, user):
    """Photos each option of the desktop panel would give: with the other blocks' filters,
    not its own (spec 5). {block: {option: count}}; about one query per block."""
    params = normalize(params, user)
    has = params.getlist(HAS)
    engines = params.getlist(ENGINE)
    counts = {
        STATUS: _aggregate(
            _facet_base(params, user, {STATUS}),
            {value: _status_q([value], user) for value in STATUS_OPTIONS},
        ),
        HAS: _aggregate(
            _facet_base(params, user, {HAS, ENGINE}),
            {value: _has_q([value], engines) for value in HAS_OPTIONS},
        ),
        ENGINE: _aggregate(
            _facet_base(params, user, {ENGINE}),
            {engine: _has_q([v for v in has if v in VARIANT_KINDS], [engine]) for engine in ENGINES}
            if any(v in VARIANT_KINDS for v in has)
            else {},
        ),
        TONE: _aggregate(
            _facet_base(params, user, {TONE}), {tone: Q(color_mode=tone) for tone in TONES}
        ),
        MISSING: _aggregate(
            _facet_base(params, user, {MISSING}),
            {value: _missing_q([value]) for value in MISSING_OPTIONS},
        ),
        "origin": _aggregate(
            _facet_base(params, user, {"origin"}),
            {origin: Q(scan__origin=origin) for origin in photo_origin.ORIGINS},
        ),
        WORK: _aggregate(
            _facet_base(params, user, {WORK}),
            {value: _work_q([value]) for value in WORK_OPTIONS},
        )
        if _is_admin(user)
        else {},
    }
    uploaders = (
        _facet_base(params, user, {"uploader"})
        .values("scan__uploaded_by")
        .annotate(n=Count("pk"))
        .values_list("scan__uploaded_by", "n")
    )
    counts["uploader"] = {
        str(pk) if pk is not None else photo_origin.SCANNER: n for pk, n in uploaders
    }
    counts["location"] = dict(
        _facet_base(params, user, {"location"})
        .exclude(location=None)
        .values("location")
        .annotate(n=Count("pk"))
        .values_list("location", "n")
    )
    from catalog.models import PhotoEvent

    counts["event"] = dict(
        PhotoEvent.objects.filter(photo__in=_facet_base(params, user, {"event"}))
        .values("event_type")
        .annotate(n=Count("photo", distinct=True))
        .values_list("event_type", "n")
    )
    return counts


# Filters a photo can be opened with to move only through some photos, never offered nor
# shown as chips in the gallery (docs/spec/home.md): `d` (with one `event`) narrows to that
# event, `same_day` to the photos of that photo's exact day, `only` to that photo alone.
NAVIGATION_ONLY = ("d", "same_day", "only")


def selected_event(params):
    """(event type, description) of `?event=<pk>&d=<description>`: one event, or None."""
    from catalog.models import event_key

    event_types = selected_event_types(params)
    description = params.get("d", "").strip()
    if len(event_types) != 1 or not event_key(description):
        return None
    return event_types[0], description


def _navigation_filters(photos, params, event_types):
    event = selected_event(params) if event_types else None
    if event is not None:
        photos = photos.with_event(*event)
    if params.get("only", "").isdigit():
        photos = photos.filter(pk=int(params["only"]))
    if params.get("same_day", "").isdigit():
        photos = photos.filter(pk__in=same_day_photos(int(params["same_day"])))
    return photos


def same_day_photos(pk):
    """Pks of the photos dated the same exact day as photo `pk` (that photo included); only
    that photo when its date is not exact."""
    photo = Photo.objects.filter(pk=pk).values("date_value", "date_precision").first()
    if photo is None:
        return Photo.objects.none().values("pk")
    if photo["date_precision"] != Photo.DatePrecision.EXACT or not photo["date_value"]:
        return Photo.objects.filter(pk=pk).values("pk")
    return Photo.objects.filter(
        date_value=photo["date_value"], date_precision=Photo.DatePrecision.EXACT
    ).values("pk")


def gallery_filters(query):
    """The filters of a photo's `?g=…` the gallery can show: without the navigation-only ones."""
    from django.http import QueryDict

    params = normalize(QueryDict(query or ""))
    for name in NAVIGATION_ONLY:
        params.pop(name, None)
    return params.urlencode()


def _variants(kind):
    return PhotoVariant.objects.filter(kind=kind).values("photo_id")


def _then_now_photos():
    from catalog.models import NowPhoto

    return NowPhoto.objects.filter(status=NowPhoto.Status.READY).values("photo_id")


def _story_photos():
    from catalog.models import PhotoStory

    return PhotoStory.objects.filter(status=PhotoStory.Status.READY).values("photo_id")


# Parameters of the gallery that are not filters (where it was, which block, which photo
# to open it around).
NOT_FILTERS = ("block", "anchor", "page", "focus")


def filters_query(params):
    """The gallery's filters as a query string, without its position: what a photo opened
    from the gallery carries (`?g=…`) to move through the same photos."""
    query = normalize(params)
    for name in NOT_FILTERS:
        query.pop(name, None)
    return query.urlencode()


STRIP_AROUND = 5  # photos before and after the current one in the desktop strip


def _walk(photo, query, user):
    """(order, position, passes): pks of the whole gallery's order (or the event's), the
    index of `photo` in it (None if it is not there) and whether a pk passes the filters.

    The walk is along the whole order and stops at photos that pass the filters, so a
    photo that no longer passes them (just catalogued, in «Pendientes») still leads to the
    next one that does. Opened from an event (`event` and `d`), it follows the order of
    the event's page instead.
    """
    from django.http import QueryDict

    params = normalize(QueryDict(query or ""), user)
    ordered = list(gallery_queryset(QueryDict(""), user).values_list("pk", flat=True))
    event = selected_event(params)
    if event is not None:
        ordered = _event_order(event, set(ordered))
    try:
        position = ordered.index(photo.pk)
    except ValueError:  # not in the gallery (discarded)
        position = None
    wanted = (
        set(gallery_queryset(params, user).values_list("pk", flat=True))
        if any(params.get(key) for key in params)
        else None
    )
    return ordered, position, (lambda pk: wanted is None or pk in wanted)


def neighbours(photo, query, user):
    """(previous, next) photo pks of `photo` in the gallery's order (docs/spec/screens.md).

    `query`: the gallery's filters (`filters_query`), or "" for the whole gallery.
    """
    ordered, position, passes = _walk(photo, query, user)
    if position is None:
        return None, None

    def first(pks):
        return next((pk for pk in pks if passes(pk)), None)

    return first(reversed(ordered[:position])), first(ordered[position + 1 :])


@dataclass
class Strip:
    before: list  # pks, nearest last
    after: list  # pks, nearest first
    number: int | None  # position of the photo among the ones that pass (None: it does not)
    total: int


def strip(photo, query, user, around=STRIP_AROUND):
    """The photos around `photo` in the same walk as `neighbours` (desktop filmstrip,
    docs/spec/desktop-layout.md 2.2) and where it is: «Foto 37 de 238»."""
    ordered, position, passes = _walk(photo, query, user)
    if position is None:
        return Strip([], [], None, 0)
    passing = [pk for pk in ordered if passes(pk)]
    before = [pk for pk in reversed(ordered[:position]) if passes(pk)][:around]
    after = [pk for pk in ordered[position + 1 :] if passes(pk)][:around]
    number = passing.index(photo.pk) + 1 if passes(photo.pk) else None
    return Strip(list(reversed(before)), after, number, len(passing))


def _event_order(event, visible):
    """Pks of the event's photos in the order of its page (catalog/services/event_order.py)."""
    from catalog.services import event_order
    from videos.services.sources import event as event_source

    rows = list(event_source.event_photos(*event).select_related("scan"))
    ordered = event_order.flatten(event_order.for_display(rows))
    return [photo.pk for photo in ordered if photo.pk in visible]


def _section(date_value, precision):
    if not date_value:
        return "none", gettext("Sin fecha")
    if precision == Photo.DatePrecision.DECADE:
        decade = date_value.year // 10 * 10
        return f"d{decade}", gettext("Década de %(decade)s") % {"decade": decade}
    return f"y{date_value.year}", str(date_value.year)


@dataclass
class Block:
    index: int
    key: str  # section: "y1985", "d1980" or "none"
    label: str
    header: bool  # first block of its section: shows the section title
    ids: list = field(default_factory=list)
    ratio: float = 0.0  # sum of width/height: estimates the block height before loading
    photos: list = None  # filled only for the blocks sent with the page

    @property
    def count(self):
        return len(self.ids)


def blocks(queryset, size=None):
    """Every block of the gallery, in order, from a light query (no photo objects)."""
    size = size or BLOCK_SIZE
    result = []
    rows = queryset.values_list("pk", "width", "height", "date_value", "date_precision")
    for pk, width, height, date_value, precision in rows:
        key, label = _section(date_value, precision)
        current = result[-1] if result else None
        if current is None or current.key != key or current.count >= size:
            current = Block(
                index=len(result),
                key=key,
                label=label,
                header=current is None or current.key != key,
            )
            result.append(current)
        current.ids.append(pk)
        current.ratio += width / height if height else 1.0
    return result


def focus_block(all_blocks, photo_id):
    """Index of the block to open the gallery at for `?focus=<photo>` («← Galería» from a
    photo, docs/spec/screens.md): the block with that photo, or, when it is no longer in
    the filtered gallery, the block of its nearest neighbour that is, in the order of the
    whole gallery (the previous one, else the next one). None when the photo does not
    exist or the gallery is empty."""
    if not all_blocks:
        return None
    where = {pk: block.index for block in all_blocks for pk in block.ids}
    if photo_id in where:
        return where[photo_id]
    whole = list(ordered(Photo.objects.visible()).values_list("pk", flat=True))
    if photo_id not in whole:
        return None if not Photo.objects.filter(pk=photo_id).exists() else all_blocks[-1].index
    position = whole.index(photo_id)
    for pk in reversed(whole[:position]):
        if pk in where:
            return where[pk]
    for pk in whole[position + 1 :]:
        if pk in where:
            return where[pk]
    return all_blocks[-1].index


def sections(all_blocks):
    """[(key, label, photo count)] for the year rail."""
    found = []
    for block in all_blocks:
        if block.header:
            found.append([block.key, block.label, 0])
        found[-1][2] += block.count
    return [tuple(section) for section in found]


def preferred_versions(photo_ids, user):
    """{pk: (kind, stem, engine)} of the version `user` sees instead of the original, for
    the photos that have it: the colour one ("color", the newest) if they chose to see
    those, else the restored one ("restored"), docs/spec/colorize.md and restore.md. The
    stem is presenters.variant_stem, the ?v= restored_image and color_image check: anything
    else is never "current" and loses the long cache (catalog/http.py)."""
    from catalog.presenters import variant_stem

    variant_fields = ("pk", "photo_id", "created_at", "image_key", "engine")
    found = {}
    if getattr(user, "gallery_restored", False):
        found = {
            variant.photo_id: ("restored", variant_stem(variant), variant.engine)
            for variant in PhotoVariant.objects.filter(
                photo_id__in=photo_ids, kind=PhotoVariant.Kind.RESTORED
            ).only(*variant_fields)
        }
    if getattr(user, "gallery_colorized", False):
        # Colour wins over restored; oldest first, so the newest of each photo stays.
        for variant in (
            PhotoVariant.objects.filter(photo_id__in=photo_ids, kind=PhotoVariant.Kind.COLORIZED)
            .order_by("created_at", "pk")
            .only(*variant_fields)
        ):
            found[variant.photo_id] = ("color", variant_stem(variant), variant.engine)
    return found


def block_photos(block, user, show_origin=False):
    """The photos of one block, in gallery order, ready for the justified grid. With
    `show_origin` each photo carries its `origin` for the tile's mark."""
    photos_query = Photo.objects.prefetch_related("events__event_type")
    if show_origin:
        photos_query = photo_origin.with_origin(photos_query)
    by_pk = photos_query.in_bulk(block.ids)
    photos = [by_pk[pk] for pk in block.ids if pk in by_pk]
    pending = set(
        voting.photos_pending_for_user(user).filter(pk__in=block.ids).values_list("pk", flat=True)
    )
    asked = set(
        Question.objects.filter(photo_id__in=block.ids, status=Question.Status.OPEN).values_list(
            "photo_id", flat=True
        )
    )
    colorized = set(
        _variants(PhotoVariant.Kind.COLORIZED)
        .filter(photo_id__in=block.ids)
        .values_list("photo_id", flat=True)
    )
    preferred = preferred_versions(block.ids, user)
    told = set(_story_photos().filter(photo_id__in=block.ids).values_list("photo_id", flat=True))
    now = set(_then_now_photos().filter(photo_id__in=block.ids).values_list("photo_id", flat=True))
    unnamed = dict(
        unnamed_faces()
        .filter(photo_id__in=block.ids)
        .values("photo_id")
        .annotate(n=Count("pk"))
        .values_list("photo_id", "n")
    )
    for photo in photos:
        photo.missing, photo.missing_text = missing_marks(photo, unnamed.get(photo.pk, 0))
        photo.pending_my_vote = photo.pk in pending
        photo.has_open_questions = photo.pk in asked
        photo.has_color_variant = photo.pk in colorized
        photo.has_stories = photo.pk in told
        photo.has_then_now = photo.pk in now
        kind, stem, _engine = preferred.get(photo.pk, ("", "", ""))
        photo.colorized_version = stem if kind == "color" else ""
        photo.restored_version = stem if kind == "restored" else ""
        if show_origin:
            photo.origin_label = photo_origin.LABELS[photo.origin]
            photo.origin_icon = photo_origin.ICONS[photo.origin]
    return photos


def missing_marks(photo, unnamed):
    """What the tile marks as left to catalogue (one amber mark each: the faces without a
    name, with their number, the event, the date and the place) and the sentence that reads
    them out. `photo.events` comes prefetched."""
    marks, texts = [], []
    if unnamed:
        marks.append({"key": MISSING_FACES, "icon": MISSING_ICONS[MISSING_FACES], "count": unnamed})
        texts.append(
            ngettext("%(n)s cara sin identificar", "%(n)s caras sin identificar", unnamed)
            % {"n": unnamed}
        )
    for key, missing, text in (
        (MISSING_EVENT, not photo.events.all(), gettext("falta el evento")),
        (MISSING_DATE, photo.date_value is None, gettext("falta la fecha")),
        (MISSING_PLACE, photo.location_id is None, gettext("falta el lugar")),
    ):
        if missing:
            marks.append({"key": key, "icon": MISSING_ICONS[key], "count": 0})
            texts.append(text)
    sentence = ", ".join(texts)
    return marks, sentence[:1].upper() + sentence[1:]


def show_origin(params):
    """The origin mark on the tiles: off by default, only while an origin filter is on
    (the gallery has no view menu for a «Mostrar origen» preference)."""
    return bool(photo_origin.selected_origins(params))


def origin_filter(params, user, facets=None):
    """The «Origen» and «Subidas por» filters (the phone's sheet and its chips): each origin
    with its label, icon, whether it is chosen and its photos with the rest of the active
    filters applied; the uploaders; and the active chips with the link that removes each."""
    from catalog.templatetags.catalog_tags import qs_without

    params = normalize(params, user)
    chosen = photo_origin.selected_origins(params)
    counts = (facets or {}).get("origin")
    if counts is None:
        counts = _aggregate(
            _facet_base(params, user, {"origin"}),
            {origin: Q(scan__origin=origin) for origin in photo_origin.ORIGINS},
        )
    origins = [
        {
            "key": key,
            "label": photo_origin.LABELS[key],
            "help": photo_origin.HELP[key],
            "icon": photo_origin.ICONS[key],
            "count": counts.get(key, 0),
            "chosen": key in chosen,
        }
        for key in photo_origin.ORIGINS
    ]
    uploaders = photo_origin.uploader_options()
    names = dict(uploaders)
    chosen_uploaders = [
        value for value in photo_origin.selected_uploaders(params) if value in names
    ]
    chips = [
        {
            "label": photo_origin.LABELS[key],
            "icon": photo_origin.ICONS[key],
            "url": qs_without(params, "origin", key),
        }
        for key in chosen
    ]
    chips += [
        {
            "label": gettext("Subidas por %(name)s") % {"name": names[value]},
            "icon": "person",
            "url": qs_without(params, "uploader", value),
        }
        for value in chosen_uploaders
    ]
    return {
        "origins": origins,
        "chosen_origins": chosen,
        "uploaders": uploaders,
        "uploader_entries": _uploader_entries(uploaders, (facets or {}).get("uploader", {})),
        "uploader": chosen_uploaders[0] if chosen_uploaders else "",
        "chosen_uploaders": chosen_uploaders,
        "origin_chips": chips,
        "origin_clear_url": _without_keys(params, ("origin", "uploader")),
    }


def _uploader_entries(uploaders, counts):
    """[{value, label, face_id, initial, count}] of «Subidas por»: each user's profile
    avatar (one `avatar_ids` call for all), None for users without a face and the scanner."""
    from django.contrib.auth import get_user_model

    from accounts.services.users import avatar_ids

    ids = [int(value) for value, _label in uploaders if value != photo_origin.SCANNER]
    users = get_user_model().objects.filter(pk__in=ids).only("pk", "avatar_face_id")
    faces = avatar_ids(list(users)) if ids else {}
    return [
        {
            "value": value,
            "label": label,
            "face_id": None if value == photo_origin.SCANNER else faces.get(int(value)),
            "initial": label[:1].upper(),
            "count": counts.get(value, 0),
        }
        for value, label in uploaders
    ]


def _without_keys(params, keys):
    query = params.copy()
    for name in (*keys, *NOT_FILTERS):
        query.pop(name, None)
    encoded = query.urlencode()
    return f"?{encoded}" if encoded else "?"


# --- The desktop panel (docs/spec/gallery-filters-desktop-redesign.md, 1) ----------------

STATUS_ICONS = {
    Photo.Status.PENDING.value: "edit_note",
    Photo.Status.CATALOGED.value: "check",
    QUESTIONS_STATUS: "help",
    MINE: "how_to_vote",
}
HAS_ICONS = {STORIES: "mic", THEN_NOW: "compare", COLORIZED: "palette", RESTORED: "wand_stars"}
MISSING_ICONS = {
    MISSING_FACES: "face",
    MISSING_EVENT: "celebration",
    MISSING_DATE: "calendar_month",
    MISSING_PLACE: "location_on",
}


def missing_labels():
    return {
        MISSING_FACES: _("Caras sin nombre"),
        MISSING_EVENT: _("Sin evento"),
        MISSING_DATE: _("Sin fecha"),
        MISSING_PLACE: _("Sin ubicación"),
    }


# «Subidas por»: the initial on a colour taken from the user's id (white text on all).
UPLOADER_COLORS = ("#7a4a3f", "#3f6a5a", "#4a4f7a", "#6a5a2c", "#6b3f6a", "#2f5f7a", "#5a4a7a")
# The controls of the panel's form; any other parameter goes along as a hidden field.
PANEL_FIELDS = (
    "origin",
    "uploader",
    STATUS,
    MISSING,
    HAS,
    ENGINE,
    TONE,
    WORK,
    "event",
    *NOT_FILTERS,
)
PLACES_TOP = 3  # places shown before typing


def status_labels():
    return {
        Photo.Status.PENDING.value: Photo.Status.PENDING.label,
        Photo.Status.CATALOGED.value: Photo.Status.CATALOGED.label,
        QUESTIONS_STATUS: _("Con preguntas abiertas"),
        MINE: _("Pendientes de mi voto"),
    }


def has_labels():
    return {
        STORIES: _("Con historias"),
        THEN_NOW: _("Antes y ahora"),
        COLORIZED: _("Coloreada"),
        RESTORED: _("Restaurada"),
    }


def engine_labels():
    return {NAS: _("En el NAS"), GEMINI: _("IA de Google"), EXTERNAL: _("Hecha fuera")}


def work_labels():
    return {
        TO_RESTORE: _("Para restaurar"),
        TO_EDIT_OUTSIDE: _("Para editar fuera"),
        RESTORE_QUEUE: _("En cola para esta noche"),
        RESTORED_TONIGHT: _("Restauradas esta noche"),
    }


def _toggles(values, labels, counts, chosen, icons=None):
    return [
        {
            "value": value,
            "label": labels[value],
            "icon": (icons or {}).get(value, ""),
            "count": counts.get(value, 0),
            "chosen": value in chosen,
        }
        for value in values
    ]


def _engines_with_variants():
    found = set(PhotoVariant.objects.values_list("engine", flat=True).distinct())
    return [
        engine
        for engine in ENGINES
        if (engine == NAS and found - {GEMINI, EXTERNAL}) or (engine != NAS and engine in found)
    ]


def filter_panel(params, user, facets, event_types):
    """Everything the desktop panel shows, block by block, with the counts of
    `facet_counts`. `event_types`: the offered ones (not provisional)."""
    from django.utils.text import get_text_list

    params = normalize(params, user)
    origin = origin_filter(params, user, facets)
    chosen_origins = origin["chosen_origins"]
    summary = get_text_list(
        [str(photo_origin.LABELS[key]).lower() for key in chosen_origins], gettext("o")
    )
    uploaders = []
    for entry in origin["uploader_entries"]:
        value = entry["value"]
        scanner = value == photo_origin.SCANNER
        uploaders.append(
            {
                **entry,
                "name": entry["label"],
                "scanner": scanner,
                "color": "" if scanner else UPLOADER_COLORS[int(value) % len(UPLOADER_COLORS)],
                "chosen": value in origin["chosen_uploaders"],
            }
        )
    has = params.getlist(HAS)
    show_engines = any(value in VARIANT_KINDS for value in has)
    tones = _toggles(
        TONES,
        {tone: Photo.ColorMode(tone).label for tone in TONES},
        facets[TONE],
        params.getlist(TONE),
    )
    chosen_places = selected_locations(params)
    chosen_ids = {place.pk for place in chosen_places}
    places = [
        {"pk": place.pk, "name": place.name, "count": facets["location"].get(place.pk, 0)}
        for place in location_options()
        if place.pk not in chosen_ids and facets["location"].get(place.pk)
    ]
    for place in sorted(places, key=lambda p: (-p["count"], p["name"]))[:PLACES_TOP]:
        place["top"] = True
    for place in chosen_places:
        place.count = facets["location"].get(place.pk, 0)
    chosen_events = [event_type.pk for event_type in selected_event_types(params)]
    events = [
        {
            "pk": event_type.pk,
            "name": str(event_type),
            "count": facets["event"].get(event_type.pk, 0),
            "chosen": event_type.pk in chosen_events,
        }
        for event_type in event_types
        if facets["event"].get(event_type.pk) or event_type.pk in chosen_events
    ]
    work = (
        _toggles(WORK_OPTIONS, work_labels(), facets[WORK], params.getlist(WORK))
        if _is_admin(user)
        else []
    )
    engines = params.getlist(ENGINE) if show_engines else []
    active = (
        len(selected_people(params, user))
        + len(chosen_origins)
        + len(origin["chosen_uploaders"])
        + sum(len(params.getlist(key)) for key in (STATUS, HAS, TONE, WORK, MISSING))
        + len(engines)
        + len(chosen_places)
        + len(chosen_events)
        + bool(params.get("decade"))
        + bool(params.get("maybe_decade"))
    )
    return {
        "active": active,
        "origins": origin["origins"],
        "origin_summary": summary or gettext("todas"),
        "uploaders": uploaders,
        "statuses": _toggles(
            STATUS_OPTIONS, status_labels(), facets[STATUS], params.getlist(STATUS), STATUS_ICONS
        ),
        "has": _toggles(HAS_OPTIONS, has_labels(), facets[HAS], has, HAS_ICONS),
        "missing": _toggles(
            MISSING_OPTIONS,
            missing_labels(),
            facets[MISSING],
            params.getlist(MISSING),
            MISSING_ICONS,
        ),
        "engines": _toggles(_engines_with_variants(), engine_labels(), facets[ENGINE], engines)
        if show_engines
        else [],
        "tones": tones,
        # All four ticked is the same as none only when no photo has an unknown tone.
        "tones_exhaustive": not Photo.objects.visible()
        .filter(color_mode=Photo.ColorMode.UNKNOWN)
        .exists(),
        "places": places,
        "chosen_places": chosen_places,
        "events": events,
        "chosen_events": len(chosen_events),
        "work": work,
        "chosen_work": len(params.getlist(WORK)),
        "fields": PANEL_FIELDS,
    }


# --- The phone's filter bar and sheets: unchanged, read from the normalised params --------

MANY = "*"  # a combination a single-choice sheet cannot show: its chip says «Varios»


def legacy_color(params):
    """The value of the old `color` the phone's «Modo de color» sheet shows for normalised
    `params`: "" for none, or MANY when no single option says it (two tones, say)."""
    active = (
        {(TONE, v) for v in params.getlist(TONE)}
        | {(HAS, v) for v in params.getlist(HAS) if v in VARIANT_KINDS}
        | {(ENGINE, v) for v in params.getlist(ENGINE)}
        | {(WORK, v) for v in params.getlist(WORK)}
    )
    if not active:
        return ""
    return next((color for color, pairs in LEGACY_COLOR.items() if set(pairs) == active), MANY)


def color_sheet_params(params):
    """The params the «Modo de color» sheet builds its links on: without what it shows,
    so each option (or «Todos») replaces it."""
    query = params.copy()
    for key in (TONE, ENGINE, WORK):
        query.pop(key, None)
    query.setlist(HAS, [v for v in query.getlist(HAS) if v not in VARIANT_KINDS])
    if not query.getlist(HAS):
        query.pop(HAS)
    return query


def single_missing(params):
    """The phone's «Le falta» sheet: one option, "" or MANY."""
    values = params.getlist(MISSING)
    return values[0] if len(values) == 1 else (MANY if values else "")


def single_status(params):
    """The «Estado» sheet's choice: one state (not «Pendientes de mi voto», a chip of its
    own), "" or MANY."""
    states = [v for v in params.getlist(STATUS) if v != MINE]
    return states[0] if len(states) == 1 else (MANY if states else "")


def status_sheet_params(params):
    """The params the «Estado» sheet builds its links on: the state replaced, «Pendientes de
    mi voto» kept (as the old `mine=1`, which `normalize` turns back into `status=mine`)."""
    query = params.copy()
    mine = MINE in query.getlist(STATUS)
    query.pop(STATUS, None)
    if mine:
        query["mine"] = "1"
    return query
