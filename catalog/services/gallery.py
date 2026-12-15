"""Gallery in blocks: a light skeleton of every block up front, photos loaded per block.

Like Google Photos and Immich: the page gets the list of blocks (section, count and the sum
of aspect ratios, enough to estimate each block's height), and the browser loads a block
when it gets close and frees it when it goes far, so memory stays flat with any number
of photos.
"""

from dataclasses import dataclass, field

from django.db.models import Case, Count, F, IntegerField, Q, Value, When
from django.utils.translation import gettext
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


def selected_location(params):
    """The location chosen in the filter (a merged one resolved to its target), or None."""
    value = params.get("location", "")
    location = Location.objects.filter(pk=value).first() if value.isdigit() else None
    return location.resolved() if location else None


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
ADMIN_COLOR_FILTERS = (RESTORE_QUEUE, RESTORED_TONIGHT)
# Google's AI (docs/spec/ai-editing-gemini.md): only while the engine exists.
RESTORED_PAID = "restored_gemini"
COLORIZED_PAID = "colorized_gemini"
# Made outside PhotoTag (docs/spec/external-versions.md); «Para editar fuera» for admins.
RESTORED_EXTERNAL = "restored_external"
COLORIZED_EXTERNAL = "colorized_external"
TO_EDIT_OUTSIDE = "to_edit_outside"


def color_options(user=None):
    options = [(mode.value, mode.label) for mode in COLOR_FILTERS] + [
        (COLORIZED, _("Coloreadas")),
        (RESTORED, _("Restauradas")),
        (RESTORED_AI, _("Restauradas · IA en el NAS")),
        (TO_RESTORE, _("Para restaurar")),
    ]
    from catalog.services import ai_edit_jobs

    if ai_edit_jobs.offered():
        options[-1:-1] = [
            (RESTORED_PAID, _("Restauradas · IA de Google")),
            (COLORIZED_PAID, _("Coloreadas · IA de Google")),
        ]
    if PhotoVariant.objects.filter(engine="external").exists():
        options[-1:-1] = [
            (RESTORED_EXTERNAL, _("Restauradas · Hechas fuera")),
            (COLORIZED_EXTERNAL, _("Coloreadas · Hechas fuera")),
        ]
    if user is not None and getattr(user, "is_catalog_admin", False):
        options += [(TO_EDIT_OUTSIDE, _("Para editar fuera"))]
        options += [
            (RESTORE_QUEUE, _("En cola para esta noche")),
            (RESTORED_TONIGHT, _("Restauradas esta noche")),
        ]
    return options


def gallery_queryset(params, user):
    """Visible photos, newest year first (decade-only after precise dates, undated last)."""
    photos = (
        Photo.objects.visible()
        .annotate(
            decade_only=Case(
                When(date_precision=Photo.DatePrecision.DECADE, then=Value(1)),
                default=Value(0),
                output_field=IntegerField(),
            )
        )
        .order_by(F("date_value").desc(nulls_last=True), "decade_only", "-pk")
    )
    status = params.get("status")
    if status == LEGACY_IN_PROGRESS:  # old links and bookmarks: «En curso» is now pending
        status = Photo.Status.PENDING
    if status in Photo.Status.values:
        photos = photos.filter(status=status)
    elif params.get("status") == QUESTIONS_STATUS:
        photos = photos.filter(questions__status=Question.Status.OPEN).distinct()
    people = selected_people(params, user)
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
    event_types = selected_event_types(params)
    if event_types:
        # Every chosen type, together or with other events (multiple-events.md).
        photos = photos.with_event_types(event_types)
    if params.get("location", "").isdigit():
        location = selected_location(params)
        photos = photos.filter(location=location) if location else photos.none()
    if params.get("decade", "").isdigit():
        decade = int(params["decade"])
        photos = photos.filter(date_value__year__gte=decade, date_value__year__lt=decade + 10)
    if params.get("color") in COLOR_FILTERS:
        photos = photos.filter(color_mode=params["color"])
    elif params.get("color") == COLORIZED:
        photos = photos.filter(pk__in=_variants(PhotoVariant.Kind.COLORIZED))
    elif params.get("color") == RESTORED:
        photos = photos.filter(pk__in=_variants(PhotoVariant.Kind.RESTORED))
    elif params.get("color") == TO_RESTORE:
        photos = photos.filter(needs_restore=True).exclude(
            pk__in=_variants(PhotoVariant.Kind.RESTORED)
        )
    elif params.get("color") == RESTORED_AI:
        photos = photos.filter(pk__in=_variants(PhotoVariant.Kind.RESTORED).filter(engine="ai"))
    elif params.get("color") == RESTORED_PAID:
        photos = photos.filter(pk__in=_variants(PhotoVariant.Kind.RESTORED).filter(engine="gemini"))
    elif params.get("color") == RESTORED_EXTERNAL:
        photos = photos.filter(
            pk__in=_variants(PhotoVariant.Kind.RESTORED).filter(engine="external")
        )
    elif params.get("color") == COLORIZED_EXTERNAL:
        photos = photos.filter(
            pk__in=_variants(PhotoVariant.Kind.COLORIZED).filter(engine="external")
        )
    elif params.get("color") == TO_EDIT_OUTSIDE and getattr(user, "is_catalog_admin", False):
        photos = photos.filter(needs_restore=True).exclude(
            pk__in=_variants(PhotoVariant.Kind.RESTORED)
        )
    elif params.get("color") == COLORIZED_PAID:
        photos = photos.filter(
            pk__in=_variants(PhotoVariant.Kind.COLORIZED).filter(engine="gemini")
        )
    elif params.get("color") in ADMIN_COLOR_FILTERS and getattr(user, "is_catalog_admin", False):
        from catalog.services import restore_ai_jobs

        if params["color"] == RESTORE_QUEUE:
            ids = restore_ai_jobs.queued_night().values("photo_id")
        else:
            ids = restore_ai_jobs.restored_tonight().values("photo_id")
        photos = photos.filter(pk__in=ids)
    if params.get("mine"):
        photos = photos.filter(pk__in=voting.photos_pending_for_user(user).values("pk"))
    if params.get("maybe_decade", "").isdigit():  # undated, but fits (life-dates.md)
        from catalog.services import life_dates

        photos = photos.filter(pk__in=life_dates.possible_in_decade(int(params["maybe_decade"])))
    if params.get("then_now"):  # «Con antes y ahora» (docs/spec/then-and-now.md)
        photos = photos.filter(pk__in=_then_now_photos())
    if params.get("stories"):  # «Con historias» (docs/spec/voice-stories.md)
        photos = photos.filter(pk__in=_story_photos())
    # «Origen» and «Subidas por» (docs/spec/admin-stats.md, 1).
    photos = photo_origin.filter_photos(photos, params)
    return _navigation_filters(photos, params, event_types)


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

    params = QueryDict(query or "", mutable=True)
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
    query = params.copy()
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

    params = QueryDict(query or "")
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


def focus_block(all_blocks, queryset, photo_id):
    """Index of the block to open the gallery at for `?focus=<photo>` («← Galería» from a
    photo, docs/spec/screens.md): the block with that photo, or, when it is no longer in
    the filtered gallery, the block where it would be by the gallery's order. None when
    the photo does not exist or the gallery is empty."""
    if not all_blocks:
        return None
    for block in all_blocks:
        if photo_id in block.ids:
            return block.index
    row = Photo.objects.filter(pk=photo_id).values("date_value", "date_precision").first()
    if row is None:
        return None
    # Same key as gallery_queryset: date_value desc (nulls last), decade_only, -pk.
    date_value = row["date_value"]
    decade_only = 1 if row["date_precision"] == Photo.DatePrecision.DECADE else 0
    if date_value is None:
        before = Q(date_value__isnull=False) | Q(date_value__isnull=True, pk__gt=photo_id)
    else:
        same_date = Q(date_value=date_value)
        before = (
            Q(date_value__gt=date_value)
            | (same_date & Q(decade_only__lt=decade_only))
            | (same_date & Q(decade_only=decade_only, pk__gt=photo_id))
        )
    position = queryset.filter(before).count()
    seen = 0
    for block in all_blocks:
        seen += block.count
        if position < seen:
            return block.index
    return all_blocks[-1].index


def sections(all_blocks):
    """[(key, label, photo count)] for the year rail."""
    found = []
    for block in all_blocks:
        if block.header:
            found.append([block.key, block.label, 0])
        found[-1][2] += block.count
    return [tuple(section) for section in found]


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
    # The restored thumbnails, for those who chose to see them (docs/spec/restore.md).
    # The ?v= is presenters.variant_stem, the version restored_image and color_image check:
    # anything else is never "current" and loses the long cache (catalog/http.py).
    from catalog.presenters import variant_stem

    variant_fields = ("pk", "photo_id", "created_at", "image_key")
    restored = {}
    if getattr(user, "gallery_restored", False):
        restored = {
            variant.photo_id: variant_stem(variant)
            for variant in PhotoVariant.objects.filter(
                photo_id__in=block.ids, kind=PhotoVariant.Kind.RESTORED
            ).only(*variant_fields)
        }
    # And the colour ones, which win over the restored (docs/spec/colorize.md): the newest,
    # the same one the photo page shows first.
    coloured = {}
    if getattr(user, "gallery_colorized", False):
        coloured = {  # oldest first: the newest of each photo stays
            variant.photo_id: variant_stem(variant)
            for variant in PhotoVariant.objects.filter(
                photo_id__in=block.ids, kind=PhotoVariant.Kind.COLORIZED
            )
            .order_by("created_at", "pk")
            .only(*variant_fields)
        }
    told = set(_story_photos().filter(photo_id__in=block.ids).values_list("photo_id", flat=True))
    now = set(_then_now_photos().filter(photo_id__in=block.ids).values_list("photo_id", flat=True))
    for photo in photos:
        photo.pending_my_vote = photo.pk in pending
        photo.has_open_questions = photo.pk in asked
        photo.has_color_variant = photo.pk in colorized
        photo.has_stories = photo.pk in told
        photo.has_then_now = photo.pk in now
        photo.colorized_version = coloured.get(photo.pk, "")
        photo.restored_version = "" if photo.colorized_version else restored.get(photo.pk, "")
        if show_origin:
            photo.origin_label = photo_origin.LABELS[photo.origin]
            photo.origin_icon = photo_origin.ICONS[photo.origin]
    return photos


def show_origin(params):
    """The origin mark on the tiles: off by default, only while an origin filter is on
    (the gallery has no view menu for a «Mostrar origen» preference)."""
    return bool(photo_origin.selected_origins(params))


def origin_filter(params, user):
    """The «Origen» and «Subidas por» filters: each origin with its label, icon, whether
    it is chosen and its photos with the rest of the active filters applied; the
    uploaders; and the active chips with the link that removes each one."""
    from django.http import QueryDict

    from catalog.templatetags.catalog_tags import qs, qs_without

    chosen = photo_origin.selected_origins(params)
    others = QueryDict(mutable=True)
    for key, values in params.lists():
        if key not in ("origin", *NOT_FILTERS):
            others.setlist(key, values)
    counts = photo_origin.counts(gallery_queryset(others, user))
    origins = [
        {
            "key": key,
            "label": photo_origin.LABELS[key],
            "icon": photo_origin.ICONS[key],
            "count": counts[key],
            "chosen": key in chosen,
        }
        for key in photo_origin.ORIGINS
    ]
    uploaders = photo_origin.uploader_options()
    uploader = params.get("uploader", "")
    chips = [
        {
            "label": photo_origin.LABELS[key],
            "icon": photo_origin.ICONS[key],
            "url": qs_without(params, "origin", key),
        }
        for key in chosen
    ]
    uploader_label = next((label for value, label in uploaders if value == uploader), None)
    if uploader_label:
        chips.append(
            {
                "label": gettext("Subidas por %(name)s") % {"name": uploader_label},
                "icon": "person",
                "url": qs(params, "uploader"),
            }
        )
    return {
        "origins": origins,
        "chosen_origins": chosen,
        "uploaders": uploaders,
        "uploader": uploader if uploader_label else "",
        "origin_chips": chips,
        "origin_clear_url": _without_keys(params, ("origin", "uploader")),
    }


def _without_keys(params, keys):
    query = params.copy()
    for name in (*keys, *NOT_FILTERS):
        query.pop(name, None)
    encoded = query.urlencode()
    return f"?{encoded}" if encoded else "?"
