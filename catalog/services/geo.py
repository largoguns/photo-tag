"""Photos on the map (spec section 5.15).

Scanned photos have no coordinates: the map shows the *locations* that an administrator
placed (Location.latitude/longitude), each with how many visible photos it has and a few
thumbnails. Thumbnails are the usual login-protected images.
"""

from django.db.models import Count, Q
from django.urls import reverse

from catalog.models import Location, Photo

PREVIEW_PHOTOS = 6


def _thumb(photo, key=""):
    return f"{reverse('photo_image', args=[photo.pk, 400])}?v={photo.image_version}{key}"


def map_locations(key=""):
    """[{id, name, locality, lat, lng, count, photos: [{id, thumb, url}]}] of the placed
    locations with at least one visible photo, most photographed first."""
    locations = list(
        Location.objects.filter(
            merged_into__isnull=True, latitude__isnull=False, longitude__isnull=False
        )
        .annotate(
            count=Count("photos", filter=Q(photos__discarded=False, photos__scan__reviewed=True))
        )
        .filter(count__gt=0)
        .order_by("-count", "name")
    )
    previews = {}
    photos = (
        Photo.objects.visible()
        .filter(location__in=locations)
        .order_by("location_id", "-date_value", "-pk")
        .only("pk", "location_id", "image_version")
    )
    for photo in photos:
        mine = previews.setdefault(photo.location_id, [])
        if len(mine) < PREVIEW_PHOTOS:
            mine.append(
                {
                    "id": photo.pk,
                    "thumb": _thumb(photo, key),
                    "url": reverse("photo_detail", args=[photo.pk]),
                }
            )
    # «Antes y ahora» (docs/spec/then-and-now.md): the newest one of each place.
    from catalog.models import NowPhoto

    then_now = {}
    for now in (
        NowPhoto.objects.filter(
            status=NowPhoto.Status.READY,
            photo__location__in=locations,
            photo__discarded=False,
            photo__scan__reviewed=True,
        )
        .select_related("photo")
        .order_by("-created_at")
    ):
        then_now.setdefault(
            now.photo.location_id,
            {
                "url": reverse("now_view", args=[now.photo_id]),
                "thumb": reverse("now_image", args=[now.pk, "share", "400"]),
            },
        )
    gallery = reverse("gallery")
    return [
        {
            "id": location.pk,
            "name": location.name,
            "locality": location.locality,
            "lat": location.latitude,
            "lng": location.longitude,
            "count": location.count,
            "photos": previews.get(location.pk, []),
            "gallery": f"{gallery}?location={location.pk}",
            "now": then_now.get(location.pk),
        }
        for location in locations
    ]


def unplaced():
    """Accepted locations still missing from the map (administration hint)."""
    return Location.objects.filter(
        merged_into__isnull=True, is_provisional=False, latitude__isnull=True
    )


def unplaced_count():
    return unplaced().count()
