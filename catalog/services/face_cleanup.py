"""«Limpiar caras»: quit every detected face of a photo except the ones that matter.

To quit a face is to ignore it (`Face.ignored`, docs/spec/delete-persons.md), the same as
«No sugerir esta cara»: not deleted, resolved, never suggested and not drawn on the photo.
Faces with a person and faces drawn by hand still waiting for their vote (PROPOSED) are
always kept. «Deshacer» un-ignores exactly the faces of one cleanup, for its author, for
a few minutes; later they are recovered from Actividad → «Caras quitadas».
"""

from datetime import timedelta

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from accounts.models import AuditLog
from accounts.services import audit
from catalog.models import Face

ACTION = "faces.clean"
UNDO_ACTION = "faces.clean_undo"
UNDO_MINUTES = 10
QUICK_LARGEST = 6  # «Las N más grandes»
MIN_FACES = 2  # «Mejorar ▾» → «Limpiar caras» from this many faces with no person


def candidates(photo):
    """The faces a cleanup can quit: active, with no person, not ignored (PROPOSED faces
    have another status)."""
    return photo.faces.filter(status=Face.Status.ACTIVE, person__isnull=True, ignored=False)


def notice_count(photo, user):
    """Faces for the «N caras detectadas · Limpiar caras» chip: 0 when it is not shown
    (not an administrator, or no more than FACES_CLEANUP_THRESHOLD)."""
    if not getattr(user, "is_catalog_admin", False):
        return 0
    count = candidates(photo).count()
    return count if count > settings.FACES_CLEANUP_THRESHOLD else 0


def can_clean(photo, user):
    return getattr(user, "is_catalog_admin", False) and candidates(photo).count() >= MIN_FACES


def area(face):
    return face.w * face.h


def grid(faces):
    """The mode's faces (the photo page's, numbered), largest first. Each one says whether
    it can be toggled: faces with a person or PROPOSED are always kept."""
    ordered = sorted(faces, key=lambda face: (-area(face), face.pk))
    for face in ordered:
        face.clean_locked = bool(face.person_id) or face.status != Face.Status.ACTIVE
    toggleable = [face for face in ordered if not face.clean_locked]
    return {
        "faces": ordered,
        "detected": len(ordered),
        "toggleable": len(toggleable),
        "kept": len(ordered) - len(toggleable),
        "largest": min(QUICK_LARGEST, len(toggleable)),
    }


@transaction.atomic
def clean(user, photo, keep_ids):
    """Ignore every candidate face of `photo` not in `keep_ids`, in one update, then
    refresh the photo's status once. Returns the audit entry (its id is «Deshacer»'s)."""
    from catalog.services.voting import refresh_photo_status

    if not getattr(user, "is_catalog_admin", False):
        raise PermissionDenied
    keep = {int(pk) for pk in keep_ids if str(pk).isdigit()}
    faces = candidates(photo).select_for_update()
    ids = sorted(faces.values_list("pk", flat=True))
    quit_ids = [pk for pk in ids if pk not in keep]
    kept_ids = [pk for pk in ids if pk in keep]
    if not quit_ids:
        raise ValidationError(_("No hay caras que quitar."))
    Face.objects.filter(pk__in=quit_ids).update(
        ignored=True, ignored_by=user, ignored_at=timezone.now()
    )
    refresh_photo_status(photo)
    return audit.log(user, ACTION, photo, ignored=quit_ids, kept=kept_ids)


def undoable(user, photo, entry_id):
    """The audit entry of a cleanup «Deshacer» may still undo, or None."""
    if not str(entry_id).isdigit():
        return None
    entry = AuditLog.objects.filter(
        pk=int(entry_id),
        action=ACTION,
        target_type=photo._meta.label_lower,
        target_id=str(photo.pk),
    ).first()
    if entry is None or entry.user_id != user.pk or entry.details.get("undone"):
        return None
    if timezone.now() - entry.created_at > timedelta(minutes=UNDO_MINUTES):
        return None
    return entry


@transaction.atomic
def undo(user, photo, entry_id):
    """«Deshacer»: un-ignore exactly the faces of that cleanup that are still ignored.
    Only its author, only for UNDO_MINUTES. Returns how many came back."""
    from catalog.services.voting import refresh_photo_status

    entry = undoable(user, photo, entry_id)
    if entry is None:
        raise PermissionDenied
    faces = photo.faces.filter(pk__in=entry.details.get("ignored", []), ignored=True)
    ids = sorted(faces.values_list("pk", flat=True))
    Face.objects.filter(pk__in=ids).update(ignored=False, ignored_by=None, ignored_at=None)
    refresh_photo_status(photo)
    entry.details = {**entry.details, "undone": True}
    entry.save(update_fields=["details"])
    audit.log(user, UNDO_ACTION, photo, faces=ids, entry=entry.pk)
    return len(ids)


def too_late_text():
    return _("Ya no se puede deshacer. Recupéralas desde Actividad → «Caras quitadas».")


def restore_all(user, photo):
    """«Recuperar todas» of «Caras quitadas»: unignore_face for each (same audit)."""
    from catalog.services.person_deletion import unignore_face

    faces = list(photo.faces.filter(ignored=True, person__isnull=True))
    for face in faces:
        unignore_face(user, face)
    return len(faces)
