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
def tile_sizes(photo):
    """`sizes` of a gallery tile for browsers without `sizes="auto"`: its width at each
    row height (docs/spec/screens.md, fix-gallery-image-weight), never 25vw/50vw guesses
    that make a 1.5× desktop pick the 1600 thumbnail for a 137 px tile."""
    ratio = photo.width / photo.height if photo.width and photo.height else 1
    parts = []
    for min_width, row_h in GALLERY_ROW_HEIGHTS:
        width = min(round(ratio * row_h * TILE_STRETCH), TILE_MAX)
        parts.append(f"(min-width: {min_width}px) {width}px" if min_width else f"{width}px")
    return ", ".join(parts)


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


@register.simple_tag(takes_context=True)
def photo_img(
    context,
    photo,
    size=400,
    sizes="",
    priority=False,
    hint=False,
    alt="",
    img_style="",
    img_class="",
    **attrs,
):
    """A photo in a box of its own shape that shows its colour (and, with `hint`, a tiny
    blurred preview) until the image arrives and fades in. `class` goes on the box."""
    from django.urls import reverse
    from django.utils.html import format_html
    from django.utils.safestring import mark_safe

    version = f"{photo.image_version}{context.get('image_key', '')}"

    def url(s):
        return f"{reverse('photo_image', args=[photo.pk, s])}?v={version}"

    width, height = photo.width or 1, photo.height or 1
    srcset = ", ".join(f"{url(s)} {min(s, width)}w" for s in (400, 800, 1600))
    preview = getattr(photo, "ph_hint", "") if hint else ""
    box_class = "ph ph-hint" if hint else "ph"
    if attrs.get("class"):
        box_class += f" {attrs['class']}"
    extra = []
    if sizes:
        extra.append(format_html(' sizes="{}"', sizes))
    if img_style:
        extra.append(format_html(' style="{}"', img_style))
    if img_class:
        extra.append(format_html(' class="{}"', img_class))
    extra.append(
        mark_safe(' loading="eager" fetchpriority="high"' if priority else ' loading="lazy"')
    )
    return format_html(
        '<span class="{}" style="{}"><img src="{}" srcset="{}" width="{}" height="{}"{}'
        ' decoding="async" alt="{}" data-ph></span>',
        box_class,
        _ph_style(getattr(photo, "ph_color", ""), preview, f"{width} / {height}"),
        url(size),
        srcset,
        width,
        height,
        mark_safe("".join(extra)),
        alt,
    )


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
