"""What the screens show of a photo's corners (docs/spec/rounded-corners.md, 4): the
summary in the photo's information and «Ver sin rellenar»."""

import cv2

from catalog.models import Photo


def summary(photo):
    """For the photo's information (administrators): None when there is nothing to say."""
    from scanner.services import recrop

    info = photo.corners or {}
    if not photo.crop_rect or not photo.crop_rect.get("w") or photo.crop_quad:
        return None
    pending = info.get("filled_with") == "pending"  # waiting for LaMa (corners.PENDING)
    filled = bool(info.get("filled_with")) and not pending
    return {
        "mode": photo.corners_mode,
        "filled": filled,
        "radius": info.get("radius"),
        "rounded": info.get("rounded") or 0,
        "large": bool(info.get("large")),
        "face": bool(info.get("face")),
        "shrink": info.get("shrink") or 0,
        "pending": pending,
        # Offering the other mode only makes sense where the lid is looked for.
        "can_switch": bool(info) and recrop.corners_apply(photo),
        "unfilled": filled and photo.corners_mode == Photo.CornersMode.FILL,
    }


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
