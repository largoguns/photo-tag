"""Work the worker still has to apply to a photo's image: a crop, a rotation, filling its
corners again («Volver a rellenar», rounded-corners.md 4) or the reprocessing of its scan
(docs/spec/screens.md, «Mientras se aplica un recorte o un giro»).

While it is pending the photo is locked: the page shows it still and dimmed, and the actions
that change its image, faces or geometry are refused, because they would act on a geometry
about to change.
"""

from django.utils.translation import gettext as _

from catalog.models import Photo

CROP = "crop"
ROTATION = "rotation"
REPROCESS = "reprocess"
CORNERS = "corners"
REFILL_KEY = "refill"  # in Photo.corners: «Volver a rellenar» asked, for the worker


def pending(photo):
    """What is pending ("crop", "rotation", "corners", "reprocess") or ""."""
    if photo.pending_crop:
        return CROP
    if photo.pending_rotation:
        return ROTATION
    if (photo.corners or {}).get(REFILL_KEY):
        return CORNERS
    scan = getattr(photo, "scan", None)
    if scan is not None and scan.reprocess_requested:
        return REPROCESS
    return ""


def photo_busy(photo):
    return bool(pending(photo))


def busy_text(photo):
    """The line of the banner and of the overlay over the photo."""
    kind = pending(photo)
    if kind == CROP:
        if photo.corners_mode == Photo.CornersMode.FILL:
            return _("Aplicando el recorte y rellenando las esquinas…")
        return _("Aplicando el recorte…")
    if kind == ROTATION:
        return _("Aplicando el giro…")
    if kind == CORNERS:
        return _("Rellenando las esquinas…")
    if kind == REPROCESS:
        return _("Reprocesando el escaneo…")
    return ""


def done_text(kind):
    """The message shown once, when the work is done."""
    return {
        CROP: _("Recorte aplicado"),
        ROTATION: _("Giro aplicado"),
        CORNERS: _("Esquinas rellenadas"),
        REPROCESS: _("Escaneo reprocesado"),
    }.get(kind, "")


def filling_corners(photo):
    """The work being applied fills the photo's corners: its header chip says so."""
    kind = pending(photo)
    return kind == CORNERS or (kind == CROP and photo.corners_mode == Photo.CornersMode.FILL)


def refused_text():
    return _("Espera a que termine de aplicarse el recorte (o el giro) y vuelve a intentarlo.")
