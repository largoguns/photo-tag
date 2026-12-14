"""What the screens show of a photo's corners (docs/spec/rounded-corners.md, 4): the
chip of the photo header, its panel and «Ver sin rellenar»."""

import cv2
from django.utils.translation import gettext as _

from catalog.models import Photo

WARN_STATES = ("large", "face", "pending", "notice")


def shrink_text(shrink, future=False):
    """«Se quitan 32 px arriba e izquierda…»: the px «Recortar» takes off, by side (as it
    will be, for the editor's preview, with `future`)."""
    names = {
        "top": _("arriba"),
        "bottom": _("abajo"),
        "left": _("izquierda"),
        "right": _("derecha"),
    }
    by_px = {}
    for side in ("top", "bottom", "left", "right"):
        if shrink.get(side):
            by_px.setdefault(shrink[side], []).append(str(names[side]))
    parts = [
        _("%(px)s px %(sides)s") % {"px": px, "sides": _join(sides)} for px, sides in by_px.items()
    ]
    if len(by_px) == 1 and len(next(iter(by_px.values()))) == 4:
        parts = [_("%(px)s px por cada lado") % {"px": next(iter(by_px))}]
    if future:
        text = _("Se quitarán %(parts)s por las esquinas redondeadas.")
    else:
        text = _("Se han quitado %(parts)s por las esquinas redondeadas.")
    return text % {"parts": _join(parts)}


def _join(items):
    """«a», «a y b», «a, b y c»."""
    items = [str(item) for item in items]
    if len(items) < 2:
        return "".join(items)
    values = {"items": ", ".join(items[:-1]), "last": items[-1]}
    if items[-1].lower().startswith(("i", "hi")):  # «arriba e izquierda»
        return _("%(items)s e %(last)s") % values
    return _("%(items)s y %(last)s") % values


def summary(photo):
    """For the photo's information (administrators): None when there is nothing to say."""
    from scanner.services import recrop

    info = photo.corners or {}
    if not photo.crop_rect or not photo.crop_rect.get("w") or photo.crop_quad:
        return None
    if not (info.get("rounded") or info.get("large") or info.get("filled_with")):
        return None  # square corners: nothing is treated, no chip (fix-recrop-corner-shrink.md)
    shrink = info.get("shrink") or {}
    if not isinstance(shrink, dict):  # before the shrink was per side
        shrink = dict.fromkeys(("left", "right", "top", "bottom"), shrink)
    pending = info.get("filled_with") == "pending"  # waiting for LaMa (corners.PENDING)
    filled = bool(info.get("filled_with")) and not pending
    data = {
        "mode": photo.corners_mode,
        "filled": filled,
        "radius": info.get("radius"),
        "rounded": info.get("rounded") or 0,
        "large": bool(info.get("large")),
        "face": bool(info.get("face")),
        "shrink": shrink,
        "notice": info.get("notice") == "crop_too_much",  # corners.NOTICE_TOO_MUCH
        "pending": pending,
        # Offering the other modes only makes sense where the lid is looked for.
        "can_switch": bool(info.get("rounded")) and recrop.corners_apply(photo),
        "unfilled": filled and photo.corners_mode == Photo.CornersMode.FILL,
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
    """The chip's two words, its tone, and the panel's title, detail line and warning."""
    state = data["state"]
    label = {
        "large": _("Revisa el recorte"),
        "face": _("Esquina sobre una cara"),
        "pending": _("Esquinas sin rellenar"),
        "crop": _("Esquinas recortadas"),
        "filled": _("Esquinas rellenadas"),
        "notice": _("Esquinas sin recortar"),
        "keep": _("Esquinas sin tocar"),
    }[state]
    if data["large"]:
        title = _(
            "Hay mucho fondo dentro del recorte: no se han rellenado las esquinas. "
            "Revisa el recorte."
        )
    elif data["pending"]:
        title = _("Esquinas pendientes de rellenar: falta el modelo de la IA local")
    elif data["notice"]:
        title = _(
            "Recortar las esquinas quitaba demasiado: se han dejado como están. Puedes rellenarlas."
        )
    elif data["mode"] == Photo.CornersMode.KEEP:
        title = _("Las esquinas redondeadas se han dejado como están.")
    elif data["mode"] == Photo.CornersMode.CROP:
        title = _("Las esquinas se recortan en vez de rellenarse.")
    elif data["radius"]:
        title = _("Esquinas redondeadas rellenadas")
    else:
        title = _("Bordes rellenados")
    detail = ""
    if data["mode"] == Photo.CornersMode.CROP:
        if any(data["shrink"].values()):
            detail = shrink_text(data["shrink"])
    elif data["filled"]:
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
    if data["notice"]:
        return "notice"
    if data["mode"] == Photo.CornersMode.CROP:
        return "crop"
    if data["filled"]:
        return "filled"
    if data["mode"] == Photo.CornersMode.KEEP:
        return "keep"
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


PREVIEW_SIDE = 800  # the cut is reduced to this long side for «Recortar»'s preview

# Unturned side → the side it is shown on, for each clockwise turn of the photo.
_VIEW_SIDES = {
    0: {"left": "left", "right": "right", "top": "top", "bottom": "bottom"},
    90: {"left": "top", "top": "right", "right": "bottom", "bottom": "left"},
    180: {"left": "right", "top": "bottom", "right": "left", "bottom": "top"},
    270: {"left": "bottom", "top": "left", "right": "top", "bottom": "right"},
}


def view_shrink(shrink, rotation):
    """{left, right, top, bottom} of the unturned photo → as the editor shows it."""
    sides = _VIEW_SIDES[rotation % 360]
    return {sides[side]: value for side, value in shrink.items()}


def corners_preview(photo, box, angle):
    """What «Recortar» would take off the box being drawn (fix-recrop-corner-shrink.md, 3),
    from the scan's preview reduced to PREVIEW_SIDE: {rounded, shrink: {l, r, t, b} in scan
    px (unturned), view (the same as shown), gaps, too_much, bed_strip}, or None without a
    preview. Raises recrop.CropError for a box outside the scan."""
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
    margin = recrop.inset(photo) * scale
    gaps, shrink = corners.crop_shrink(raw, margin, cropping.lid_reference(preview))
    shrink = {side: round(value / scale) for side, value in shrink.items()}
    visible = (rect["w"] - 2 * recrop.inset(photo), rect["h"] - 2 * recrop.inset(photo))
    view = view_shrink(shrink, photo.rotation)
    return {
        "text": shrink_text(view, future=True) if any(shrink.values()) else "",
        "warning": _("Recortar quitaría demasiado: mejor Rellenar o Dejar."),
        "rounded": gaps.rounded,
        "shrink": {side[0]: value for side, value in shrink.items()},
        "view": view,
        "gaps": len(gaps.regions),
        "too_much": gaps.rounded > 0 and corners.too_much(shrink, visible),
        "bed_strip": corners.bed_strip(gaps),
    }


def default_mode(photo):
    """The editor's mode when the box has rounded corners: the photo's own if it had them
    already, otherwise «Rellenar» with the local AI or «Dejar» without it."""
    from scanner.services import corners

    if (photo.corners or {}).get("rounded"):
        return photo.corners_mode
    return Photo.CornersMode.FILL if corners.lama_available() else Photo.CornersMode.KEEP
