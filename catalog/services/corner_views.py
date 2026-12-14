"""What the screens show of a photo's corners (docs/spec/rounded-corners.md, 4): the
chip of the photo header, its panel and «Ver sin rellenar»."""

import cv2
from django.utils.translation import gettext as _

from catalog.models import Photo

WARN_STATES = ("large", "face", "pending")


def summary(photo):
    """For the photo's information (administrators): None when there is nothing to say."""
    from scanner.services import recrop

    info = photo.corners or {}
    if not photo.crop_rect or not photo.crop_rect.get("w") or photo.crop_quad:
        return None
    if not (info.get("rounded") or info.get("large") or info.get("filled_with")):
        return None  # square corners: nothing is treated, no chip (fix-recrop-corner-shrink.md)
    pending = info.get("filled_with") == "pending"  # waiting for LaMa (corners.PENDING)
    filled = bool(info.get("filled_with")) and not pending
    fill_mode = photo.corners_mode == Photo.CornersMode.FILL
    rect_crop = recrop.corners_apply(photo)
    data = {
        "mode": photo.corners_mode,
        "filled": filled,
        "radius": info.get("radius"),
        "rounded": info.get("rounded") or 0,
        "large": bool(info.get("large")),
        "face": bool(info.get("face")),
        "pending": pending,
        # Filling is only ever on demand (fix-corners-on-demand-checkbox.md): one action,
        # «Rellenar con IA» where it looks rounded, «Quitar relleno» where it is filled.
        "can_fill": rect_crop
        and not fill_mode
        and bool(info.get("rounded"))
        and not info.get("large"),
        "can_unfill": rect_crop and fill_mode and (filled or pending),
        "unfilled": filled and fill_mode,
        "method": info.get("filled_with") or "",
        "lama": info.get("filled_with") == "lama",  # corners.LAMA
    }
    data["state"] = _state(data)
    if not data["state"]:
        return None  # nothing to say: no chip
    data["can_refill"] = can_refill(photo, data)
    data["has_versions"] = data["can_refill"] and photo.variants.exists()
    data.update(_texts(data))
    return data


def _texts(data):
    """The chip's words, its tone, and the panel's title, detail line and warning."""
    state = data["state"]
    label = {
        "large": _("Revisa el recorte"),
        "face": _("Esquina sobre una cara"),
        "pending": _("Esquinas sin rellenar"),
        "filled": _("Esquinas rellenadas"),
        "rounded": _("Parece que tiene esquinas redondeadas"),
    }[state]
    if data["large"]:
        title = _(
            "Hay mucho fondo dentro del recorte: no se han rellenado las esquinas. "
            "Revisa el recorte."
        )
    elif data["pending"]:
        title = _("Esquinas pendientes de rellenar: falta el modelo de la IA local")
    elif not data["filled"]:
        title = _("Solo se rellenan si lo pides: se deja el recuadro tal cual.")
    elif data["radius"]:
        title = _("Esquinas redondeadas rellenadas")
    else:
        title = _("Bordes rellenados")
    detail = ""
    if data["filled"]:
        how = (
            _("rellenadas con la IA del NAS")
            if data["lama"]
            else _("rellenadas con un método anterior (%(method)s)") % {"method": data["method"]}
        )
        if data["radius"]:
            detail = _("Radio %(radius)s px · %(how)s") % {"radius": data["radius"], "how": how}
        else:
            detail = how[:1].upper() + how[1:]
    warning = _("Una esquina rellenada toca una cara: revísala") if data["face"] else ""
    return {
        "label": label,
        "tone": "warn" if state in WARN_STATES else "info",
        "title": title,
        "detail": detail,
        "warning": warning,
    }


def _state(data):
    """The chip of the photo header (change-photo-notices-chips.md): the first that applies."""
    if data["large"]:
        return "large"
    if data["face"] and data["filled"]:
        return "face"
    if data["pending"]:
        return "pending"
    if data["filled"]:
        return "filled"
    if data["rounded"]:
        return "rounded"
    return ""


def can_refill(photo, data):
    """«Volver a rellenar»: filled by an older detection, or waiting for LaMa while it is
    there."""
    from scanner.services import corner_jobs, corners

    if data["pending"]:
        return corners.lama_available()
    return corner_jobs.old_corners(photo.pk).exists()


def unfilled_jpeg(photo):
    """The crop before filling its corners, from the scan's preview (JPEG bytes), or None
    without a preview."""
    from scanner.services import images, recrop

    scan = photo.scan
    path = images.preview_path(scan.sha256)
    if not path.is_file() or not scan.width or not photo.crop_rect.get("w"):
        return None
    preview = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if preview is None:
        return None
    scale = preview.shape[1] / scan.width
    rect = photo.crop_rect
    scaled = {
        "cx": rect["cx"] * scale,
        "cy": rect["cy"] * scale,
        "w": rect["w"] * scale,
        "h": rect["h"] * scale,
        "angle": rect["angle"],
    }
    image = recrop.cut(preview, scaled, recrop.inset(photo) * scale, photo.rotation)
    ok, buffer = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 90])
    return buffer.tobytes() if ok else None


PREVIEW_SIDE = 800  # the box is reduced to this long side to look for rounded corners


def box_rounded(photo, box, angle):
    """How many rounded corners the box being saved has (fix-corners-on-demand-checkbox.md,
    2), from the scan's preview reduced to PREVIEW_SIDE; None without a preview (the worker
    decides then). Raises recrop.CropError for a box outside the scan."""
    from scanner.services import corners, cropping, images, recrop

    rect = recrop.new_rect(photo, box, angle)
    scan = photo.scan
    path = images.preview_path(scan.sha256)
    if not path.is_file() or not scan.width:
        return None
    preview = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if preview is None:
        return None
    scale = preview.shape[1] / scan.width
    scale *= min(1.0, PREVIEW_SIDE / (max(rect["w"], rect["h"]) * scale))
    if scale != preview.shape[1] / scan.width:
        size = (round(scan.width * scale), round(scan.height * scale))
        preview = cv2.resize(preview, size, interpolation=cv2.INTER_AREA)
    scaled = {
        "cx": rect["cx"] * scale,
        "cy": rect["cy"] * scale,
        "w": rect["w"] * scale,
        "h": rect["h"] * scale,
        "angle": rect["angle"],
    }
    raw = recrop.cut(preview, scaled, 0, 0)
    return corners.find_gaps(raw, cropping.lid_reference(preview)).rounded
