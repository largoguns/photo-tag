"""Focal point of a photo: where to keep it when it is cropped to fit a box
(`object-fit: cover`), so faces are not cut (docs/spec/desktop-layout.md).

Face boxes are in pixels of the current image: rotations and re-crops move them
(scanner/services/rotation.py, recrop.py), so they are relative to photo.width/height.
"""

from catalog.models import Face, Photo
from catalog.services import vetoes

DEFAULT = (0.5, 0.4)  # a little above the centre, where faces usually are
SPREAD = 0.6  # a box wider or taller than this share of the photo: use the largest face
LOW, HIGH = 0.05, 0.95


def _clamp(value):
    return min(HIGH, max(LOW, value))


def point(faces, width, height):
    """(fx, fy) in 0..1 for `faces` [(x, y, w, h, identified), ...] of a width×height photo."""
    if not faces or not width or not height:
        return DEFAULT
    identified = [face for face in faces if face[4]]
    faces = identified or faces
    left = min(x for x, _y, _w, _h, _i in faces)
    top = min(y for _x, y, _w, _h, _i in faces)
    right = max(x + w for x, _y, w, _h, _i in faces)
    bottom = max(y + h for _x, y, _w, h, _i in faces)
    if (right - left) > SPREAD * width or (bottom - top) > SPREAD * height:
        x, y, w, h, _i = max(faces, key=lambda face: face[2] * face[3])
        left, top, right, bottom = x, y, x + w, y + h
    fx = (left + right) / 2 / width
    fy = ((top + bottom) / 2 - (bottom - top) / 4) / height
    return _clamp(fx), _clamp(fy)


def css(focal):
    """«42% 18%» for `object-position`."""
    fx, fy = focal
    return f"{round(fx * 100)}% {round(fy * 100)}%"


def focal_points(photos, user, sizes=None):
    """{pk: (fx, fy)} of `photos` (Photo objects or pks) for `user`: one query over their
    faces (plus one when `user` has vetoes, and one for the sizes of pks not in `sizes`)."""
    sizes = dict(sizes or {})
    pks = []
    for photo in photos:
        if isinstance(photo, Photo):
            sizes[photo.pk] = (photo.width, photo.height)
            pks.append(photo.pk)
        else:
            pks.append(photo)
    missing = [pk for pk in pks if pk not in sizes]
    if missing:
        for pk, width, height in Photo.objects.filter(pk__in=missing).values_list(
            "pk", "width", "height"
        ):
            sizes[pk] = (width, height)
    rows = list(
        Face.objects.filter(
            photo_id__in=pks,
            status__in=[Face.Status.ACTIVE, Face.Status.PROPOSED],
            ignored=False,
        ).values_list("pk", "photo_id", "x", "y", "w", "h", "person_id")
    )
    hidden = vetoes.hidden_among(user, [row[0] for row in rows]) if user is not None else set()
    by_photo = {}
    for pk, photo_id, x, y, w, h, person_id in rows:
        if pk not in hidden:
            by_photo.setdefault(photo_id, []).append((x, y, w, h, person_id is not None))
    return {pk: point(by_photo.get(pk, []), *sizes.get(pk, (0, 0))) for pk in pks}


def focal_point(photo, user):
    """(fx, fy) of one photo for `user`."""
    return focal_points([photo], user)[photo.pk]


def annotate(photos, user):
    """Set `focal` («42% 18%») on each Photo of `photos`, for templates; returns them."""
    photos = list(photos)
    points = focal_points(photos, user)
    for photo in photos:
        photo.focal = css(points[photo.pk])
    return photos
