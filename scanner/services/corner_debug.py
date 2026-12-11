"""Diagnosis sheet of a photo's rounded corners (docs/spec/rounded-corners.md,
«Diagnóstico»): per corner, the crop rebuilt from the scan without filling, the mask in
red with the fitted arc, and the result of filling it now, labelled with what was used."""

import math
from pathlib import Path

import cv2
import numpy as np
from django.conf import settings

from scanner.services import corners, cropping, pipeline, recrop

PANEL = 320  # px of each panel in the sheet
LABEL = 26  # px of the label above each row
RED = (40, 40, 230)
GREEN = (60, 200, 60)
WHITE = (255, 255, 255)


def sheet_path(photo_id):
    """Where the web finds the sheet (the local volume, read-only for `web`)."""
    return Path(settings.CORNERS_PREVIEWS_DIR) / "debug" / f"corners_{photo_id}.jpg"


def _windows(shape, corner, side):
    height, width = shape[:2]
    side = max(8, min(side, height, width))
    ys = slice(0, side) if corner[0] == "t" else slice(height - side, height)
    xs = slice(0, side) if corner[1] == "l" else slice(width - side, width)
    return ys, xs


def _centre(shape, corner, radius, margin):
    """The arc's centre in the inset crop (the arc was fitted on the crop before it)."""
    height, width = shape[:2]
    offset = radius - margin
    x = offset if corner[1] == "l" else width - 1 - offset
    y = offset if corner[0] == "t" else height - 1 - offset
    return int(round(x)), int(round(y))


def _panel(image):
    return cv2.resize(image, (PANEL, PANEL), interpolation=cv2.INTER_AREA)


def _label(text, width):
    strip = np.full((LABEL, width, 3), 32, np.uint8)
    cv2.putText(strip, text, (8, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.5, WHITE, 1, cv2.LINE_AA)
    return strip


def build(photo, filler=None):
    """(sheet image, summary dict) of `photo`'s corners as the current code sees them."""
    rect = photo.corners.get("full_rect") or photo.crop_rect
    scan_image = pipeline.decode_image(pipeline._source_file(photo.scan).read_bytes())
    margin = recrop.inset(photo)
    raw = recrop.cut(scan_image, rect, 0, 0)
    image = recrop.cut(scan_image, rect, margin, 0)
    lid = cropping.lid_reference(scan_image)
    gaps = corners.find_gaps(raw, lid)
    trimmed = gaps.trimmed(margin, (image.shape[1], image.shape[0]))
    if trimmed.any() and not gaps.large:
        filled, info = corners.fill(image, trimmed, filler=filler)
        filled_with = info["filled_with"]
    else:
        filled, filled_with = image, None
    fits = {r["corner"]: r for r in gaps.regions if r.get("kind") == corners.ROUNDED}

    overlay = image.copy()
    red = trimmed.mask > 0
    overlay[red] = (0.45 * overlay[red] + 0.55 * np.array(RED)).astype(np.uint8)
    for corner, region in fits.items():
        centre = _centre(image.shape, corner, region["radius"], margin)
        radius = int(round(region["radius"]))
        start = {"tl": 180, "tr": 270, "br": 0, "bl": 90}[corner]  # the quarter facing out
        cv2.ellipse(overlay, centre, (radius, radius), 0, start, start + 90, GREEN, 1, cv2.LINE_AA)

    short = min(image.shape[:2])
    rows = []
    stored = photo.corners.get("filled_with") or "-"
    version = photo.corners.get("version", "-")
    header = (
        f"photo {photo.pk}  stored: {stored} v{version}  now: {filled_with or '-'}"
        f"  band {gaps.band}px  area {gaps.area:.4f}{'  LARGE' if gaps.large else ''}"
    )
    rows.append(_label(header, 3 * PANEL))
    summary = {"photo": photo.pk, "filled_with": filled_with, "corners": {}}
    for corner in corners.CORNER_NAMES:
        region = fits.get(corner)
        radius = region["radius"] if region else None
        # Close enough to see the arc: 4 radii (at least 64 px); the search window otherwise.
        side = max(64, int(math.ceil(4 * radius))) if radius else int(corners.WINDOW_RATIO * short)
        ys, xs = _windows(image.shape, corner, side)
        if region:
            text = f"{corner}: r={radius:.0f}px  arc score {region['score']:.1f}"
        else:
            other = [r["kind"] for r in gaps.regions if r.get("corner") == corner]
            text = f"{corner}: no arc" + (f" ({', '.join(other)})" if other else "")
        summary["corners"][corner] = {
            "radius": radius,
            "score": region["score"] if region else None,
        }
        rows.append(_label(f"{text}  |  original  /  mask + arc  /  filled", 3 * PANEL))
        rows.append(
            np.hstack([_panel(image[ys, xs]), _panel(overlay[ys, xs]), _panel(filled[ys, xs])])
        )
    return np.vstack(rows), summary


def write(photo, path=None, filler=None):
    """Build the sheet and write it as JPEG: (path, summary)."""
    path = Path(path) if path else sheet_path(photo.pk)
    image, summary = build(photo, filler)
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, buffer = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 90])
    if not ok:
        raise OSError(f"Could not encode {path}")
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(buffer.tobytes())
    tmp.replace(path)
    return path, summary


def sheets():
    """The sheets written so far: [(photo id, path)], newest first."""
    folder = Path(settings.CORNERS_PREVIEWS_DIR) / "debug"
    if not folder.is_dir():
        return []
    found = []
    for path in folder.glob("corners_*.jpg"):
        try:
            found.append((int(path.stem.split("_", 1)[1]), path))
        except ValueError:
            continue
    return sorted(found, key=lambda item: item[1].stat().st_mtime, reverse=True)
