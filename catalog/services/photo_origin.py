"""How each photo came in (docs/spec/admin-stats.md, 1): scanned, with the phone or
uploaded by hand. Stored in `Scan.origin` when the scan is processed, from its source, its
upload's kind and its file's camera EXIF (`detect`, rules 1–5); an administrator can fix
it by hand («manual»), which nothing else overwrites."""

import io
import logging
from collections import Counter
from pathlib import Path

from django.conf import settings
from django.db.models import F
from django.utils.translation import gettext_lazy as _
from PIL import Image, UnidentifiedImageError

logger = logging.getLogger("catalog")

SCAN, MOBILE, SINGLE = "scan", "mobile", "single"
ORIGINS = (SCAN, MOBILE, SINGLE)
SCANNER = "scanner"  # «Subidas por»: the scanner folder (no uploader)
MOBILE_SOURCE = "mobile"  # Scan.source of a scan made from the phone's shots
MANUAL = "manual"  # Scan.origin_reason of an origin fixed by an administrator
MOBILE_KINDS = ("mobile_single", "mobile_page")  # Upload.Kind of the phone's batches

LABELS = {SCAN: _("Escaneadas"), MOBILE: _("Con el móvil"), SINGLE: _("A mano")}
# What each origin means, short (the gallery's ⓘ next to «Origen»).
HELP = {
    SCAN: _("papel pasado por el escáner"),
    MOBILE: _("papel fotografiado desde la app"),
    SINGLE: _("archivos digitales o fotos sueltas"),
}
ICONS = {SCAN: "document_scanner", MOBILE: "mobile", SINGLE: "upload"}

EXIF_IFD = 0x8769
MAKE, MODEL, DATE_TIME_ORIGINAL = 0x010F, 0x0110, 0x9003
# Rule 4b: a file uploaded as a scan with no camera EXIF, a long side under 2000 px and not
# the exact shape of an A4 page is a digital file re-encoded (WhatsApp, a browser…). An A4
# scanned at 150 ppp (1240 × 1754) is small too, but exactly A4: it stays a scan.
SMALL_LONG_SIDE = 2000
# Formats whose EXIF is in the header. A PNG's may come after the image data, and Pillow
# decodes the whole image to look for it: cameras, phones and drones do not save PNG.
EXIF_FORMATS = ("JPEG", "MPO", "TIFF")
A4_RATIO, A4_EXACT = 2**0.5, 0.03


class Unreadable(Exception):
    """The original could not be read: not the same as having no EXIF."""


def camera(source):
    """The camera EXIF of an image file (a path or bytes), read with Pillow without decoding
    the image: "Make Model" (a camera, a phone, a drone), "date" when it only has
    DateTimeOriginal, or "" without any. Nothing else is read or kept (no GPS). A file that
    cannot be read is logged and taken as "" (see `read_camera` to tell them apart)."""
    try:
        return read_camera(source)
    except Unreadable as error:
        logger.warning("event=origin_exif_unreadable error=%s", error)
        return ""


def read_camera(source):
    """`camera`, raising Unreadable when the file cannot be opened or parsed."""
    try:
        handle = io.BytesIO(source) if isinstance(source, bytes | bytearray) else open(source, "rb")
    except OSError as error:
        raise Unreadable(str(error)) from error
    try:
        with handle, Image.open(handle) as image:
            if image.format not in EXIF_FORMATS:
                return ""
            exif = image.getexif()
            make = str(exif.get(MAKE) or "").strip("\x00 ").strip()
            model = str(exif.get(MODEL) or "").strip("\x00 ").strip()
            if make or model:
                if make and model.lower().startswith(make.lower()):
                    make = ""  # «Canon Canon EOS 5D» → «Canon EOS 5D»
                return " ".join(part for part in (make, model) if part)[:70]
            if exif.get_ifd(EXIF_IFD).get(DATE_TIME_ORIGINAL):
                return "date"
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError, TypeError) as error:
        raise Unreadable(str(error)) from error
    return ""


def small(size):
    """Rule 4b: is (width, height) too small to be a scanned page, and not an A4 page?"""
    if not (size and all(size)) or max(size) >= SMALL_LONG_SIDE:
        return False
    return abs(max(size) / min(size) - A4_RATIO) > A4_EXACT


def detect(source, kind, camera_name, size=None):
    """(origin, reason) of a scan, rules 1–5 of fix-photo-origin-detection.md, in order,
    plus 4b: `source` is Scan.source, `kind` its first upload's kind (None: the scanner
    folder), `camera_name` what `camera` said of its original file ("" without it) and
    `size` its (width, height), if known."""
    if source == MOBILE_SOURCE or kind in MOBILE_KINDS:
        return MOBILE, "mobile"
    if kind is None:
        return SCAN, "scanner"
    if camera_name:
        return SINGLE, f"exif:{camera_name}"
    if kind == SINGLE:
        return SINGLE, "kind:single"
    if small(size):
        return SINGLE, f"size:{size[0]}x{size[1]}"
    return SCAN, "kind:scan"


def first_kind(scan):
    """The kind of the scan's first upload, or None for the scanner folder."""
    return scan.uploads.order_by("created_at", "id").values_list("kind", flat=True).first()


def original_path(scan):
    """The stored original of the scan, or None if it is not there any more."""
    for directory in (settings.SCANS_PROCESSED_DIR, settings.SCANS_INBOX_DIR):
        candidate = Path(directory) / scan.file_name
        if candidate.is_file():
            return candidate
    return None


def detect_scan(scan, read=True):
    """(origin, reason) of a stored scan, reading its original's EXIF if it is there (not
    with `read=False`). Raises Unreadable if the original is there but cannot be read."""
    kind = first_kind(scan)
    name = ""
    if read and kind is not None and kind not in MOBILE_KINDS and scan.source != MOBILE_SOURCE:
        path = original_path(scan)
        name = read_camera(path) if path else ""
    return detect(scan.source, kind, name, (scan.width, scan.height))


def assign(scan, origin, reason):
    """Store the detected origin, unless an administrator fixed it by hand."""
    if scan.origin_reason == MANUAL:
        return False
    if (scan.origin, scan.origin_reason) == (origin, reason):
        return False
    scan.origin, scan.origin_reason = origin, reason
    if scan.pk:
        type(scan).objects.filter(pk=scan.pk).update(origin=origin, origin_reason=reason)
    return True


def set_manual(user, scan, origin):
    """«Origen: … · Cambiar» in the scan's panel (administrators)."""
    from accounts.services import audit

    if origin not in ORIGINS:
        raise ValueError("Unknown origin")
    before = scan.origin
    scan.origin, scan.origin_reason = origin, MANUAL
    type(scan).objects.filter(pk=scan.pk).update(origin=origin, origin_reason=MANUAL)
    audit.log(user, "scan.origin", scan, before=before, origin=origin)


def backfill(dry_run=False, progress=None, every=50):
    """`photo_origin_backfill` (in the worker, which reads the originals): rules 1–5 and 4b
    on every scan not fixed by hand. Returns {"looked", "changed", "to_single", "cameras":
    [(name, n)] (top 10), "missing", "unreadable"}; an unreadable original is left as it
    is."""
    from catalog.models import Scan

    looked = changed = to_single = missing = unreadable = 0
    cameras = Counter()
    for scan in Scan.objects.exclude(origin_reason=MANUAL).order_by("pk").iterator():
        looked += 1
        if progress and looked % every == 0:
            progress(looked)
        kind = first_kind(scan)
        if kind is not None and kind not in MOBILE_KINDS and original_path(scan) is None:
            missing += 1
        try:
            origin, reason = detect_scan(scan)
        except Unreadable as error:
            unreadable += 1
            logger.warning("event=origin_exif_unreadable scan=%s error=%s", scan.pk, error)
            continue
        if (origin, reason) == (scan.origin, scan.origin_reason):
            continue
        changed += 1
        if scan.origin == SCAN and origin == SINGLE:
            to_single += 1
            if reason.startswith("exif:"):
                cameras[reason[5:]] += 1
        if not dry_run:
            assign(scan, origin, reason)
    return {
        "looked": looked,
        "changed": changed,
        "to_single": to_single,
        "cameras": cameras.most_common(10),
        "missing": missing,
        "unreadable": unreadable,
    }


def with_origin(photos):
    """Photos annotated with `origin`, their scan's. Photos added by hand to a scan
    (PhotoAddition) are photos of that scan: they take its origin."""
    return photos.annotate(origin=F("scan__origin"))


def origin(photo):
    """The origin of one photo."""
    return photo.scan.origin


def selected_origins(params):
    """The origins chosen in the gallery (?origin=mobile&origin=single), in order."""
    chosen = []
    for value in params.getlist("origin"):
        if value in ORIGINS and value not in chosen:
            chosen.append(value)
    return chosen


def selected_uploaders(params):
    """«Subidas por»: the chosen values, user ids (str) and SCANNER, in order."""
    chosen = []
    for value in params.getlist("uploader"):
        if (value.isdigit() or value == SCANNER) and value not in chosen:
            chosen.append(value)
    return chosen


def filter_photos(photos, params):
    """The gallery's «Origen» and «Subidas por» filters on `photos` (several of each: any
    of them), from the gallery's normalised parameters."""
    from django.db.models import Q

    from catalog.models import Photo
    from catalog.services import gallery

    params = gallery.normalize(params)
    origins = selected_origins(params)
    if origins:
        ids = with_origin(Photo.objects.order_by()).filter(origin__in=origins).values("pk")
        photos = photos.filter(pk__in=ids)
    uploaders = selected_uploaders(params)
    if uploaders:
        q = Q()
        if SCANNER in uploaders:
            q |= Q(scan__uploaded_by__isnull=True)
        ids = [int(value) for value in uploaders if value.isdigit()]
        if ids:
            q |= Q(scan__uploaded_by_id__in=ids)
        photos = photos.filter(q)
    return photos


def counts(photos):
    """{origin: photos} among `photos` (a gallery queryset), in one query."""
    from django.db.models import Count

    from catalog.models import Photo

    rows = (
        with_origin(Photo.objects.filter(pk__in=photos.order_by().values("pk")).order_by())
        .values("origin")
        .annotate(n=Count("pk"))
    )
    found = {row["origin"]: row["n"] for row in rows}
    return {key: found.get(key, 0) for key in ORIGINS}


def uploader_options():
    """[(value, label)] of «Subidas por»: each user who has uploaded something, then
    «Carpeta del escáner» if there are scans with no uploader."""
    from django.contrib.auth import get_user_model

    from catalog.models import Scan

    users = (
        get_user_model()
        .objects.filter(uploaded_scans__isnull=False)
        .distinct()
        .order_by("display_name", "username")
    )
    options = [(str(user.pk), user.get_display_name()) for user in users]
    if Scan.objects.filter(uploaded_by__isnull=True).exists():
        options.append((SCANNER, str(_("Carpeta del escáner"))))
    return options
