from django import template

register = template.Library()


@register.filter
def thumb_width(photo, size):
    """Actual width of the width-bounded thumbnail, for srcset descriptors."""
    return min(int(size), photo.width)


# Gallery row heights (--row-h in static/css/app.css: 104px at :73, 160px from 600px at
# :961, 200px from 840px at :978), widest breakpoint first, for `tile_sizes`.
GALLERY_ROW_HEIGHTS = ((840, 200), (600, 160), (0, 104))
TILE_STRETCH = 1.3  # a justified row stretches its tiles to fill the width
TILE_MAX = 1440


@register.filter
def tile_sizes(photo, first=""):
    """`sizes` of a gallery tile for browsers without `sizes="auto"`: its width at each
    row height (docs/spec/screens.md, fix-gallery-image-weight), never 25vw/50vw guesses
    that make a 1.5× desktop pick the 1600 thumbnail for a 137 px tile. `first`: a size
    to put before them («auto»)."""
    ratio = photo.width / photo.height if photo.width and photo.height else 1
    parts = [first] if first else []
    for min_width, row_h in GALLERY_ROW_HEIGHTS:
        width = min(round(ratio * row_h * TILE_STRETCH), TILE_MAX)
        parts.append(f"(min-width: {min_width}px) {width}px" if min_width else f"{width}px")
    return ", ".join(parts)


@register.filter
def tile_alt(photo, alt):
    """The alternative text of a gallery tile: `alt` and the photo's events."""
    events = ", ".join(str(event.event_type) for event in photo.events.all())
    return f"{alt} — {events}" if events else alt


@register.filter
def thumb_height(photo, size):
    """Height of the width-bounded thumbnail: with `thumb_width`, an img's natural size."""
    width = min(int(size), photo.width or 1)
    return round((photo.height or 1) * width / (photo.width or 1))


@register.filter
def css_num(value):
    """Locale-independent number for inline CSS (Spanish locale would use a comma)."""
    return f"{float(value):.3f}"


@register.simple_tag
def icon(name, label=""):
    """Inline reference to a Material Symbols icon in static/img/icons.svg."""
    from django.templatetags.static import static
    from django.utils.html import format_html

    if label:
        return format_html(
            '<svg class="icon" role="img" aria-label="{}"><use href="{}#i-{}"></use></svg>',
            label,
            static("img/icons.svg"),
            name,
        )
    return format_html(
        '<svg class="icon" aria-hidden="true" focusable="false"><use href="{}#i-{}"></use></svg>',
        static("img/icons.svg"),
        name,
    )


@register.simple_tag
def face_url(face):
    """Versioned URL of a face avatar; `face` is a Face or its id."""
    from catalog.services.avatars import face_url as build

    return build(getattr(face, "pk", face))


@register.simple_tag
def qs_without(params, key, value):
    """Query string without one of the values of a repeated parameter (e.g. one person)."""
    query = params.copy()
    for name in ("page", "anchor", "block", "focus"):
        query.pop(name, None)
    query.setlist(key, [v for v in query.getlist(key) if v != str(value)])
    encoded = query.urlencode()
    return f"?{encoded}" if encoded else "?"


@register.simple_tag
def qs_with(params, key, value):
    """Query string with one more value of a repeated parameter (e.g. one more person)."""
    query = params.copy()
    for name in ("page", "anchor", "block", "focus"):
        query.pop(name, None)
    values = query.getlist(key)
    if str(value) not in values:
        query.setlist(key, [*values, str(value)])
    return f"?{query.urlencode()}"


@register.simple_tag
def page_qs(params, number):
    """Query string for page `number`, keeping every other parameter (filters, tabs)."""
    query = params.copy()
    query["page"] = number
    return f"?{query.urlencode()}"


@register.simple_tag
def qs(params, key, value=None):
    """Query string with `key` set to `value` (or removed when None); paging is reset."""
    query = params.copy()
    for name in ("page", "last_group", "anchor", "block", "focus"):
        query.pop(name, None)
    if value is None or value == "":
        query.pop(key, None)
    else:
        query[key] = value
    encoded = query.urlencode()
    return f"?{encoded}" if encoded else "?"


@register.simple_tag
def sheet_options(items, kind="choices"):
    """Normalize filter options to (value, label, avatar_face_id, count) tuples."""
    if kind == "person":
        return [(p.pk, str(p), getattr(p, "avatar_id", None), None) for p in items]
    if kind == "event":
        return [(e.pk, str(e), None, None) for e in items]
    if kind == "location":
        return [(loc.pk, loc.name, None, getattr(loc, "photo_count", None)) for loc in items]
    if kind == "decade":
        return [(d, str(d), None, None) for d in items]
    return [(value, label, None, None) for value, label in items]


@register.filter
def thousands(value):
    """A count with thousands grouped, always: «1.102» in Spanish, «1,102» in English (Django's
    Spanish format groups with a space)."""
    from django.utils.translation import get_language

    separator = "." if (get_language() or "es").startswith("es") else ","
    return f"{int(value):,}".replace(",", separator)


@register.filter
def photo_count(value):
    """«3.120 fotos» / «1 foto», with thousands grouped (filter toggles' title and aria-label)."""
    from django.utils.translation import ngettext

    return ngettext("%(n)s foto", "%(n)s fotos", int(value)) % {"n": thousands(value)}


@register.filter
def aspect_ratio(photo):
    """Width/height as a locale-independent number for inline CSS."""
    return f"{photo.width / photo.height:.4f}" if photo.height else "1"


@register.filter
def focal(photo, user):
    """`object-position` that keeps the faces of `photo` in view for `user` («42% 18%»);
    uses `photo.focal` when the view set it for a whole list (catalog/services/focal.py)."""
    from catalog.services import focal as focal_service

    known = getattr(photo, "focal", None)
    if known:
        return known
    return focal_service.css(focal_service.focal_point(photo, user))


@register.filter
def rotation_fit(photo):
    """Scale that keeps a photo inside its frame while previewing a 90/270° rotation."""
    if photo.pending_rotation % 180 == 0 or not photo.width or not photo.height:
        return "1"
    ratio = photo.width / photo.height
    return f"{min(ratio, 1 / ratio):.4f}"


@register.filter
def color_label(photo):
    """Short label of a monochrome photo («Sepia», «B y N», «Monocromo»); "" otherwise."""
    from django.utils.translation import gettext

    from catalog.models import Photo

    labels = {
        Photo.ColorMode.SEPIA: gettext("Sepia"),
        Photo.ColorMode.GRAYSCALE: gettext("B y N"),
        Photo.ColorMode.TINTED: gettext("Monocromo"),
    }
    return labels.get(photo.color_mode, "")


@register.filter
def mmss(seconds):
    """«2:05» for 125 seconds (length of a voice story)."""
    try:
        total = round(float(seconds))
    except (TypeError, ValueError):
        return ""
    return f"{total // 60}:{total % 60:02d}"


@register.filter
def ready_count(stories):
    """How many of these voice stories can be listened to."""
    return sum(1 for story in stories or [] if getattr(story, "status", "") == "ready")


@register.filter
def has_processing(stories):
    """Is any of these voice stories still being processed (poll until it is ready)?"""
    return any(getattr(story, "status", "") == "processing" for story in stories or [])


@register.filter
def has_hints(styles):
    """Does one of the colorize styles take colour hints («Guiado», colorize-engines.md)?"""
    return any(style.get("hints") for style in styles or [])


@register.filter
def hints_json(hints):
    """The stored hints as the taps of the «Guiado» sheet: [{x, y, color}]."""
    import json

    return json.dumps(
        [{"x": h["x"], "y": h["y"], "color": h.get("color") or "#808080"} for h in hints or []]
    )


@register.filter
def engine_label(name):
    """The style a colorize engine is shown as («Natural», «Guiado»…)."""
    from scanner.services import colorize

    return colorize.engine_label(name)


@register.filter
def usd(amount):
    """«0,10 $»: what the paid AI costs (docs/spec/ai-editing-gemini.md)."""
    from catalog.services.ai_edit_jobs import money

    try:
        return money(float(amount))
    except (TypeError, ValueError):
        return ""


@register.filter
def has_paid(styles):
    """Whether «IA de Google» is among the styles of a sheet."""
    return any(style.get("paid") for style in styles or [])


@register.filter
def ago(value):
    """«3 días» / «18 horas»: the time since `value` in its largest unit only."""
    from django.utils.timesince import timesince

    return timesince(value, depth=1) if value else ""


@register.filter
def decade_label(decade):
    """1980 → «Años 80»; None → «Sin fecha» (person page on desktop, photos by decade)."""
    from django.utils.text import capfirst
    from django.utils.translation import gettext

    from catalog.models import short_decade

    return capfirst(short_decade(decade)) if decade else gettext("Sin fecha")


# --- Images that appear smoothly (docs/spec/ui.md, «Imágenes») ----------------------------

NEUTRAL_PH = "var(--md-surface-container-high)"


def _ph_style(color, hint, ratio):
    parts = [f"--ph-color:{color or NEUTRAL_PH}"]
    if hint:
        parts.append(f"--ph-img:url({hint})")
    parts.append(f"aspect-ratio:{ratio}")
    return ";".join(parts)


def _viewer(context):
    """(user, suffix of ?v= with their vetoes) of the page being rendered."""
    from catalog.services import display

    user = context.get("user") or getattr(context.get("request"), "user", None)
    key = context.get("image_key")
    return user, display.user_key(user) if key is None else key


@register.simple_tag(takes_context=True)
def photo_src(context, photo, size=400, version=""):
    """URL of a photo with its current ?v=: its best version for the user or, with
    `version` («original» on the technical screens), that one (docs/spec/display.md).
    `photo`: a Photo, or a dict with `pk` and the columns of display.FIELDS."""
    from catalog.services import display

    user, key = _viewer(context)
    return display.url(photo, size, version or None, user=user, key=key)


def _img(photo, urls, size, **options):
    """The <img> of a photo. `urls`: {size: url} of the version shown."""
    from django.utils.html import format_html
    from django.utils.safestring import mark_safe

    width, height = photo.width or 1, photo.height or 1
    extra = []
    if options.get("sizes"):
        extra.append(format_html(' sizes="{}"', options["sizes"]))
    if options.get("position"):
        extra.append(format_html(' style="object-position: {}"', options["position"]))
    if options.get("img_class"):
        extra.append(format_html(' class="{}"', options["img_class"]))
    if options.get("switched"):
        extra.append(mark_safe(" data-version-img"))
    loading = ' loading="eager" fetchpriority="high"' if options.get("priority") else None
    extra.append(mark_safe(loading or ' loading="lazy"'))
    return format_html(
        '<img src="{}" srcset="{}" width="{}" height="{}"{} decoding="async" alt="{}" data-ph>',
        urls[str(size)],
        _srcset(photo, urls),
        width,
        height,
        mark_safe("".join(extra)),
        options.get("alt", ""),
    )


def _srcset(photo, urls):
    return ", ".join(
        f"{urls[size]} {min(int(size), photo.width or 1)}w" for size in ("400", "800", "1600")
    )


def _ph_box(photo, img, hint=False, box_class=""):
    """`img` in a box of the photo's shape with its colour until it loads."""
    from django.utils.html import format_html

    preview = getattr(photo, "ph_hint", "") if hint else ""
    classes = "ph ph-hint" if hint else "ph"
    return format_html(
        '<span class="{}" style="{}">{}</span>',
        f"{classes} {box_class}" if box_class else classes,
        _ph_style(
            getattr(photo, "ph_color", ""), preview, f"{photo.width or 1} / {photo.height or 1}"
        ),
        img,
    )


@register.simple_tag(takes_context=True)
def photo_img(context, photo, size=400, version="", bare=False, hint=False, **attrs):
    """A photo in a box of its own shape that shows its colour (and, with `hint`, a tiny
    blurred preview) until the image arrives and fades in. `class` goes on the box.

    It is the best version of the photo for the user or, with `version`, that one (docs/
    spec/display.md). `bare`: only the <img>, for a tile that is a box already. Also
    `sizes`, `alt`, `priority`, `img_class` and `position` (object-position)."""
    from catalog.services import display

    user, key = _viewer(context)
    urls = {
        each: display.url(photo, each, version or None, user=user, key=key)
        for each in display.SIZES
    }
    box_class = attrs.pop("class", "")
    img = _img(photo, urls, size, **attrs)
    return img if bare else _ph_box(photo, img, hint, box_class)


# --- Large photos, always with their version switch (docs/spec/display.md) ----------------

VERSION_ICONS = {"color": "palette", "restored": "healing", "original": "image"}


def _version_labels():
    from django.utils.translation import gettext

    return {
        "color": gettext("Color"),
        "restored": gettext("Restaurada"),
        "original": gettext("Original"),
    }


@register.simple_tag
def version_pill(kind="", kinds="", corner="top-end", compact=False, extra=""):
    """The button that changes the version of the photo it is over: a tap shows the next
    one. Without `kinds` (the full-screen viewer, a visit) JavaScript fills it in."""
    from django.utils.html import format_html, format_html_join
    from django.utils.translation import gettext

    labels = _version_labels()
    kinds = list(kinds or [])
    kind = kind or "original"
    following = kinds[(kinds.index(kind) + 1) % len(kinds)] if kind in kinds else kind
    # Translators: spoken by screen readers on the button that changes the version shown.
    text = gettext("Versión: %(now)s. Cambiar a %(next)s")
    return format_html(
        '<button type="button" class="version-pill {}{}{}" data-version-next data-label="{}"{}'
        ' data-kind="{}" aria-label="{}"{}>{}<span data-version-label>{}</span></button>',
        corner,
        " compact" if compact else "",
        f" {extra}" if extra else "",
        text,
        format_html_join("", ' data-label-{}="{}"', labels.items()),
        kind,
        text % {"now": labels[kind], "next": labels[following]},
        "" if len(kinds) > 1 else _hidden(),
        format_html_join(
            "",
            '<span class="version-icon" data-version-icon="{}">{}</span>',
            [(each, icon(name)) for each, name in VERSION_ICONS.items()],
        ),
        labels[kind],
    )


def _hidden():
    from django.utils.safestring import mark_safe

    return mark_safe(" hidden")


def _version_data(photo, rows, kind, given=False):
    """The attributes of an element whose photo can change version: where each one is."""
    from django.utils.html import format_html, format_html_join

    data = [("src", "1600"), ("full", "full")]
    return format_html(
        ' data-version-switch data-photo-id="{}" data-kind="{}" data-kinds="{}"{}{}{}',
        photo.pk,
        kind,
        " ".join(row["kind"] for row in rows),
        " data-version-given" if given else "",
        format_html_join(
            "",
            ' data-{}-{}="{}"',
            [(name, row["kind"], row["urls"][size]) for row in rows for name, size in data],
        ),
        format_html_join(
            "",
            ' data-srcset-{}="{}"',
            [(row["kind"], _srcset(photo, row["urls"])) for row in rows],
        ),
    )


def _photo_full(context, photo, content="", **options):
    from django.utils.html import format_html
    from django.utils.safestring import mark_safe
    from django.utils.translation import gettext

    from catalog.services import display

    user, key = _viewer(context)
    rows = display.versions(photo, key=key)
    kinds = [row["kind"] for row in rows]
    given = options.get("kind") if options.get("kind") in kinds else ""
    best = display.ORIGINAL if display.prefers_original(user) else kinds[0]
    kind = given or best
    urls = next(row["urls"] for row in rows if row["kind"] == kind)
    link_class, href = options.get("link_class", ""), options.get("href", "")
    boxed = bool(href or options.get("zoom"))
    img = ""
    if options.get("image", True):
        img = _img(photo, urls, options.get("size", 1600), switched=True, **options["img"])
        if not boxed:
            img = _ph_box(photo, img, options.get("hint", False))
    if options.get("frame"):
        img = format_html(
            '<span class="{}" style="aspect-ratio: {} / {}">{}{}</span>',
            options["frame"],
            photo.width or 1,
            photo.height or 1,
            img,
            content,
        )
        content = ""
    if boxed:
        hint = getattr(photo, "ph_hint", "") if options.get("hint") else ""
        style = f"--ph-color:{getattr(photo, 'ph_color', '') or NEUTRAL_PH}"
        style += f";--ph-img:url({hint})" if hint else ""
        box = (
            format_html(' data-ph-box{} style="{}"', mark_safe('="hint"') if hint else "", style)
            if img
            else ""
        )
        if href:
            target = ' target="_blank" rel="noopener"' if options.get("new_tab") else ""
            open_tag = format_html(
                '<a class="{}" href="{}"{}{}>', link_class, href, mark_safe(target), box
            )
            close_tag = mark_safe("</a>")
        else:
            label = gettext("Ver a pantalla completa")
            open_tag = format_html(
                '<button type="button" class="{}" data-compare-zoom data-src="{}" data-width="{}"'
                ' data-height="{}" aria-label="{}" title="{}"{}>',
                link_class,
                urls["1600"],
                photo.width,
                photo.height,
                label,
                label,
                box,
            )
            close_tag = mark_safe("</button>")
        inside = format_html("{}{}{}{}", open_tag, img, content, close_tag)
    else:
        inside = format_html("{}{}", img, content)
    pill = ""
    if options.get("switch", True):
        pill = version_pill(
            kind, kinds, options.get("corner", "top-end"), options.get("compact", False)
        )
    return format_html(
        '<div class="photo-full{}"{}>{}{}</div>',
        f" {options['class']}" if options.get("class") else "",
        _version_data(photo, rows, kind, bool(given)),
        inside,
        pill,
    )


IMG_OPTIONS = ("sizes", "alt", "priority", "img_class", "position")


def _full_options(options):
    options["img"] = {name: options.pop(name) for name in IMG_OPTIONS if name in options}
    return options


@register.simple_tag(takes_context=True)
def photo_full(context, photo, **options):
    """A large photo, the main subject of its screen, with the switch between the versions
    it has (docs/spec/display.md). Every large photo uses this tag or `photo_full_block`.

    href / zoom: the photo is a link, or opens full screen (`link_class`: class of that
    element). corner: «top-end», «bottom-end» or «top-start». compact: a smaller pill.
    switch=False: without the pill. kind: the version it opens with. image=False: only the
    wrapper (the block brings its own picture, e.g. a face). `class` goes on the wrapper;
    frame: class of a box of the photo's proportions around it, for what goes over a place of
    the photo. new_tab: the link opens apart. `size`, `sizes`, `alt`, `priority`, `hint`,
    `img_class` and `position`, as photo_img."""
    return _photo_full(context, photo, **_full_options(options))


@register.simple_block_tag(takes_context=True)
def photo_full_block(context, content, photo, **options):
    """`photo_full` with something over the photo (a caption, face boxes): the block, in
    the link when there is one."""
    return _photo_full(context, photo, content, **_full_options(options))


@register.simple_tag(takes_context=True)
def photo_versions(context, photo):
    """What a template that draws its own <img data-version-img> needs for the switch:
    `attrs` of the element around it, `src` and `srcset` of the version shown, and `kind`
    and `kinds` for {% version_pill %} (the comparator of «Antes y ahora»)."""
    from catalog.services import display

    user, key = _viewer(context)
    rows = display.versions(photo, key=key)
    shown = rows[-1] if display.prefers_original(user) else rows[0]
    return {
        "attrs": _version_data(photo, rows, shown["kind"]),
        "src": shown["urls"]["1600"],
        "srcset": _srcset(photo, shown["urls"]),
        "kind": shown["kind"],
        "kinds": [row["kind"] for row in rows],
    }


@register.simple_tag
def versioned_url(name, photo):
    """URL of the page `name` of a photo that changes when its original does."""
    from django.urls import reverse

    return f"{reverse(name, args=[photo.pk])}?v={photo.image_version}"


@register.simple_tag
def version_data(photo, versions, stages):
    """The same attributes on the frame of the photo page and of the immersive view, which
    hold every version and have their own «Original · Restaurada · Color» control.
    `stages`: {kind: urls by size}."""
    rows = [
        {"kind": kind, "urls": stages[kind]}
        for kind in ("color", "restored", "original")
        if stages.get(kind)
    ]
    return _version_data(photo, rows, versions["shown"])


@register.simple_tag
def face_img(face, size=96, alt="", **attrs):
    """A face (or avatar, by face id) in a round box with its photo's colour until it loads."""
    from django.utils.html import format_html

    from catalog.services.avatars import face_url as build

    color = ""
    cached = getattr(getattr(face, "_state", None), "fields_cache", {})
    if "photo" in cached:  # only when already loaded: never one query per face
        color = getattr(cached["photo"], "ph_color", "")
    box_class = "ph ph-face"
    if attrs.get("class"):
        box_class += f" {attrs['class']}"
    return format_html(
        '<span class="{}" style="{};--ph-size:{}px"><img src="{}" width="{}" height="{}"'
        ' loading="lazy" decoding="async" alt="{}" data-ph></span>',
        box_class,
        _ph_style(color, "", "1 / 1"),
        size,
        build(getattr(face, "pk", face)),
        size,
        size,
        alt,
    )
