"""Manual crop adjustment: requested from the web editor, applied by the worker.

Geometry: a photo is the rotated rectangle `crop_rect` of its scan ({cx, cy, w, h, angle},
OpenCV convention), shrunk by an inset and turned clockwise by `rotation` (0/90/180/270).
A scan point P and a point (u, v) relative to the rectangle centre are related by
P = c + R(angle)·(u, v). The editor works in "view" coordinates: pixels of the photo as it
is shown (already turned), and may extend beyond it to recover what was cut off.

A crop may instead be a free quadrilateral (`crop_quad`, perspective mode: a phone photo
of a print). Internally every crop is handled as the quadrilateral of its visible part and
a homography between it and the photo, so faces follow any kind of change.
"""

import logging
import math

import cv2
import numpy as np
from django.db import transaction
from django.utils import timezone

from accounts.services import audit
from catalog.models import Face, Photo, Proposal
from catalog.services.voting import refresh_photo_status
from scanner.services import color, cropping, dedupe, images, orientation, pipeline

logger = logging.getLogger("scanner")

MAX_STRAIGHTEN = 10.0  # degrees, either way, from the current angle
MIN_SIDE = 64  # photo pixels
BOUNDS_TOLERANCE = 2.0  # scan pixels


class CropError(ValueError):
    """The requested crop is not valid (too small, outside the scan, too rotated)."""


def _rect(photo, rect=None):
    rect = rect or photo.crop_rect
    return (rect["cx"], rect["cy"]), (rect["w"], rect["h"]), rect["angle"]


def unrotated_size(photo):
    """Width and height of the photo before its 90° turns."""
    if photo.rotation % 180:
        return photo.height, photo.width
    return photo.width, photo.height


def inset(photo):
    """Margin trimmed on each side after warping (0 for single photos)."""
    (_, _), (w, _), _ = _rect(photo)
    return max(0.0, (w - unrotated_size(photo)[0]) / 2)


def _unturn(x, y, rotation, width, height):
    """View point → point of the unturned photo. width/height: view size."""
    rotation %= 360
    if rotation == 90:
        return y, width - x
    if rotation == 180:
        return width - x, height - y
    if rotation == 270:
        return height - y, x
    return x, y


def _turn(x, y, rotation, width, height):
    """Point of the unturned photo → view point. width/height: unturned size."""
    rotation %= 360
    if rotation == 90:
        return height - y, x
    if rotation == 180:
        return width - x, height - y
    if rotation == 270:
        return y, width - x
    return x, y


def _rotate(u, v, degrees):
    r = math.radians(degrees)
    return u * math.cos(r) - v * math.sin(r), u * math.sin(r) + v * math.cos(r)


def view_to_scan(photo, x, y, angle=None, rect=None):
    """Scan point shown at view point (x, y) when the photo is straightened to `angle`."""
    (cx, cy), (w, h), current = _rect(photo, rect)
    angle = current if angle is None else angle
    ux, uy = _unturn(x, y, photo.rotation, photo.width, photo.height)
    margin = inset(photo)
    du, dv = _rotate(ux + margin - w / 2, uy + margin - h / 2, angle)
    return cx + du, cy + dv


def scan_to_view(rect, margin, rotation, X, Y):
    """View point of scan point (X, Y) for a photo cut from `rect` (crop_rect dict)."""
    cx, cy, w, h, angle = rect["cx"], rect["cy"], rect["w"], rect["h"], rect["angle"]
    u, v = _rotate(X - cx, Y - cy, -angle)
    width, height = w - 2 * margin, h - 2 * margin
    return _turn(u + w / 2 - margin, v + h / 2 - margin, rotation, width, height)


def new_rect(photo, box, angle):
    """Scan rectangle for the view box (x0, y0, x1, y1) straightened to `angle`."""
    x0, y0, x1, y1 = box
    (_, _), (_, _), current = _rect(photo)
    if abs(angle - current) > MAX_STRAIGHTEN + 0.01 or abs(angle) >= 45:
        raise CropError("Angle out of range")
    if x1 - x0 < MIN_SIDE or y1 - y0 < MIN_SIDE:
        raise CropError("Crop too small")
    cx, cy = view_to_scan(photo, (x0 + x1) / 2, (y0 + y1) / 2, angle)
    width, height = x1 - x0, y1 - y0
    if photo.rotation % 180:
        width, height = height, width
    margin = 2 * inset(photo)
    rect = {
        "cx": round(cx, 1),
        "cy": round(cy, 1),
        "w": round(width + margin, 1),
        "h": round(height + margin, 1),
        "angle": round(angle, 2),
    }
    _check_inside(photo.scan, rect, inset(photo))
    return rect


def _check_inside(scan, rect, margin):
    """The visible part (the rectangle minus the trimmed inset) must lie on the scan."""
    if not scan.width or not scan.height:
        return  # size unknown until the preview exists; the editor needs it anyway
    tolerance = BOUNDS_TOLERANCE
    visible = {**rect, "w": rect["w"] - 2 * margin, "h": rect["h"] - 2 * margin}
    for x, y in _corners(visible):
        if not (-tolerance <= x <= scan.width + tolerance):
            raise CropError("Crop outside the scan")
        if not (-tolerance <= y <= scan.height + tolerance):
            raise CropError("Crop outside the scan")


def _corners(rect):
    cx, cy, w, h, angle = rect["cx"], rect["cy"], rect["w"], rect["h"], rect["angle"]
    for u, v in ((-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2)):
        du, dv = _rotate(u, v, angle)
        yield cx + du, cy + dv


def rect_quad(rect, margin):
    """Corners (TL, TR, BR, BL of the unturned photo) of the visible part of a rectangle."""
    visible = {**rect, "w": rect["w"] - 2 * margin, "h": rect["h"] - 2 * margin}
    return [list(point) for point in _corners(visible)]


def quad_size(quad):
    """Output size of a quadrilateral: its longest top/bottom and left/right sides."""
    tl, tr, br, bl = (np.asarray(p, dtype=float) for p in quad)
    width = max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl))
    height = max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr))
    return max(1, round(width)), max(1, round(height))


def crop_geometry(crop, margin):
    """(quad, (width, height) of the unturned photo) for a crop: rectangle or {"quad": ...}."""
    if "quad" in crop:
        return crop["quad"], quad_size(crop["quad"])
    size = (max(1, round(crop["w"] - 2 * margin)), max(1, round(crop["h"] - 2 * margin)))
    return rect_quad(crop, margin), size


def photo_geometry(photo):
    """Quad and unturned size of the photo as it is now."""
    if photo.crop_quad:
        return photo.crop_quad, unrotated_size(photo)
    return rect_quad(photo.crop_rect, inset(photo)), unrotated_size(photo)


def _homography(quad, size):
    """Unturned photo pixel → scan pixel."""
    width, height = size
    src = np.float32([[0, 0], [width, 0], [width, height], [0, height]])
    return cv2.getPerspectiveTransform(src, np.float32(quad))


def _project(matrix, x, y):
    px, py, pw = matrix @ np.array([x, y, 1.0])
    return px / pw, py / pw


def to_scan(quad, size, rotation, x, y):
    """Scan point shown at view point (x, y) of a photo cut from `quad`."""
    width, height = size
    view_w, view_h = (height, width) if rotation % 180 else (width, height)
    return _project(_homography(quad, size), *_unturn(x, y, rotation, view_w, view_h))


def to_view(quad, size, rotation, X, Y):
    """View point of scan point (X, Y) for a photo cut from `quad`."""
    ux, uy = _project(np.linalg.inv(_homography(quad, size)), X, Y)
    return _turn(ux, uy, rotation, *size)


def view_order_to_photo(points, rotation):
    """Corners as seen on screen (TL, TR, BR, BL) → order of the unturned photo."""
    k = (rotation % 360) // 90
    return points[k:] + points[:k]


def photo_order_to_view(points, rotation):
    k = (rotation % 360) // 90
    return points[len(points) - k :] + points[: len(points) - k] if k else list(points)


def _cross(o, a, b):
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def new_quad(photo, view_points):
    """Validated perspective crop from 4 scan points given in on-screen order."""
    if len(view_points) != 4:
        raise CropError("Four corners are needed")
    points = [[float(x), float(y)] for x, y in view_points]
    # Clockwise on screen (y down) and convex: every turn has the same, positive sign.
    turns = [_cross(points[i], points[(i + 1) % 4], points[(i + 2) % 4]) for i in range(4)]
    if not all(turn > 0 for turn in turns):
        raise CropError("The corners do not form a convex quadrilateral")
    for i in range(4):
        a, b = np.asarray(points[i]), np.asarray(points[(i + 1) % 4])
        if np.linalg.norm(b - a) < MIN_SIDE:
            raise CropError("Crop too small")
    scan = photo.scan
    if scan.width and scan.height:
        for x, y in points:
            if not (-BOUNDS_TOLERANCE <= x <= scan.width + BOUNDS_TOLERANCE) or not (
                -BOUNDS_TOLERANCE <= y <= scan.height + BOUNDS_TOLERANCE
            ):
                raise CropError("Crop outside the scan")
    ordered = view_order_to_photo(points, photo.rotation)
    return {"quad": [[round(x, 1), round(y, 1)] for x, y in ordered]}


COVERED_SHARE = 0.8  # of the other photo's area


def _polygon(photo):
    if not photo.crop_quad and not photo.crop_rect.get("w"):
        return None  # an upload, not cut from a scan
    return np.float32(photo_geometry(photo)[0])


def covered_photo(photo, threshold=COVERED_SHARE):
    """Visible photo of the same scan that the crop of `photo` covers almost entirely.

    The crop may overlap other photos (detection is only a help); when it takes in most of
    one, that one was probably the other half of a photo split in two.
    """
    mine = _polygon(photo)
    if mine is None:
        return None
    best, best_share = None, threshold
    for other in Photo.objects.active().filter(scan_id=photo.scan_id).exclude(pk=photo.pk):
        theirs = _polygon(other)
        area = cv2.contourArea(theirs) if theirs is not None else 0
        if area <= 0:
            continue
        common, _ = cv2.intersectConvexConvex(mine, theirs)
        if common / area >= best_share:
            best, best_share = other, common / area
    return best


def _queue(user, photo, crop):
    Photo.objects.filter(pk=photo.pk).update(pending_crop=crop)
    photo.pending_crop = crop
    audit.log(user, "photo.crop", photo, crop=crop)
    return crop


def request_crop(user, photo, box, angle, corners_mode=None):
    """Validate and queue a rectangular crop; the worker applies it in a few seconds.
    `corners_mode`: the editor's checkbox, fill or keep (fix-corners-on-demand-checkbox.md),
    or None to leave the photo's mode."""
    rect = new_rect(photo, box, angle)
    set_corners_mode(photo, corners_mode)
    return _queue(user, photo, rect)


def set_corners_mode(photo, mode):
    if mode in Photo.CornersMode.values and mode != photo.corners_mode:
        Photo.objects.filter(pk=photo.pk).update(corners_mode=mode)
        photo.corners_mode = mode


def request_corners_mode(user, photo, mode):
    """«Rellenar con IA» / «Quitar relleno» from the photo's chip: the crop is made again
    with the new mode, as «Volver a recortar», from the whole print it had."""
    if mode not in Photo.CornersMode.values:
        raise CropError("Unknown corners mode")
    if photo.crop_quad or not photo.crop_rect.get("w"):
        raise CropError("Only rectangular crops")
    rect = (photo.corners or {}).get("full_rect") or photo.crop_rect
    set_corners_mode(photo, mode)
    audit.log(user, "photo.corners_mode", photo, mode=mode)
    return _queue(user, photo, dict(rect))


def request_quad(user, photo, view_points):
    """Validate and queue a perspective crop (corners in scan pixels, on-screen order)."""
    return _queue(user, photo, new_quad(photo, view_points))


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------


def cut(scan_image, crop, margin, rotation):
    """The photo for a crop (rectangle trimmed by `margin`, or quad): flattened and turned."""
    quad, (width, height) = crop_geometry(crop, margin)
    dst = np.float32([[0, 0], [width, 0], [width, height], [0, height]])
    matrix = cv2.getPerspectiveTransform(np.float32(quad), dst)
    flat = cv2.warpPerspective(
        scan_image, matrix, (width, height), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE
    )
    return orientation.rotate(flat, rotation)


def _move_box(rotation, old, new, box):
    """Face box (x, y, w, h) in the old view → clipped box in the new view, or None.

    `old` and `new` are (quad, unturned size) pairs.
    """
    x, y, w, h = box
    points = [
        to_view(*new, rotation, *to_scan(*old, rotation, px, py))
        for px, py in ((x, y), (x + w, y), (x + w, y + h), (x, y + h))
    ]
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    width, height = new[1] if rotation % 180 == 0 else new[1][::-1]
    x0, y0 = max(0, min(xs)), max(0, min(ys))
    x1, y1 = min(width, max(xs)), min(height, max(ys))
    if x1 - x0 < 1 or y1 - y0 < 1:
        return None
    return round(x0), round(y0), max(1, round(x1 - x0)), max(1, round(y1 - y0))


def _touched(face):
    return bool(face.person_id or face.source == Face.Source.MANUAL or face.proposals.exists())


def corners_apply(photo):
    """Is the lid looked for in this photo's corners? Rectangular crops of scans with the
    lid (not single photos nor phone pages, docs/spec/rounded-corners.md)."""
    return not photo.crop_quad and scan_has_lid(photo.scan)


def scan_has_lid(scan):
    """A scanner page, whose background is the lid (not single photos nor phone pages)."""
    from catalog.models import Upload

    if scan.source == pipeline.MOBILE_SOURCE:
        return False
    kinds = (Upload.Kind.SINGLE, Upload.Kind.MOBILE_SINGLE, Upload.Kind.MOBILE_PAGE)
    return not scan.uploads.filter(kind__in=kinds).exists()


def _cut_with_corners(photo, scan_image, crop, margin, lid=None, filler=None):
    """(crop, unturned image, Photo.corners, mode used) of a rectangular crop with the lid
    in its rounded corners dealt with by the photo's mode: filled, the crop shrunk side by
    side to leave it out, or left (fix-recrop-corner-shrink.md)."""
    from scanner.services import corners

    image = cut(scan_image, crop, margin, 0)
    lid = lid or cropping.lid_reference(scan_image)
    treated = corners.treat(
        cut(scan_image, crop, 0, 0),
        margin,
        lid,
        mode=photo.corners_mode,
        filler=filler,
        detect=pipeline._face_boxes,
        image=image,
    )
    info = dict(treated.corners)
    if treated.reasons:
        info["face"] = {"code": "corners_face"} in treated.reasons
    if treated.shrunk:
        info["full_rect"] = crop
        crop = shrink_rect(crop, treated.shrink)
    return crop, treated.image, info, treated.mode


def shrink_rect(rect, shrink):
    """`rect` with {left, right, top, bottom} px taken off its sides (of the unturned photo,
    along the rectangle's own axes), its centre moved to stay over what is left."""
    left, right = shrink.get("left", 0), shrink.get("right", 0)
    top, bottom = shrink.get("top", 0), shrink.get("bottom", 0)
    du, dv = _rotate((left - right) / 2, (top - bottom) / 2, rect["angle"])
    return {
        **rect,
        "cx": round(rect["cx"] + du, 1),
        "cy": round(rect["cy"] + dv, 1),
        "w": round(rect["w"] - left - right, 1),
        "h": round(rect["h"] - top - bottom, 1),
    }


def _apply(photo, scan_image):
    old = photo_geometry(photo)
    crop = photo.pending_crop
    # A rectangle keeps the photo's inset; after a perspective crop there is none.
    margin = 0 if ("quad" in crop or photo.crop_quad) else inset(photo)
    corners_info = {}
    corners_mode = photo.corners_mode
    if "quad" not in crop and corners_apply(photo):
        crop, image, corners_info, used = _cut_with_corners(photo, scan_image, crop, margin)
        image = orientation.rotate(image, photo.rotation)
        # Square corners are stored as «Dejar»; so is «Recortar» when it took too much.
        if corners_info.get("rounded") == 0 or corners_info.get("notice"):
            corners_mode = used or Photo.CornersMode.KEEP
    else:
        image = cut(scan_image, crop, margin, photo.rotation)
    new = crop_geometry(crop, margin)
    images.save_photo(image, photo.file_name)
    images.make_thumbnails(photo.file_name)
    new_size = (image.shape[1], image.shape[0])

    # Faces with human input follow the photo; automatic ones are detected again.
    kept, ignored = [], []
    for face in Face.objects.filter(photo=photo):
        if not _touched(face):
            # An ignored face detected again in the new crop stays ignored (faces cleanup).
            moved = face.ignored and _move_box(
                photo.rotation, old, new, (face.x, face.y, face.w, face.h)
            )
            if moved:
                ignored.append((moved, face.ignored_by_id, face.ignored_at))
            face.delete()
            continue
        moved = _move_box(photo.rotation, old, new, (face.x, face.y, face.w, face.h))
        if moved is None:  # cut off entirely: keep it (it has votes) as a tiny box at the edge
            moved = (min(face.x, new_size[0] - 1), min(face.y, new_size[1] - 1), 1, 1)
        face.x, face.y, face.w, face.h = moved
        face.embedding = None
        face.landmarks = face.sharpness = None
        face.save(update_fields=["x", "y", "w", "h", "embedding", "landmarks", "sharpness"])
        kept.append(moved)
    for proposal in Proposal.objects.filter(photo=photo, kind=Proposal.Kind.ADD_FACE):
        box = proposal.value
        if all(k in box for k in ("x", "y", "w", "h")):
            moved = _move_box(photo.rotation, old, new, (box["x"], box["y"], box["w"], box["h"]))
            if moved:
                x, y, w, h = moved
                proposal.value = {**box, "x": x, "y": y, "w": w, "h": h}
                proposal.save(update_fields=["value"])
    detected = pipeline._detect(image)
    fresh = [
        f
        for f in detected
        if all(pipeline._iou((f.x, f.y, f.w, f.h), k) < pipeline.FACE_DUPLICATE_IOU for k in kept)
    ]
    pipeline._create_faces(photo, fresh, ignored)

    photo.width, photo.height = new_size
    if "quad" in crop:
        # The enclosing rectangle still locates the photo on the scan (reprocessing).
        (cx, cy), (w, h), angle = cropping.normalize_rect(cv2.minAreaRect(np.float32(crop["quad"])))
        photo.crop_quad = crop["quad"]
        photo.crop_rect = {
            "cx": round(cx, 1),
            "cy": round(cy, 1),
            "w": round(w, 1),
            "h": round(h, 1),
            "angle": round(angle, 2),
        }
    else:
        photo.crop_quad, photo.crop_rect = None, crop
    photo.angle = photo.crop_rect["angle"]
    photo.crop_covers = covered_photo(photo)
    photo.pending_crop, photo.crop_manual = None, True
    photo.corners = corners_info
    photo.corners_mode = corners_mode
    photo.image_version += 1
    photo.phash = dedupe.dhash(image)
    photo.scene_embedding = photo.print_features = photo.sharpness = None  # worker
    photo.scene_v2 = photo.background_v2 = None  # event-matching.md: made again too
    photo.catalog_changed_at = timezone.now()
    color_fields = color.assign(photo, color.classify(image))
    photo.save(
        update_fields=[
            *color_fields,
            "width",
            "height",
            "crop_rect",
            "crop_quad",
            "angle",
            "crop_covers",
            "corners",
            "corners_mode",
            "pending_crop",
            "crop_manual",
            "image_version",
            "phash",
            "scene_embedding",
            "print_features",
            "sharpness",
            "scene_v2",
            "background_v2",
            "catalog_changed_at",
        ]
    )
    refresh_photo_status(photo)
    from catalog.services.colorize_jobs import discard_variants

    discard_variants(photo)  # its colorized versions no longer match the new crop
    from catalog.services import image_cache

    image_cache.warm_faces(photo)  # the faces moved: new avatar versions
    return image


def apply_pending_crops(limit=20):
    """Worker job. Returns how many photos were re-cropped."""
    done = 0
    pending = Photo.objects.filter(pending_crop__isnull=False).values_list("pk", flat=True)
    for pk in list(pending[:limit]):
        try:
            with transaction.atomic():
                photo = Photo.objects.select_for_update().select_related("scan").get(pk=pk)
                if not photo.pending_crop:
                    continue
                source = pipeline._source_file(photo.scan)
                image = _apply(photo, pipeline.decode_image(source.read_bytes()))
            pipeline._embed_photos([(image, photo)])
            done += 1
            logger.info("event=photo_cropped photo=%s rect=%s", pk, photo.crop_rect)
        except Exception:
            logger.exception("event=photo_crop_failed photo=%s", pk)
            Photo.objects.filter(pk=pk).update(pending_crop=None)  # do not retry forever
    return done


def make_missing_previews(limit=20):
    """Worker job: preview (and size) of scans processed before the crop editor existed."""
    from catalog.models import Scan

    done = 0
    for scan in Scan.objects.filter(width__isnull=True)[:limit]:
        try:
            image = pipeline.decode_image(pipeline._source_file(scan).read_bytes())
        except Exception:
            logger.warning("event=preview_skipped scan=%s reason=source_missing", scan.sha256[:12])
            Scan.objects.filter(pk=scan.pk).update(width=0, height=0)  # do not retry
            continue
        images.save_preview(image, scan.sha256)
        Scan.objects.filter(pk=scan.pk).update(width=image.shape[1], height=image.shape[0])
        done += 1
    return done


def editor_ready(photo):
    scan = photo.scan
    return (
        bool(scan.width)
        and images.preview_path(scan.sha256).exists()
        and bool(photo.crop_rect.get("w"))
    )


def suggest_quad(photo):
    """Corners of a paper print found on the scan preview, in on-screen order, or None."""
    from scanner.services.perspective import detect_quad

    scan = photo.scan
    preview = cv2.imread(str(images.preview_path(scan.sha256)))
    if preview is None or not scan.width:
        return None
    found = detect_quad(preview)
    if found is None:
        return None
    scale = scan.width / preview.shape[1]
    points = [[round(x * scale, 1), round(y * scale, 1)] for x, y in found]
    # The detector orders corners as they lie on the scan; turn them like the photo.
    return photo_order_to_view(points, photo.rotation)


def is_single_upload(photo):
    from catalog.models import Upload

    return photo.scan.uploads.filter(kind=Upload.Kind.SINGLE).exists()


# ---------------------------------------------------------------------------
# Photos added by hand to a scan (docs/spec/scanner.md, «Añadir una foto a mano»)
# ---------------------------------------------------------------------------

FREE_GRID = 64  # cells along the long side of the scan to look for free room
FREE_MIN_CELLS = 4  # a free area narrower than this is no room for a photo


def addition_photo(scan, rect):
    """Unsaved photo standing for a new crop `rect` of `scan`: not inset, not turned. The
    editor and the validation work on it as on any photo."""
    width, height = max(1, round(rect["w"])), max(1, round(rect["h"]))
    rect = {**rect, "w": width, "h": height}
    return Photo(
        scan=scan, crop_rect=rect, angle=rect["angle"], rotation=0, width=width, height=height
    )


def scan_polygons(scan, exclude=None):
    """[(label, corners)]: the photos of `scan` and those being added, in scan pixels."""
    from django.utils.translation import gettext

    from catalog.models import PhotoAddition

    rows = []
    for photo in Photo.objects.active().filter(scan=scan).order_by("index", "pk"):
        polygon = None if photo.pk == exclude else _polygon(photo)
        if polygon is not None:
            rows.append(
                (str(photo), [[round(float(x), 1), round(float(y), 1)] for x, y in polygon])
            )
    for addition in PhotoAddition.objects.filter(scan=scan, done_at__isnull=True):
        quad, _size = crop_geometry(addition.crop, 0)
        rows.append(
            (gettext("Foto nueva"), [[round(float(x), 1), round(float(y), 1)] for x, y in quad])
        )
    return rows


def _largest_empty(mask):
    """(top, left, bottom, right) cells of the largest rectangle of zeros in `mask`."""
    rows, cols = mask.shape
    heights = [0] * cols
    best, found = 0, None
    for row in range(rows):
        for col in range(cols):
            heights[col] = heights[col] + 1 if mask[row, col] == 0 else 0
        stack = []  # columns with increasing heights
        for col in range(cols + 1):
            height = heights[col] if col < cols else 0
            start = col
            while stack and heights[stack[-1]] >= height:
                top = stack.pop()
                start = stack[-1] + 1 if stack else 0
                area = heights[top] * (col - start)
                if area > best:
                    best, found = area, (row - heights[top] + 1, start, row + 1, col)
            stack.append(col)
    return found


def free_box(scan):
    """Starting rectangle for a new photo: the largest free area of the scan (away from its
    photos), the scan with a margin when it has none, or a centred box when it is full."""
    width, height = scan.width, scan.height
    polygons = scan_polygons(scan)
    if not polygons:
        return {
            "cx": width / 2,
            "cy": height / 2,
            "w": round(width * 0.9),
            "h": round(height * 0.9),
            "angle": 0,
        }
    cell = max(width, height) / FREE_GRID
    cols, rows = math.ceil(width / cell), math.ceil(height / cell)
    mask = np.zeros((rows, cols), np.uint8)
    for _label, corners in polygons:
        cv2.fillPoly(mask, [np.round(np.float32(corners) / cell).astype(np.int32)], 1)
    mask = cv2.dilate(mask, np.ones((3, 3), np.uint8))  # leave a margin around them
    found = _largest_empty(mask)
    if found is None or min(found[2] - found[0], found[3] - found[1]) < FREE_MIN_CELLS:
        side = round(min(width, height) / 3)
        return {"cx": width / 2, "cy": height / 2, "w": side, "h": side, "angle": 0}
    top, left, bottom, right = found
    x0, y0 = (left + 0.5) * cell, (top + 0.5) * cell  # half a cell inside the free area
    x1, y1 = min(width, (right - 0.5) * cell), min(height, (bottom - 0.5) * cell)
    return {
        "cx": round((x0 + x1) / 2, 1),
        "cy": round((y0 + y1) / 2, 1),
        "w": round(x1 - x0),
        "h": round(y1 - y0),
        "angle": 0,
    }


def request_addition(user, scan, base, box=None, angle=None, points=None, corners_fill=False):
    """Validate a new photo drawn on `scan` and queue it for the worker. `base`: the
    rectangle the editor started from (its view coordinates are relative to it); `box` and
    `angle` for a rectangle or `points` (4 scan points, on-screen order) in perspective.
    `corners_fill`: the editor's checkbox, its rounded corners filled once created."""
    from catalog.models import PhotoAddition

    photo = addition_photo(scan, base)
    crop = new_quad(photo, points) if points is not None else new_rect(photo, box, angle)
    addition = PhotoAddition.objects.create(
        scan=scan,
        crop=crop,
        requested_by=user,
        corners_fill=bool(corners_fill) and points is None and scan_has_lid(scan),
    )
    audit.log(user, "scan.add_photo", scan, crop=crop)
    return addition


def _add(addition):
    """Cut the photo of `addition` from its scan and create it. Returns (image, photo)."""
    from django.db.models import Max

    scan = addition.scan
    crop = addition.crop
    flat = cut(pipeline.decode_image(pipeline._source_file(scan).read_bytes()), crop, 0, 0)
    found = orientation.detect_rotation(flat)
    if found.degrees:
        flat = orientation.rotate(flat, found.degrees)
    if "quad" in crop:
        (cx, cy), (w, h), angle = cropping.normalize_rect(cv2.minAreaRect(np.float32(crop["quad"])))
    else:
        cx, cy, w, h, angle = crop["cx"], crop["cy"], crop["w"], crop["h"], crop["angle"]
    item = pipeline.ProcessedPhoto(
        crop=cropping.Crop(image=flat, center=(cx, cy), size=(w, h), angle=angle),
        faces=pipeline._detect(flat),
        rotation=found.degrees,
        color=color.classify(flat),
    )
    index = (scan.photos.aggregate(top=Max("index"))["top"] or -1) + 1
    name = pipeline.photo_file_name(scan.sha256, index)
    while Photo.objects.filter(file_name=name).exists():
        index += 1
        name = pipeline.photo_file_name(scan.sha256, index)
    images.save_photo(flat, name)
    images.make_thumbnails(name)
    try:
        with transaction.atomic():
            photo = pipeline.create_photo(
                scan,
                item,
                index,
                name,
                crop_manual=True,
                crop_quad=crop.get("quad"),
                corners_mode=Photo.CornersMode.KEEP,
            )
            duplicate = pipeline._fingerprint(photo, flat)
            if duplicate:
                known = [
                    r["photo"]
                    for r in scan.review_reasons
                    if isinstance(r, dict) and r.get("code") == "duplicate"
                ]
                pipeline._flag_duplicates(scan, [*known, duplicate])
            photo.crop_covers = covered_photo(photo)
            photo.save(update_fields=["crop_covers"])
            if addition.corners_fill and "quad" not in crop:
                # Ticked in the editor: cut again by «Volver a recortar», filling.
                set_corners_mode(photo, Photo.CornersMode.FILL)
                _queue(addition.requested_by, photo, dict(photo.crop_rect))
            addition.photo, addition.done_at = photo, timezone.now()
            addition.save(update_fields=["photo", "done_at"])
    except Exception:
        images.delete_photo_files(name)
        raise
    return flat, photo


def apply_pending_additions(limit=5):
    """Worker job: create the photos added by hand. Returns how many were created."""
    from django.conf import settings
    from django.utils import translation

    from catalog.models import PhotoAddition

    done = 0
    for addition in PhotoAddition.objects.filter(done_at__isnull=True).select_related("scan")[
        :limit
    ]:
        try:
            image, photo = _add(addition)
        except Exception:
            logger.exception(
                "event=photo_add_failed addition=%s scan=%s", addition.pk, addition.scan_id
            )
            with translation.override(settings.LANGUAGE_CODE):  # shown to the admins later
                error = translation.gettext("No se ha podido recortar la foto del escaneo.")
            PhotoAddition.objects.filter(pk=addition.pk).update(done_at=timezone.now(), error=error)
            continue
        pipeline._embed_photos([(image, photo)])
        pipeline._score_photos([photo])
        done += 1
        logger.info("event=photo_added photo=%s scan=%s", photo.pk, addition.scan_id)
    return done
