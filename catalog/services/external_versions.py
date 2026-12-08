"""Downloading a photo, and versions made outside PhotoTag (docs/spec/external-versions.md).

- Downloads: the version being looked at, as a JPEG rebuilt from its pixels (no metadata),
  with a neutral name («phototag-<opaque id>-restaurada.jpg»), the viewer's vetoes blurred.
- Versions made outside: an administrator uploads the restored and/or colour image edited
  in an AI chat; the web stores the files in INCOMING_DIR/external/<id>/ (it can write
  there), the worker fits them onto the original (scanner/services/external_fit.py) and
  makes previews; nothing becomes a version until «Guardar». Previews not saved go after
  24 h. This calls no external service.
"""

import hashlib
import hmac
import logging
import shutil
import uuid
from datetime import timedelta
from io import BytesIO
from pathlib import Path

import cv2
import numpy as np
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _
from PIL import Image

from accounts.services import audit
from catalog.models import ColorizeJob, ExternalUpload, FileCleanup, Photo, PhotoVariant
from catalog.services import colorize_jobs, external_prompts, variant_storage, vetoes
from scanner.services import colorize, external_fit, images
from scanner.services.ai_edit import framing

logger = logging.getLogger("catalog")

ENGINE = "external"
RESTORED, COLORIZED = "restored", "colorized"
SLOTS = (RESTORED, COLORIZED)
KEEP = timedelta(hours=24)
Status = ExternalUpload.Status


class UploadError(Exception):
    pass


class NeedsConfirmation(Exception):
    """Saving a preview that fits with doubts needs the administrator to say so."""


def can_use(user):
    return bool(user and user.is_authenticated and user.is_catalog_admin)


def _admin(user):
    if not can_use(user):
        raise PermissionDenied


# ---------------------------------------------------------------------------
# Downloads
# ---------------------------------------------------------------------------

SUFFIXES = {"original": "original", "restored": "restaurada", "color": "color"}


def opaque_id(photo):
    """A short id of the photo that says nothing of its number (HMAC with the secret key)."""
    key = settings.SECRET_KEY.encode()
    return hmac.new(key, f"download:{photo.pk}".encode(), hashlib.sha256).hexdigest()[:10]


def download_name(photo, version):
    return f"phototag-{opaque_id(photo)}-{SUFFIXES[version]}.jpg"


def clean_jpeg(path, boxes=(), width=None, quality=92):
    """JPEG bytes rebuilt from the pixels only (no EXIF, XMP nor GPS), at full size, with
    `boxes` (vetoed faces) blurred."""
    with Image.open(path) as source:
        image = source.convert("RGB")
        if boxes:
            image = vetoes.blur(image, boxes, width or image.width)
        pixels = np.asarray(image)
    buffer = BytesIO()
    Image.fromarray(pixels, "RGB").save(buffer, "JPEG", quality=quality)
    return buffer.getvalue()


def downloads(photo):
    """[{key, label, url}] of the versions the photo has: Original, Restaurada, Color
    (<style>) for each style."""
    from django.urls import reverse

    rows = [
        {
            "key": "original",
            "label": _("Original"),
            "url": reverse("photo_download", args=[photo.pk]),
        }
    ]
    if colorize_jobs.restored_variant(photo) is not None:
        rows.append(
            {
                "key": "restored",
                "label": _("Restaurada"),
                "url": reverse("restored_download", args=[photo.pk]),
            }
        )
    for variant in PhotoVariant.objects.filter(
        photo=photo, kind=PhotoVariant.Kind.COLORIZED
    ).order_by("-created_at", "-pk"):
        rows.append(
            {
                "key": "color",
                "engine": variant.engine,
                "label": _("Color (%(style)s)") % {"style": colorize.engine_label(variant.engine)},
                "url": f"{reverse('color_download', args=[photo.pk])}?engine={variant.engine}",
            }
        )
    return rows


# ---------------------------------------------------------------------------
# Receiving an upload (web)
# ---------------------------------------------------------------------------


def incoming_root():
    return Path(settings.INCOMING_DIR) / "external"


def _check_file(uploaded):
    """A clear message for what cannot be an image or is too big (read from the header)."""
    limit = settings.EXTERNAL_VERSION_MAX_UPLOAD_MB * 1024 * 1024
    if uploaded.size > limit:
        raise UploadError(
            _("«%(name)s» pesa demasiado: como mucho %(mb)s MB.")
            % {"name": uploaded.name, "mb": settings.EXTERNAL_VERSION_MAX_UPLOAD_MB}
        )
    try:
        with Image.open(uploaded) as image:
            fmt, pixels = image.format, image.width * image.height
    except Exception:
        fmt, pixels = None, 0
    finally:
        uploaded.seek(0)
    if fmt not in external_fit.FORMATS:
        raise UploadError(
            _("«%(name)s» no es una imagen JPEG, PNG ni WebP.") % {"name": uploaded.name}
        )
    if pixels > settings.EXTERNAL_VERSION_MAX_PIXELS:
        raise UploadError(
            _("«%(name)s» tiene demasiados píxeles: como mucho %(mp)s megapíxeles.")
            % {"name": uploaded.name, "mp": settings.EXTERNAL_VERSION_MAX_PIXELS // 1_000_000}
        )
    return fmt.lower().replace("jpeg", "jpg")


def can_colorize(photo):
    """The colour slot: monochrome photos, or a photo that already has a restored one."""
    return colorize_jobs.is_monochrome(photo) or colorize_jobs.restored_variant(photo) is not None


def receive(user, photo, files, tool="gemini", color_only=True, panel=None):
    """Keep the uploaded images and queue them for the worker. `files`: {slot: file}."""
    _admin(user)
    files = {slot: files[slot] for slot in SLOTS if files.get(slot)}
    if not files:
        raise UploadError(_("Elige al menos una imagen."))
    if COLORIZED in files and RESTORED not in files and not can_colorize(photo):
        raise UploadError(_("Esta foto no tiene versión en blanco y negro que colorear."))
    extensions = {slot: _check_file(uploaded) for slot, uploaded in files.items()}
    if tool not in ExternalUpload.Tool.values:
        tool = ExternalUpload.Tool.GEMINI
    folder_name = uuid.uuid4().hex
    folder = incoming_root() / folder_name
    folder.mkdir(parents=True, exist_ok=True)
    stored = {}
    for slot, uploaded in files.items():
        name = f"{slot}.{extensions[slot]}"
        with (folder / name).open("wb") as handle:
            for chunk in uploaded.chunks():
                handle.write(chunk)
        stored[slot] = f"{folder_name}/{name}"
    with transaction.atomic():
        for old in ExternalUpload.objects.filter(
            photo=photo, user=user, status__in=(Status.QUEUED, Status.READY, Status.FAILED)
        ):
            _forget(old)
        upload = ExternalUpload.objects.create(
            photo=photo,
            user=user,
            tool=tool,
            color_only=bool(color_only),
            files=stored,
            results={"panel": panel} if panel else {},
            expires_at=timezone.now() + KEEP,
        )
    audit.log(user, "external.upload", photo, tool=tool, slots=sorted(stored))
    return upload


# ---------------------------------------------------------------------------
# Processing (worker)
# ---------------------------------------------------------------------------


def quality(correlation):
    """«perfect», «good» or «doubts»."""
    if correlation >= external_fit.PERFECT:
        return "perfect"
    if correlation >= settings.EXTERNAL_VERSION_ALIGN_MIN:
        return "good"
    return "doubts"


def quality_label(value):
    return {
        "perfect": _("Encaja perfectamente"),
        "good": _("Encaja bien"),
        "doubts": _("Encaja con dudas"),
    }.get(value, "")


def _read_upload(upload, slot):
    path = incoming_root() / upload.files[slot]
    return external_fit.read(path.read_bytes(), settings.EXTERNAL_VERSION_MAX_PIXELS)


def _existing_restored(photo):
    variant = colorize_jobs.restored_variant(photo)
    if variant is None:
        return None
    image = cv2.imread(str(variant_storage.path(variant.image_key)), cv2.IMREAD_COLOR)
    return image


def process(upload):
    """Fit the uploaded images, compose the versions and store their previews."""
    photo = upload.photo
    original = cv2.imread(str(images.photo_path(photo.file_name)), cv2.IMREAD_COLOR)
    if original is None:
        raise UploadError(_("No se pudo leer la foto."))
    monochrome = colorize_jobs.is_monochrome(photo)
    results = {key: value for key, value in upload.results.items() if key == "panel"}
    notice = ""
    restored = None
    if RESTORED in upload.files:
        image = _read_upload(upload, RESTORED)
        fitted = external_fit.fit(original, image, settings.EXTERNAL_VERSION_ALIGN_MIN)
        aligned = external_fit.over(original, fitted)
        coloured = monochrome and external_fit.has_colour(aligned)
        if upload.use_for_both:
            restored = framing.keep_tone(original, aligned)
            results[COLORIZED] = _preview(aligned, fitted, "restored_upload", whole=True)
        else:
            restored = framing.keep_tone(original, aligned) if monochrome else aligned
            if coloured and COLORIZED not in upload.files:
                notice = "colour_in_restored"
        results[RESTORED] = _preview(restored, fitted, "original")
    if COLORIZED in upload.files and not upload.use_for_both:
        image = _read_upload(upload, COLORIZED)
        base, source = restored, "restored_upload"
        if base is None:
            base = _existing_restored(photo)
            source = "restored" if base is not None else "original"
        if base is None:
            base = original
        fitted = external_fit.fit(base, image, settings.EXTERNAL_VERSION_ALIGN_MIN)
        aligned = external_fit.over(base, fitted)
        coloured = framing.only_color(base, aligned) if upload.color_only else aligned
        results[COLORIZED] = _preview(coloured, fitted, source)
    return results, notice


def _preview(image, fitted, source, whole=False):
    key, size = variant_storage.store(colorize.encode_jpeg(image), "previews")
    return {
        "key": key,
        "size": size,
        "correlation": round(fitted.correlation, 3),
        "quality": quality(fitted.correlation),
        "fit": fitted.fit,
        "source": source,
        "whole": whole,
    }


def run_next():
    """Worker job (light queue): old previews go, then the oldest upload is processed."""
    purge()
    upload = (
        ExternalUpload.objects.filter(status=Status.QUEUED).order_by("created_at", "pk").first()
    )
    if upload is None:
        return None
    if not ExternalUpload.objects.filter(pk=upload.pk, status=Status.QUEUED).update(
        status=Status.RUNNING
    ):
        return None
    upload.refresh_from_db()
    try:
        results, notice = process(upload)
    except (external_fit.NotAnImage, external_fit.TooManyPixels, UploadError) as exc:
        message = str(exc) or _("Esa imagen no se puede leer o es demasiado grande.")
        ExternalUpload.objects.filter(pk=upload.pk).update(status=Status.FAILED, error=message)
        return upload
    except Exception:
        logger.exception("event=external_upload_failed upload=%s", upload.pk)
        ExternalUpload.objects.filter(pk=upload.pk).update(
            status=Status.FAILED, error=_("No se pudo procesar la imagen.")
        )
        return upload
    ExternalUpload.objects.filter(pk=upload.pk).update(
        status=Status.READY, results=results, notice=notice, error=""
    )
    logger.info("event=external_upload_ready upload=%s photo=%s", upload.pk, upload.photo_id)
    upload.refresh_from_db()
    return upload


def recover_interrupted():
    return ExternalUpload.objects.filter(status=Status.RUNNING).update(status=Status.QUEUED)


# ---------------------------------------------------------------------------
# Saving, discarding, «Usarla para las dos»
# ---------------------------------------------------------------------------


def needs_confirmation(upload):
    return any((upload.results.get(slot) or {}).get("quality") == "doubts" for slot in SLOTS)


def use_for_both(user, upload):
    """The restored slot had a colour image of a monochrome photo: it makes both versions."""
    _admin(user)
    _drop_previews(upload)
    ExternalUpload.objects.filter(pk=upload.pk).update(
        use_for_both=True,
        status=Status.QUEUED,
        notice="",
        results={key: value for key, value in upload.results.items() if key == "panel"},
    )
    upload.refresh_from_db()
    return upload


def save(user, upload, confirmed=False):
    """«Guardar»: the previews become the photo's versions (engine «external»)."""
    _admin(user)
    if upload.status != Status.READY:
        raise UploadError(_("Esta subida ya no se puede guardar."))
    if needs_confirmation(upload) and not confirmed:
        raise NeedsConfirmation
    panel = upload.results.get("panel") or {}
    slots = [slot for slot in SLOTS if slot in upload.results]
    uploaded = "both" if len(upload.files) == 2 else next(iter(upload.files))
    sizes = {}
    for slot, name in upload.files.items():
        path = incoming_root() / name
        sizes[slot] = path.stat().st_size if path.exists() else 0
    saved = {}
    for slot in slots:
        result = upload.results[slot]
        kind = PhotoVariant.Kind.RESTORED if slot == RESTORED else PhotoVariant.Kind.COLORIZED
        options = {
            "mode": ENGINE,
            "tool": upload.tool,
            "uploaded": uploaded,
            "color_only": upload.color_only
            if slot == COLORIZED and not result.get("whole")
            else None,
            "source": result.get("source"),
            "fit": result.get("fit"),
            "correlation": result.get("correlation"),
            "quality": result.get("quality"),
            "uploaded_by": user.pk,
            "uploaded_at": timezone.now().isoformat(),
            "upload_bytes": sizes.get(slot) or sizes.get(RESTORED, 0),
        }
        if panel:
            options["prompt_version"] = external_prompts.PROMPT_VERSION
            if panel.get("hint") and slot == COLORIZED:
                options["hint"] = external_prompts.clean_hint(panel["hint"])
        if slot == COLORIZED and saved.get(RESTORED) is not None:
            options["restored_at"] = saved[RESTORED].created_at.isoformat()
            options["restored_variant"] = saved[RESTORED].pk
        job = ColorizeJob(photo=upload.photo, engine=ENGINE, requested_by=user, options=options)
        saved[slot] = colorize_jobs._save_variant(
            job, None, kind, stored=(result["key"], result["size"])
        )
    ExternalUpload.objects.filter(pk=upload.pk).update(status=Status.SAVED)
    _drop_files(upload)
    if RESTORED in saved and settings.RESTORE_EXPORT:
        Photo.objects.filter(pk=upload.photo_id).update(catalog_changed_at=timezone.now())
    audit.log(user, "external.save", upload.photo, tool=upload.tool, slots=slots)
    return saved


def discard(user, upload):
    _admin(user)
    audit.log(user, "external.discard", upload.photo, tool=upload.tool)
    _forget(upload)


def _drop_previews(upload):
    used = set(PhotoVariant.objects.values_list("image_key", flat=True))
    keys = [
        (upload.results.get(slot) or {}).get("key")
        for slot in SLOTS
        if (upload.results.get(slot) or {}).get("key")
    ]
    FileCleanup.objects.bulk_create(
        [FileCleanup(kind=FileCleanup.Kind.PHOTO, name=key) for key in keys if key not in used]
    )


def _drop_files(upload):
    folders = {name.split("/")[0] for name in upload.files.values()}
    for folder in folders:
        shutil.rmtree(incoming_root() / folder, ignore_errors=True)


def _forget(upload):
    _drop_previews(upload)
    _drop_files(upload)
    upload.delete()


def purge(now=None):
    """Uploads not saved within 24 h go, with their files and previews."""
    old = ExternalUpload.objects.filter(expires_at__lt=now or timezone.now()).exclude(
        status__in=(Status.SAVED, Status.RUNNING)
    )
    count = 0
    for upload in old:
        _forget(upload)
        count += 1
    ExternalUpload.objects.filter(
        status=Status.SAVED, created_at__lt=(now or timezone.now()) - KEEP
    ).delete()
    return count


# ---------------------------------------------------------------------------
# For the pages
# ---------------------------------------------------------------------------

TOOL_LABELS = {"gemini": "Gemini", "chatgpt": "ChatGPT"}
# «Editar con IA»: the chats it can open (an empty URL only copies), the same values as
# «Hecha con» when uploading.
CHATS = [
    ("gemini", "Gemini", "https://gemini.google.com/app"),
    ("chatgpt", "ChatGPT", "https://chatgpt.com/"),
    ("other", _("Otra"), ""),
]


def tool_label(tool):
    return TOOL_LABELS.get(tool) or _("otra herramienta")


def notice(variant):
    """«Editada fuera con IA (Gemini): puede no ser exacta.»"""
    tool = (variant.options or {}).get("tool", "")
    return _("Editada fuera con IA (%(tool)s): puede no ser exacta.") % {"tool": tool_label(tool)}


def facts(variant):
    """[(icon, label, value)] of a version made outside, for its panel."""
    if variant is None or variant.engine != ENGINE:
        return []
    options = variant.options or {}
    rows = [("wand_stars", _("Hecha con"), tool_label(options.get("tool", "")))]
    if options.get("quality"):
        rows.append(("compare", _("Alineación"), quality_label(options["quality"])))
    if options.get("hint"):
        rows.append(("palette", _("Pista"), options["hint"]))
    return rows
