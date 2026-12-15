"""Cover of a detail page: a mosaic with the best photos (docs/spec/event-detail-redesign.md)."""

from dataclasses import dataclass

from django.urls import reverse

COVER_PHOTOS = 4


@dataclass(frozen=True)
class CoverImage:
    photo: object
    src: str  # the large thumbnail (1600): the first tile spans two rows
    small: str  # the gallery thumbnail (400), for srcset
    medium: str = ""  # the 800 thumbnail, for srcset
    focal: str = "50% 40%"  # object-position that keeps the faces (catalog/services/focal.py)

    @property
    def portrait(self):
        return self.photo.height > self.photo.width

    @property
    def srcset(self):
        width = self.photo.width
        middle = f"{self.medium} {min(800, width)}w, " if self.medium else ""
        return f"{self.small} {min(400, width)}w, {middle}{self.src} {min(1600, width)}w"


def cover_photos(photos, limit=COVER_PHOTOS, first=None):
    """Up to `limit` photos for the cover, best first: sharp, with identified faces and
    large (videos.services.photos.score), no near-identical copies and not all of one scan.

    `photos` should be annotated with `identified_faces` (the event selection is).
    `first`: a photo that leads the cover (the memory of the day it was opened from,
    docs/spec/home.md); the rest is the usual cover without it.
    """
    from videos.services import photos as video_photos

    photos = list(photos)
    if limit <= 0 or not (photos or first):
        return []
    chosen = []
    if photos:
        scores = video_photos.score(photos)
        kept, _dropped = video_photos.without_duplicates(photos, scores)
        chosen = video_photos.pick_varied(kept, scores, limit)
        chosen = sorted(chosen, key=lambda p: (-scores.get(p.pk, 0), p.pk))
    if first is None:
        return chosen
    rest = [photo for photo in chosen if photo.pk != first.pk]
    return [first, *rest[: limit - 1]]


def cover_images(photos, user):
    """CoverImage of each photo: the version shown by default (the newest colour version,
    else the restored one, else the original), always through the session-protected views."""
    from catalog import presenters
    from catalog.models import PhotoVariant
    from catalog.services import focal

    photos = list(photos)
    points = focal.focal_points(photos, user)
    ids = [photo.pk for photo in photos]
    colorized, restored = {}, {}
    variants = PhotoVariant.objects.filter(
        photo_id__in=ids, kind__in=[PhotoVariant.Kind.COLORIZED, PhotoVariant.Kind.RESTORED]
    ).order_by("created_at", "pk")
    for variant in variants:  # oldest first: the newest colour version of each photo stays
        if variant.kind == PhotoVariant.Kind.COLORIZED:
            colorized[variant.photo_id] = variant
        else:
            restored.setdefault(variant.photo_id, variant)
    images = []
    for photo in photos:
        variant = colorized.get(photo.pk) or restored.get(photo.pk)
        if variant is None:
            name = "photo_image"
        else:
            name = (
                "color_image" if variant.kind == PhotoVariant.Kind.COLORIZED else "restored_image"
            )
        version = presenters.image_version(photo, user, variant)
        urls = {
            size: f"{reverse(name, args=[photo.pk, size])}?v={version}"
            for size in ("400", "800", "1600")
        }
        images.append(
            CoverImage(
                photo=photo,
                src=urls["1600"],
                small=urls["400"],
                medium=urls["800"],
                focal=focal.css(points[photo.pk]),
            )
        )
    return images
