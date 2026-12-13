"""Vetoed persons: people a user does not want to see (docs/spec/vetoes.md).

A veto only affects the user who makes it. For them the person leaves the tree, the
lists, the quiz and their videos, and every face identified (or proposed) as that
person is blurred in the images they are served. Writing data is never filtered:
validations and the export see everyone.
"""

from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Q
from django.utils.translation import gettext as _
from PIL import Image, ImageDraw, ImageFilter

from accounts.services import audit
from catalog.models import Face, Person, PersonVeto, Proposal

CACHE_ATTR = "_vetoed_person_ids"
MARGIN = 0.35  # room around the face box (hair, ears), relative to its size
BLUR = 0.25  # blur radius relative to the size of the blurred area
FEATHER = 0.08  # soft edge of the ellipse, relative to its size


def vetoed_ids(user):
    """Pks of the persons `user` has vetoed, read once per request."""
    if user is None or not getattr(user, "is_authenticated", False):
        return frozenset()
    if not getattr(user, "veto_version", 0):
        return frozenset()  # never vetoed anyone: no query
    cached = getattr(user, CACHE_ATTR, None)
    if cached is None:
        cached = frozenset(PersonVeto.objects.filter(user=user).values_list("person_id", flat=True))
        setattr(user, CACHE_ATTR, cached)
    return cached


def is_vetoed(user, person):
    return person is not None and person.pk in vetoed_ids(user)


def hide(queryset, user, field="pk"):
    """`queryset` without the rows whose `field` is a person vetoed by `user`."""
    ids = vetoed_ids(user)
    return queryset.exclude(**{f"{field}__in": ids}) if ids else queryset


def vetoed_user_ids(user):
    """Users of the app linked to persons `user` vetoed (left out of the ranking)."""
    ids = vetoed_ids(user)
    if not ids:
        return set()
    return set(
        Person.objects.filter(pk__in=ids, user__isnull=False).values_list("user_id", flat=True)
    )


def image_key(user):
    """Suffix of image URLs: changes with every veto, so cached images are not reused."""
    version = getattr(user, "veto_version", 0) if user is not None else 0
    return f"-k{version}" if version else ""


def vetoed_persons(user):
    return [veto.person for veto in PersonVeto.objects.filter(user=user).select_related("person")]


def _changed(user):
    get_user_model().objects.filter(pk=user.pk).update(veto_version=F("veto_version") + 1)
    user.refresh_from_db(fields=["veto_version"])
    if hasattr(user, CACHE_ATTR):
        delattr(user, CACHE_ATTR)


@transaction.atomic
def veto(user, person):
    """`user` stops seeing `person`. Returns False if it was already vetoed."""
    person = person.resolved()
    if person.user_id and person.user_id == user.pk:
        raise ValidationError(_("No puedes vetarte a ti mismo."))
    created = PersonVeto.objects.get_or_create(user=user, person=person)[1]
    if created:
        from catalog.services import placeholders

        placeholders.forget_hints(person)
        _changed(user)
        audit.log(user, "person.veto", person, name=person.shown_name)
    return created


@transaction.atomic
def lift(user, person):
    """`user` sees `person` again. Returns False if there was no veto."""
    deleted = PersonVeto.objects.filter(user=user, person=person).delete()[0]
    if deleted:
        _changed(user)
        audit.log(user, "person.unveto", person, name=person.shown_name)
    return bool(deleted)


def move_on_merge(source, target):
    """Vetoes of a merged person go to the surviving one (once per user)."""
    for veto_row in PersonVeto.objects.filter(person=source):
        if PersonVeto.objects.filter(user_id=veto_row.user_id, person=target).exists():
            veto_row.delete()
        else:
            veto_row.person = target
            veto_row.save(update_fields=["person"])


# ---------------------------------------------------------------------------
# Blurred faces
# ---------------------------------------------------------------------------


def faces_to_blur(user, photo):
    """Face boxes (x, y, w, h in photo pixels) of `photo` that `user` must not see.

    Faces whose accepted person is vetoed, and faces with an open identity proposal
    naming a vetoed person.
    """
    ids = vetoed_ids(user)
    if not ids:
        return []
    faces = (
        Face.objects.filter(photo_id=photo.pk)
        .exclude(status__in=[Face.Status.REMOVED, Face.Status.REJECTED])
        .filter(
            Q(person_id__in=ids)
            | Q(
                proposals__status=Proposal.Status.OPEN,
                proposals__kind=Proposal.Kind.FACE_IDENTITY,
                proposals__person_id__in=ids,
            )
        )
        .distinct()
    )
    return [(face.x, face.y, face.w, face.h) for face in faces]


def hidden_face_ids(user, faces):
    """Pks among `faces` (with person and open proposals loaded) to hide from `user`."""
    ids = vetoed_ids(user)
    if not ids:
        return set()
    hidden = set()
    for face in faces:
        if face.person_id in ids:
            hidden.add(face.pk)
            continue
        proposals = getattr(face, "identity_proposals", None)
        if proposals is None:
            proposals = face.proposals.filter(
                status=Proposal.Status.OPEN, kind=Proposal.Kind.FACE_IDENTITY
            )
        if any(proposal.person_id in ids for proposal in proposals):
            hidden.add(face.pk)
    return hidden


def hidden_among(user, face_ids):
    """Pks among `face_ids` that `user` must not see: faces of a vetoed person or with an
    open identity proposal naming one (the ones `face_image` blurs)."""
    ids = vetoed_ids(user)
    face_ids = {pk for pk in face_ids if pk}
    if not ids or not face_ids:
        return set()
    return set(
        Face.objects.filter(pk__in=face_ids)
        .filter(
            Q(person_id__in=ids)
            | Q(
                proposals__status=Proposal.Status.OPEN,
                proposals__kind=Proposal.Kind.FACE_IDENTITY,
                proposals__person_id__in=ids,
            )
        )
        .values_list("pk", flat=True)
    )


def blur(image, boxes, photo_width):
    """Copy of the Pillow `image` with the face `boxes` (photo pixels) blurred away.

    `image` may be a thumbnail: boxes are scaled by image width / photo width. The
    ellipse covers the face plus MARGIN; the area around it leaves room for the soft
    edge to fade out, so no straight line shows.
    """
    image = image.convert("RGB")
    scale = image.width / photo_width if photo_width else 1.0
    for x, y, w, h in boxes:
        x0, y0 = (x - MARGIN * w) * scale, (y - MARGIN * h) * scale
        x1, y1 = (x + w + MARGIN * w) * scale, (y + h + MARGIN * h) * scale
        size = max(x1 - x0, y1 - y0)
        if size < 2:
            continue
        feather = max(1.0, FEATHER * size)
        pad = 3 * feather
        left, top = max(0, round(x0 - pad)), max(0, round(y0 - pad))
        right, bottom = min(image.width, round(x1 + pad)), min(image.height, round(y1 + pad))
        if right - left < 2 or bottom - top < 2:
            continue
        region = image.crop((left, top, right, bottom))
        # Shrinking first removes every feature; the blur then hides the blocks.
        tiny = region.resize((max(1, round(region.width / 12)), max(1, round(region.height / 12))))
        veiled = tiny.resize(region.size, Image.BILINEAR).filter(
            ImageFilter.GaussianBlur(max(2, BLUR * size / 4))
        )
        mask = Image.new("L", region.size, 0)
        ImageDraw.Draw(mask).ellipse((x0 - left, y0 - top, x1 - left, y1 - top), fill=255)
        mask = mask.filter(ImageFilter.GaussianBlur(feather))
        region.paste(veiled, (0, 0), mask)
        image.paste(region, (left, top))
    return image


def blurred_jpeg(path, boxes, photo_width, quality=90):
    """JPEG bytes of the image at `path` with `boxes` blurred."""
    with Image.open(path) as source:
        result = blur(source, boxes, photo_width)
    buffer = BytesIO()
    result.save(buffer, "JPEG", quality=quality)
    return buffer.getvalue()


def person_hidden(user, person):
    """True when `person` (or the person it was merged into) is vetoed by `user`."""
    return person is not None and is_vetoed(user, person.resolved())
