"""Which file a photo shows (docs/spec/display.md): the only place that decides it.

The best version of a photo is its newest colour version, else the restored one, else the
original; a version that does not keep the photo's geometry is skipped. It is denormalised
on `Photo` (`display_kind`, `display_variant`, `display_stamp`), so showing a photo costs no
extra query. `refresh` keeps the three fields: every service that makes, replaces or deletes
a version, or changes the photo's image, calls it.
"""

import logging
from dataclasses import dataclass
from functools import cached_property

from django.urls import reverse

logger = logging.getLogger("catalog")

COLOR, RESTORED, ORIGINAL = "color", "restored", "original"
KINDS = (COLOR, RESTORED, ORIGINAL)  # preference order
VARIANT_KINDS = {COLOR: "colorized", RESTORED: "restored"}  # PhotoVariant.Kind values
KIND_OF = {value: key for key, value in VARIANT_KINDS.items()}
SIZES = ("400", "800", "1600")
# What a queryset that defers columns has to load for `url`, `stamp` and `photo_src`.
FIELDS = ("image_version", "display_kind", "display_variant", "display_stamp")

# A version whose shape differs more than this from the photo's would misplace the boxes.
ASPECT_TOLERANCE = 0.01
_aspect_fits = {}  # (image_key, width, height) → bool: logged once per variant


# ---------------------------------------------------------------------------
# The versions of a photo
# ---------------------------------------------------------------------------


def variant_stem(variant):
    """The stamp of a version: changes when its image does."""
    # The image key too: correcting the eyes changes the image, not the date.
    key = (variant.image_key or "").rsplit("/", 1)[-1][:8]
    return f"c{variant.pk}-{int(variant.created_at.timestamp())}-{key}"


def _image_size(key):
    """(width, height) of a version, from its largest thumbnail (on the local disk) or,
    without it, from the image itself."""
    from django.conf import settings
    from PIL import Image

    from catalog.services import variant_storage

    source = variant_storage.thumb_path(key, max(settings.THUMBNAIL_SIZES))
    if not source.exists():
        source = variant_storage.path(key)
    with Image.open(source) as image:
        return image.size


def variant_fits(photo, variant):
    """Whether `variant` keeps the photo's geometry (its aspect ratio within 1 %), so the
    face boxes, in percentages, land on the faces. An image that cannot be read now (the
    archive away) is given the benefit of the doubt and checked again next time."""
    if not photo.width or not photo.height:
        return True
    cache_key = (variant.image_key, photo.width, photo.height)
    if cache_key in _aspect_fits:
        return _aspect_fits[cache_key]
    try:
        width, height = _image_size(variant.image_key)
    except (OSError, ValueError):
        return True
    expected = photo.width / photo.height
    fits = bool(height) and abs(width / height - expected) / expected <= ASPECT_TOLERANCE
    if not fits:
        logger.warning(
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


def fitting(photo):
    """{kind: variant} of the versions `photo` can show, in the order of KINDS: the newest
    of each kind that fits (one query, none if `variants` is prefetched)."""
    found = {}
    rows = sorted(photo.variants.all(), key=lambda v: (v.created_at, v.pk), reverse=True)
    for kind in (COLOR, RESTORED):
        for variant in rows:
            if variant.kind == VARIANT_KINDS[kind] and variant_fits(photo, variant):
                found[kind] = variant
                break
    return found


# ---------------------------------------------------------------------------
# Resolving
# ---------------------------------------------------------------------------


def _get(photo, name, default=None):
    """`photo` may be a Photo or a dict with its display columns (lists built with
    `values_list`: the covers of the events, the decades)."""
    if isinstance(photo, dict):
        return photo.get(name, default)
    return getattr(photo, name, default)


def prefers_original(user):
    return bool(getattr(user, "prefer_original", False))


def best_kind(photo, user=None):
    """The kind of the best version for `user`: only the photo's columns."""
    kind = _get(photo, "display_kind") or ORIGINAL
    if kind == ORIGINAL or prefers_original(user):
        return ORIGINAL
    # Its version was deleted by something that does not go through the services.
    variant_id = _get(photo, "display_variant_id") or _get(photo, "display_variant")
    return kind if variant_id else ORIGINAL


def stamp(photo, *, user=None):
    """The ?v= value of the best version, without the user's vetoes."""
    if best_kind(photo, user) == ORIGINAL:
        return str(_get(photo, "image_version", 0))
    return _get(photo, "display_stamp")


def user_key(user):
    """Suffix of ?v= with the vetoes of `user` (catalog/services/vetoes.py)."""
    from catalog.services import vetoes

    return vetoes.image_key(user)


@dataclass(frozen=True)
class Resolved:
    """The version of a photo to show. `variant` is None for the original."""

    photo: object
    kind: str
    variant: object = None

    @property
    def stamp(self):
        if self.variant is None:
            return str(self.photo.image_version)
        return variant_stem(self.variant)

    @property
    def stem(self):
        """Name of its blurred copies (catalog/services/image_cache.py)."""
        return f"{self.photo.pk}-{self.stamp}" if self.variant is None else self.stamp

    @cached_property
    def available(self):
        """The kinds the photo can show, in order (one query)."""
        return available(self.photo)

    @property
    def full_path(self):
        from catalog.services import variant_storage
        from scanner.services import images

        if self.variant is None:
            return images.photo_path(self.photo.file_name)
        return variant_storage.path(self.variant.image_key)

    def thumb_path(self, size):
        from catalog.services import variant_storage
        from scanner.services import images

        if self.variant is None:
            return images.thumb_path(self.photo.file_name, size)
        return variant_storage.thumb_path(self.variant.image_key, size)

    def pick(self, size):
        """(path, stand_in) for `size` ("400"… or "full"): the nearest size of the same
        version while the right one is missing, which is queued (thumbnails.pick)."""
        from catalog.services import thumbnails

        owner = {"photo": self.photo} if self.variant is None else {"variant": self.variant}
        return thumbnails.pick(self.full_path, self.thumb_path, str(size), **owner)

    def path(self, size):
        return self.pick(size)[0]


def available(photo):
    """The kinds `photo` can show, in the order of KINDS."""
    found = fitting(photo)
    return tuple(kind for kind in KINDS if kind == ORIGINAL or kind in found)


def resolve(photo, kind=None, *, user=None):
    """The version of `photo` to show. Without `kind`, the best one for `user`; with it,
    that one or, if it does not exist or does not fit, the next in order."""
    if kind is None:
        kind = best_kind(photo, user)
        if kind == ORIGINAL:
            return Resolved(photo, ORIGINAL)
        if photo.display_variant is not None:
            return Resolved(photo, kind, photo.display_variant)
    elif kind not in KINDS:
        raise ValueError(f"Unknown version: {kind!r}")
    if kind != ORIGINAL:
        found = fitting(photo)
        for candidate in KINDS[KINDS.index(kind) :]:
            if candidate in found:
                return Resolved(photo, candidate, found[candidate])
    return Resolved(photo, ORIGINAL)


def path(photo, size, kind=None, *, user=None):
    """The file of the version of `photo` to read (code that opens files). A version whose
    files are all missing gives way to the original."""
    found = resolve(photo, kind, user=user).path(size)
    if not found.exists():
        return resolve(photo, ORIGINAL).path(size)
    return found


# ---------------------------------------------------------------------------
# URLs
# ---------------------------------------------------------------------------


def url(photo, size, kind=None, *, user=None, key=None):
    """URL of the image of `photo` with its ?v=. Without `kind`, the best version for
    `user`; with it, that version's own address. `key`: the vetoes' suffix, when known."""
    key = user_key(user) if key is None else key
    pk = _get(photo, "pk")
    if kind is None:
        return f"{reverse('photo_image', args=[pk, size])}?v={stamp(photo, user=user)}{key}"
    if kind == ORIGINAL:
        return kind_url(pk, size, ORIGINAL, _get(photo, "image_version", 0), key)
    found = resolve(photo, kind)
    return kind_url(pk, size, found.kind, found.stamp, key)


def kind_url(pk, size, kind, version, key="", engine=""):
    """URL of one version. `engine`: exactly the one of that style (colorize-engines.md)."""
    address = f"{reverse('photo_image_kind', args=[pk, size, kind])}?v={version}{key}"
    return f"{address}&engine={engine}" if engine else address


def versions(photo, *, user=None, key=None):
    """[{kind, urls: {size: url}}] of every version `photo` can show, in order: what the
    version switch needs (one query)."""
    key = user_key(user) if key is None else key
    found = fitting(photo)
    rows = []
    for kind in KINDS:
        if kind != ORIGINAL and kind not in found:
            continue
        version = photo.image_version if kind == ORIGINAL else variant_stem(found[kind])
        urls = {size: kind_url(photo.pk, size, kind, version, key) for size in (*SIZES, "full")}
        rows.append({"kind": kind, "urls": urls})
    return rows


# ---------------------------------------------------------------------------
# Keeping the columns of Photo
# ---------------------------------------------------------------------------


def refresh(photo):
    """Work out again the best version of `photo` and save it. Returns True if it changed.

    Works with the historical models of a migration too. When the version changes, the
    placeholder shown while it loads (catalog/services/placeholders.py) is made again."""
    photos = type(photo)._base_manager.filter(pk=photo.pk)
    row = photos.values("image_version", "width", "height", *FIELDS[1:]).first()
    if row is None:
        return False
    photo.image_version = row["image_version"]
    photo.width, photo.height = row["width"], row["height"]
    getattr(photo, "_prefetched_objects_cache", {}).pop("variants", None)
    found = fitting(photo)
    kind = next((kind for kind in KINDS if kind in found), ORIGINAL)
    variant = found.get(kind)
    values = {
        "display_kind": kind,
        "display_variant": variant.pk if variant else None,
        "display_stamp": variant_stem(variant) if variant else str(photo.image_version),
    }
    changed = any(row[name] != value for name, value in values.items())
    photo.display_kind = kind
    photo.display_variant = variant
    photo.display_stamp = values["display_stamp"]
    if changed:
        if row["display_variant"] or variant:
            values["ph_version"] = photo.ph_version = None
        photos.update(**values)
    return changed


def refresh_all(photos, batch=200):
    """`refresh` of a queryset of photos, in batches. Returns how many changed."""
    return sum(refresh(photo) for photo in photos.iterator(chunk_size=batch))
