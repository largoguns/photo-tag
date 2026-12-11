"""Downloading a photo, «Editar con IA» and versions made outside (docs/spec/
external-versions.md): downloads, the panel, uploading, the worker's previews, saving,
discarding and expiry."""

import datetime
from io import BytesIO

import cv2
import numpy as np
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone, translation
from PIL import Image

from catalog.models import ExternalUpload, FileCleanup, Photo, PhotoVariant
from catalog.services import external_prompts, external_versions, variant_storage
from scanner.services import images
from tests.scanner.test_external_fit import photo as textured_image

pytestmark = pytest.mark.django_db
Status = ExternalUpload.Status


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture
def mono(photo):
    """The fixture photo, textured and black and white."""
    image = cv2.cvtColor(cv2.cvtColor(textured_image(), cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
    images.save_photo(image, photo.file_name)
    images.make_thumbnails(photo.file_name)
    Photo.objects.filter(pk=photo.pk).update(color_mode=Photo.ColorMode.GRAYSCALE)
    photo.refresh_from_db()
    return photo


def original_of(photo):
    return cv2.imread(str(images.photo_path(photo.file_name)), cv2.IMREAD_COLOR)


def as_file(image, name="gemini.png", fmt="PNG", exif=False):
    buffer = BytesIO()
    extra = {}
    if exif:
        data = Image.Exif()
        data[0x010F] = "Camara"
        extra["exif"] = data.tobytes()
    Image.fromarray(image[..., ::-1]).save(buffer, fmt, **extra)
    return SimpleUploadedFile(name, buffer.getvalue(), content_type=f"image/{fmt.lower()}")


def restored_like(photo, size=(1200, 900)):
    """What a chat gives back: the photo a little cleaner, at another size."""
    image = cv2.GaussianBlur(original_of(photo), (0, 0), 0.8)
    return cv2.resize(image, size)


def coloured_like(photo, size=(1200, 900)):
    lab = cv2.cvtColor(original_of(photo), cv2.COLOR_BGR2LAB)
    height, width = lab.shape[:2]
    y, x = np.mgrid[0:height, 0:width]
    lab[..., 1] = (128 + 35 * np.sin(x / 60)).astype(np.uint8)  # varied colour, not a tint
    lab[..., 2] = (128 + 35 * np.cos(y / 45)).astype(np.uint8)
    return cv2.resize(cv2.cvtColor(lab, cv2.COLOR_LAB2BGR), size)


def read(variant):
    return cv2.imread(str(variant_storage.path(variant.image_key)), cv2.IMREAD_COLOR)


# --- Downloads ----------------------------------------------------------------------------------


def test_everyone_downloads_the_original_clean_with_a_neutral_name(alice, client, mono):
    client.force_login(alice)
    response = client.get(reverse("photo_download", args=[mono.pk]))
    assert response.status_code == 200
    name = response["Content-Disposition"]
    assert name.startswith('attachment; filename="phototag-') and name.endswith('-original.jpg"')
    assert f"phototag-{external_versions.opaque_id(mono)}-original" in name
    assert f"-{mono.pk}-" not in name and "Foto" not in name  # nothing of the catalogue
    data = response.content
    assert data[:2] == b"\xff\xd8" and b"Exif" not in data
    image = Image.open(BytesIO(data))
    assert image.size == (mono.width, mono.height)


def test_the_restored_and_colour_downloads_are_clean_too(admin_user, client, mono):
    key, size = variant_storage.store(
        as_file(restored_like(mono), fmt="JPEG", exif=True).read(), "restored"
    )
    PhotoVariant.objects.create(
        photo=mono, kind="restored", engine="classic", image_key=key, size=size
    )
    client.force_login(admin_user)
    response = client.get(reverse("restored_download", args=[mono.pk]))
    assert response["Content-Disposition"].endswith('-restaurada.jpg"')
    assert b"Exif" not in response.content


def test_the_menu_offers_only_the_versions_there_are(alice, client, mono):
    assert [row["key"] for row in external_versions.downloads(mono)] == ["original"]
    PhotoVariant.objects.create(
        photo=mono, kind="colorized", engine="zhang2016", image_key="colorized/a.jpg"
    )
    rows = external_versions.downloads(mono)
    assert [row["key"] for row in rows] == ["original", "color"]
    assert rows[1]["label"] == "Color (Natural)"
    client.force_login(alice)
    page = client.get(reverse("photo_detail", args=[mono.pk])).content.decode()
    # «Descargar» asks which version (photo-view-edit-redesign.md 3.1).
    assert 'data-version-open="download"' in page and "Coloreada" in page
    assert "Editar en una IA externa" not in page and "Subir versiones hechas fuera" not in page


# --- Editar con IA --------------------------------------------------------------------------


def test_only_administrators_get_the_panel_and_the_upload(alice, client, mono):
    client.force_login(alice)
    assert client.get(reverse("ai_chat_panel", args=[mono.pk])).status_code == 403
    assert client.get(reverse("external_upload", args=[mono.pk])).status_code == 403


def test_the_panel_has_step_two_only_for_monochrome_photos(admin_user, client, mono):
    client.force_login(admin_user)
    page = client.get(reverse("ai_chat_panel", args=[mono.pk])).content.decode()
    assert "Restaura esta fotografía antigua" in page and "Colorear la restaurada" in page
    assert (
        "data-ai-chat-copy-photo" in page
        and " hidden" in page.split("data-ai-chat-copy-photo")[1][:200]
    )
    # Any chat, not only Gemini: the choice opens it, «Otra» only copies.
    assert 'data-url="https://gemini.google.com/app"' in page
    assert 'data-url="https://chatgpt.com/"' in page and 'value="other" data-url=""' in page
    assert "Copiar foto y abrir el chat" in page and "Gemini parta" not in page
    Photo.objects.filter(pk=mono.pk).update(color_mode=Photo.ColorMode.COLOR)
    page = client.get(reverse("ai_chat_panel", args=[mono.pk])).content.decode()
    assert "Colorear la restaurada" not in page


def test_the_hint_goes_at_the_end_of_step_two_cut_to_200():
    text = external_prompts.colorize("el vestido   era marfil " + "x" * 300)
    assert text.startswith(external_prompts.COLORIZE)
    assert " Datos de color: el vestido era marfil" in text
    assert len(text) == len(external_prompts.COLORIZE) + len(" Datos de color: ") + 200


# --- Uploading, previews, saving --------------------------------------------------------------


def upload(user, photo, **files):
    return external_versions.receive(user, photo, files)


def test_restored_and_coloured_become_the_two_versions(admin_user, mono):
    up = external_versions.receive(
        admin_user,
        mono,
        {
            "restored": as_file(restored_like(mono)),
            "colorized": as_file(coloured_like(mono), "c.png"),
        },
        tool="chatgpt",
    )
    external_versions.run_next()
    up.refresh_from_db()
    assert up.status == Status.READY, up.error
    assert up.results["restored"]["quality"] == "perfect"
    assert not PhotoVariant.objects.filter(photo=mono).exists()  # nothing before «Guardar»

    saved = external_versions.save(admin_user, up)

    restored = PhotoVariant.objects.get(photo=mono, kind="restored")
    colour = PhotoVariant.objects.get(photo=mono, kind="colorized")
    assert restored.engine == colour.engine == "external"
    assert read(restored).shape == (mono.height, mono.width, 3)
    lab_r = cv2.cvtColor(read(restored), cv2.COLOR_BGR2LAB).astype(int)
    lab_c = cv2.cvtColor(read(colour), cv2.COLOR_BGR2LAB).astype(int)
    assert np.abs(lab_r[..., 1:] - 128).mean() < 3  # the restored one stays black and white
    assert np.abs(lab_c[..., 0] - lab_r[..., 0]).mean() < 3  # colour only, on the restored
    assert np.hypot(lab_c[..., 1] - 128, lab_c[..., 2] - 128).mean() > 10
    assert colour.options["source"] == "restored_upload" and restored.options["tool"] == "chatgpt"
    assert colour.options["restored_at"] == saved["restored"].created_at.isoformat()


def test_a_coloured_image_in_the_restored_slot_can_be_used_for_both(admin_user, mono):
    up = upload(admin_user, mono, restored=as_file(coloured_like(mono)))
    external_versions.run_next()
    up.refresh_from_db()
    assert up.notice == "colour_in_restored"

    external_versions.use_for_both(admin_user, up)
    external_versions.run_next()
    up.refresh_from_db()
    external_versions.save(admin_user, up)

    restored = read(PhotoVariant.objects.get(photo=mono, kind="restored"))
    colour = read(PhotoVariant.objects.get(photo=mono, kind="colorized"))
    assert np.abs(cv2.cvtColor(restored, cv2.COLOR_BGR2LAB)[..., 1:].astype(int) - 128).mean() < 3
    lab = cv2.cvtColor(colour, cv2.COLOR_BGR2LAB).astype(int)
    assert np.hypot(lab[..., 1] - 128, lab[..., 2] - 128).mean() > 10


def test_a_restored_sepia_stays_sepia(admin_user, mono):
    original = original_of(mono)
    original[..., 0] = (original[..., 0] * 0.75).astype(np.uint8)
    images.save_photo(original, mono.file_name)
    Photo.objects.filter(pk=mono.pk).update(color_mode=Photo.ColorMode.SEPIA)
    mono.refresh_from_db()
    up = upload(admin_user, mono, restored=as_file(restored_like(mono)))
    external_versions.run_next()
    up.refresh_from_db()
    external_versions.save(admin_user, up)
    restored = read(PhotoVariant.objects.get(photo=mono, kind="restored"))
    lab_r, lab_o = (
        cv2.cvtColor(x, cv2.COLOR_BGR2LAB).astype(int) for x in (restored, original_of(mono))
    )
    assert np.abs(lab_r[..., 1:] - lab_o[..., 1:]).mean() < 3


def test_a_new_restored_one_replaces_any_other_and_colour_lives_beside_the_styles(admin_user, mono):
    PhotoVariant.objects.create(
        photo=mono, kind="restored", engine="gemini", image_key="restored/g.jpg"
    )
    PhotoVariant.objects.create(
        photo=mono, kind="colorized", engine="zhang2016", image_key="colorized/z.jpg"
    )
    for _round in range(2):
        up = upload(
            admin_user,
            mono,
            restored=as_file(restored_like(mono)),
            colorized=as_file(coloured_like(mono), "c.png"),
        )
        external_versions.run_next()
        up.refresh_from_db()
        external_versions.save(admin_user, up)
    assert list(
        PhotoVariant.objects.filter(photo=mono, kind="restored").values_list("engine", flat=True)
    ) == ["external"]
    assert sorted(
        PhotoVariant.objects.filter(photo=mono, kind="colorized").values_list("engine", flat=True)
    ) == ["external", "zhang2016"]


def test_another_photo_fits_with_doubts_and_needs_confirmation(admin_user, client, mono):
    other = cv2.cvtColor(
        cv2.cvtColor(textured_image(seed=9), cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR
    )
    up = upload(admin_user, mono, restored=as_file(other))
    external_versions.run_next()
    up.refresh_from_db()
    assert up.results["restored"]["quality"] == "doubts"
    with pytest.raises(external_versions.NeedsConfirmation):
        external_versions.save(admin_user, up)
    client.force_login(admin_user)
    page = client.get(reverse("external_upload_status", args=[up.pk])).content.decode()
    assert "Encaja con dudas" in page and "hx-confirm" in page
    response = client.post(reverse("external_upload_save", args=[up.pk]), {"confirmed": "1"})
    assert response.status_code == 302
    assert PhotoVariant.objects.filter(photo=mono, kind="restored", engine="external").exists()


def test_files_that_are_not_images_or_too_big_are_refused(admin_user, mono, settings):
    with pytest.raises(external_versions.UploadError, match="no es una imagen"):
        upload(admin_user, mono, restored=SimpleUploadedFile("a.txt", b"hello"))
    settings.EXTERNAL_VERSION_MAX_UPLOAD_MB = 0
    with pytest.raises(external_versions.UploadError, match="pesa demasiado"):
        upload(admin_user, mono, restored=as_file(restored_like(mono)))
    settings.EXTERNAL_VERSION_MAX_UPLOAD_MB = 25
    settings.EXTERNAL_VERSION_MAX_PIXELS = 1000
    with pytest.raises(external_versions.UploadError, match="demasiados píxeles"):
        upload(admin_user, mono, restored=as_file(restored_like(mono)))


def test_the_saved_version_has_no_metadata(admin_user, mono):
    up = upload(admin_user, mono, restored=as_file(restored_like(mono), fmt="JPEG", exif=True))
    external_versions.run_next()
    up.refresh_from_db()
    external_versions.save(admin_user, up)
    variant = PhotoVariant.objects.get(photo=mono)
    assert b"Exif" not in variant_storage.path(variant.image_key).read_bytes()


def test_previews_not_saved_go_after_a_day(admin_user, mono):
    up = upload(admin_user, mono, restored=as_file(restored_like(mono)))
    external_versions.run_next()
    up.refresh_from_db()
    key = up.results["restored"]["key"]
    later = timezone.now() + datetime.timedelta(hours=25)
    assert external_versions.purge(later) == 1
    assert not ExternalUpload.objects.exists()
    assert FileCleanup.objects.filter(name=key).exists()
    assert not PhotoVariant.objects.exists()


def test_discarding_saves_nothing(admin_user, client, mono):
    up = upload(admin_user, mono, restored=as_file(restored_like(mono)))
    external_versions.run_next()
    client.force_login(admin_user)
    client.post(reverse("external_upload_discard", args=[up.pk]))
    assert not ExternalUpload.objects.exists() and not PhotoVariant.objects.exists()


def test_the_sheet_posts_the_images_and_shows_the_previews(admin_user, client, mono):
    client.force_login(admin_user)
    page = client.get(reverse("external_upload", args=[mono.pk])).content.decode()
    assert 'name="restored"' in page and 'name="colorized"' in page and "Solo el color" in page
    client.post(
        reverse("external_upload", args=[mono.pk]),
        {
            "restored": as_file(restored_like(mono)),
            "tool": "gemini",
            "color_only": "1",
            "panel": "1",
            "hint": "ojos azules",
        },
    )
    up = ExternalUpload.objects.get()
    assert up.results["panel"] == {"hint": "ojos azules"}
    external_versions.run_next()
    page = client.get(reverse("external_upload_status", args=[up.pk])).content.decode()
    assert "Encaja perfectamente" in page and "Guardar" in page and "Descartar" in page
    for side in ("before", "after"):
        response = client.get(reverse("external_upload_image", args=[up.pk, "restored", side]))
        assert response.status_code == 200 and response["Content-Type"] == "image/jpeg"


def test_the_version_says_it_was_made_outside(admin_user, alice, client, mono):
    up = upload(admin_user, mono, restored=as_file(restored_like(mono)))
    external_versions.run_next()
    up.refresh_from_db()
    external_versions.save(admin_user, up)
    client.force_login(alice)
    page = client.get(
        reverse("photo_detail", args=[mono.pk]) + "?v=restored&edit=1"
    ).content.decode()
    assert "Editada fuera con IA (Gemini): puede no ser exacta." in page
    gallery = client.get(reverse("gallery") + "?color=restored_external").content.decode()
    assert f"/photos/{mono.pk}/" in gallery


def test_the_admin_filter_lists_photos_to_restore_without_a_restored_one(
    admin_user, client, mono, photo
):
    Photo.objects.filter(pk=mono.pk).update(needs_restore=True)
    client.force_login(admin_user)
    gallery = client.get(reverse("gallery") + "?color=to_edit_outside").content.decode()
    assert f"/photos/{mono.pk}/" in gallery
