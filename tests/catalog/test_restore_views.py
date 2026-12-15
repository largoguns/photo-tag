"""Restored versions (docs/spec/restore.md): jobs and previews, the photo page and its three
versions, colorizing from the restored one, gallery, batches, export and the report."""

import csv

import cv2
import numpy as np
import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils import translation

from accounts.models import AuditLog
from catalog.models import ColorizeBatch, ColorizeJob, FileCleanup, Photo, PhotoVariant
from catalog.services import colorize_batches, colorize_jobs, variant_storage
from scanner.services import colorize, images, rotation
from tests.catalog.test_colorize_jobs import FakeEngine
from tests.catalog.test_photo_view import complete, is_view_mode, page  # noqa: F401
from tests.scanner.test_restore import specks, textured

pytestmark = pytest.mark.django_db
Status = ColorizeJob.Status
Operation = ColorizeJob.Operation
Mode = Photo.ColorMode


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture(autouse=True)
def fake_engine(settings, monkeypatch):
    monkeypatch.setattr(colorize, "ENGINES", {"fake": FakeEngine})
    settings.COLORIZE_ENGINE = "fake"


@pytest.fixture
def dusty(photo):
    """A colour photo with specks, marked «Para restaurar»."""
    image, _points = specks(textured(), count=120)
    images.save_photo(image, photo.file_name)
    images.make_thumbnails(photo.file_name)
    Photo.objects.filter(pk=photo.pk).update(
        color_mode=Mode.COLOR,
        needs_restore=True,
        color_metrics={"restore": {"cast": 2.0, "chroma": 20.0, "dust_per_mp": 90.0}},
    )
    photo.refresh_from_db()
    return photo


def restore_now(user, photo, options=None):
    job = colorize_jobs.enqueue_restore(user, photo, options)
    assert colorize_jobs.run_next_restore() == job
    job.refresh_from_db()
    assert job.status == Status.DONE, job.error
    return job.variant


@pytest.fixture
def restored(dusty, alice):
    return restore_now(alice, dusty)


# --- Jobs ---------------------------------------------------------------------------------


def test_restoring_makes_a_variant_the_size_of_the_original(dusty, alice):
    original = images.photo_path(dusty.file_name).read_bytes()

    variant = restore_now(alice, dusty)

    assert variant.kind == PhotoVariant.Kind.RESTORED and variant.engine == "classic"
    assert variant.image_key.startswith("restored/") and variant.created_by == alice
    image = cv2.imread(str(variant_storage.path(variant.image_key)))
    assert image.shape[:2] == (dusty.height, dusty.width)
    assert images.photo_path(dusty.file_name).read_bytes() == original
    assert AuditLog.objects.filter(action="restore.request").exists()


def test_regenerating_replaces_the_restored_version(restored, alice):
    again = restore_now(alice, restored.photo, {"dust": False})

    assert PhotoVariant.objects.filter(kind=PhotoVariant.Kind.RESTORED).count() == 1
    assert again.options["dust"] is False
    assert FileCleanup.objects.filter(name=restored.image_key).exists()


def test_restoring_has_its_own_turn_and_previews_go_first(dusty, alice, bob):
    """A colorize job running does not hold restoring back, and a preview (seconds)
    goes before a full restoration."""
    Photo.objects.filter(pk=dusty.pk).update(color_mode=Mode.SEPIA)
    dusty.refresh_from_db()
    colorizing = colorize_jobs.enqueue(alice, dusty)
    ColorizeJob.objects.filter(pk=colorizing.pk).update(status=Status.RUNNING)
    full = colorize_jobs.enqueue_restore(alice, dusty)
    preview = colorize_jobs.enqueue_preview(bob, dusty)

    assert colorize_jobs.claim_next(colorize_jobs.RESTORING) == preview
    ColorizeJob.objects.filter(pk=preview.pk).update(status=Status.DONE)
    assert colorize_jobs.claim_next(colorize_jobs.RESTORING) == full
    assert colorize_jobs.claim_next() is None  # colorizing: one is running


def test_the_same_limits_as_colorizing(dusty, alice):
    photos = [dusty] + [
        Photo.objects.create(
            scan=dusty.scan, file_name=dusty.file_name, index=i, width=800, height=600
        )
        for i in range(1, 6)
    ]
    for photo in photos[:5]:
        colorize_jobs.enqueue_restore(alice, photo)
    assert colorize_jobs.enqueue_restore(alice, photos[0]).photo == photos[0]  # the same one
    with pytest.raises(colorize_jobs.ColorizeError):
        colorize_jobs.enqueue_restore(alice, photos[5])
    # Colorizing keeps its own count.
    Photo.objects.filter(pk=photos[5].pk).update(color_mode=Mode.SEPIA)
    photos[5].refresh_from_db()
    assert colorize_jobs.enqueue(alice, photos[5]).operation == Operation.COLORIZE


def test_turning_the_photo_discards_the_restored_version(restored, alice):
    rotation.request_rotation(alice, restored.photo)
    rotation.apply_pending_rotations()
    assert not PhotoVariant.objects.filter(kind=PhotoVariant.Kind.RESTORED).exists()


# --- The sheet: preview -------------------------------------------------------------------


def test_the_preview_in_the_comparator(client, dusty, alice, admin_user):
    client.force_login(admin_user)
    url = reverse("restore_preview", args=[dusty.pk])

    waiting = client.post(url, {"preset": "custom", "dust": "on"}).content.decode()
    job = ColorizeJob.objects.get(operation=Operation.RESTORE_PREVIEW)
    assert job.options["dust"] is True and job.options["scratches"] is False
    assert "Preparando la vista previa" in waiting and f"job={job.pk}" in waiting

    colorize_jobs.run_next_restore()
    ready = client.get(url, {"job": job.pk}).content.decode()

    assert "data-comparator" in ready
    after = reverse("restore_preview_image", args=[job.pk, "after"])
    assert after in ready
    response = client.get(after)
    assert response.status_code == 200 and response["Content-Type"] == "image/jpeg"
    image = cv2.imdecode(np.frombuffer(b"".join(response.streaming_content), np.uint8), 1)
    assert max(image.shape[:2]) <= 1000


def test_a_new_preview_replaces_the_previous_one(client, dusty, superadmin, admin_user):
    client.force_login(admin_user)
    url = reverse("restore_preview", args=[dusty.pk])
    client.post(url, {"preset": "auto"})
    colorize_jobs.run_next_restore()
    first = ColorizeJob.objects.get()
    client.post(url, {"preset": "auto"})

    assert ColorizeJob.objects.get().pk != first.pk
    assert FileCleanup.objects.filter(name=first.options["after"]).exists()
    # Previews are personal, also between administrators.
    client.force_login(superadmin)
    second = ColorizeJob.objects.get()
    assert client.get(url, {"job": second.pk}).status_code == 404


def test_old_previews_are_purged(dusty, alice):
    from datetime import timedelta

    from django.utils import timezone

    colorize_jobs.enqueue_preview(alice, dusty)
    colorize_jobs.run_next_restore()
    assert colorize_jobs.purge_previews(timezone.now() + timedelta(hours=7)) == 1
    assert not ColorizeJob.objects.exists()


# --- The photo page -----------------------------------------------------------------------


def test_restaurar_is_in_the_actions_bar_without_a_suggestion(client, dusty, alice, admin_user):
    client.force_login(admin_user)
    content = page(client, dusty, edit="1")

    assert 'id="restore-box"' in content and 'data-open-sheet="restore-sheet"' in content
    assert "Automático" in content and "Ajustar" in content and "data-restore-preview" in content
    assert "¿Restaurarla?" not in content  # no suggestion (fix-photo-view-ui)
    assert "Para restaurar" in client.get(reverse("gallery")).content.decode()  # its filter stays

    client.force_login(alice)  # restoring is the administrators' work
    content = page(client, dusty, edit="1")
    assert 'id="restore-box"' not in content and 'data-open-sheet="restore-sheet"' not in content


def test_saving_follows_the_job_to_the_restored_version(client, dusty, alice, admin_user):
    client.force_login(admin_user)
    url = reverse("restore_box", args=[dusty.pk])
    box = client.post(url, {"preset": "auto"}, HTTP_HX_REQUEST="true").content.decode()
    job = ColorizeJob.objects.get(operation=Operation.RESTORE)
    assert "Restauración en cola" in box and f"job={job.pk}" in box

    colorize_jobs.run_next_restore()
    response = client.get(url, {"job": job.pk}, HTTP_HX_REQUEST="true")

    assert response["HX-Redirect"].endswith("?edit=1&v=restored")


def test_three_versions_with_their_url(client, restored, alice):
    photo = restored.photo
    Photo.objects.filter(pk=photo.pk).update(color_mode=Mode.SEPIA)
    photo.refresh_from_db()
    colorize_jobs.enqueue(alice, photo)
    colorize_jobs.run_next()
    client.force_login(alice)

    content = page(client, photo, edit="1", v="restored")

    switch = content.split('class="segmented color-switch"', 1)[1].split("</nav>", 1)[0]
    assert "--count: 3; --index: 1;" in switch and 'data-active="restored"' in switch
    assert switch.index("Original") < switch.index("Restaurada") < switch.index("Color")
    assert "?v=restored" in switch and "?v=color" in switch
    frame = content.split('id="photo-frame"', 1)[0].rsplit("<div", 1)[1]
    assert "show-restored" in frame
    assert reverse("restored_image", args=[photo.pk, "1600"]) in content
    assert 'class="photo-facts colorized-panel restored-panel"' in content
    assert 'data-action="draw-face"' not in content  # cataloging is on the original
    assert reverse("restored_download", args=[photo.pk]) in content
    assert "Polvo y motas (intensidad media) · arañazos · color · contraste" in content


def test_the_immersive_view_holds_the_restored_version(client, complete, restored, alice):  # noqa: F811
    photo = restored.photo
    client.force_login(alice)

    content = page(client, photo, v="restored")

    assert is_view_mode(content)
    assert 'class="immersive restored-on"' in content
    assert 'class="photo-restored"' in content
    bar = content.split('class="immersive-bar"', 1)[1].split("</header>", 1)[0]
    assert "color-switch compact" in bar and 'data-color-version="restored"' in bar
    assert 'data-notice="restored"' in bar


def test_download_and_delete(client, restored, alice, bob, settings, admin_user):
    photo = restored.photo
    client.force_login(bob)
    response = client.get(reverse("restored_download", args=[photo.pk]))
    assert response.status_code == 200 and "restaurada" in response["Content-Disposition"]
    assert client.post(reverse("restored_delete", args=[photo.pk])).status_code == 403
    client.force_login(alice)  # who restored it, but not an administrator
    assert client.post(reverse("restored_delete", args=[photo.pk])).status_code == 403

    client.force_login(admin_user)
    client.post(reverse("restored_delete", args=[photo.pk]))

    assert not PhotoVariant.objects.exists()


def test_images_need_a_session(client, restored):
    assert client.get(reverse("restored_image", args=[restored.photo_id, "400"])).status_code == 302


# --- Colorizing from the restored version -------------------------------------------------


def test_colorizing_from_the_restored_version_and_the_stale_notice(
    client, restored, alice, admin_user
):
    photo = restored.photo
    Photo.objects.filter(pk=photo.pk).update(color_mode=Mode.SEPIA)
    client.force_login(admin_user)
    sheet = page(client, photo, edit="1")
    assert 'name="from_restored"' in sheet and "Usar la versión restaurada" in sheet

    client.post(reverse("colorize_box", args=[photo.pk]), {"saturation": "1", "from_restored": "1"})
    colorize_jobs.run_next()
    colour = PhotoVariant.objects.get(kind=PhotoVariant.Kind.COLORIZED)
    assert colour.options["source"] == "restored"
    assert colour.options["restored_at"] == restored.created_at.isoformat()
    content = page(client, photo, v="color", edit="1")
    assert "La versión restaurada" in content
    assert "Se hizo con una versión restaurada anterior" not in content

    restore_now(alice, photo, {"grain": True})

    assert "Se hizo con una versión restaurada anterior" in page(client, photo, v="color", edit="1")


# --- Gallery ------------------------------------------------------------------------------


def gallery_ids(client, **params):
    response = client.get(reverse("gallery"), params)
    return [pk for block in response.context["blocks"] for pk in block.ids]


def test_gallery_filters(client, dusty, alice, admin_user):
    other = Photo.objects.create(
        scan=dusty.scan, file_name=dusty.file_name, index=1, width=800, height=600
    )
    # «Para restaurar» is in «Trabajo de edición»: administrators only.
    client.force_login(alice)
    assert set(gallery_ids(client, color="to_restore")) == {dusty.pk, other.pk}
    client.force_login(admin_user)
    assert gallery_ids(client, color="to_restore") == [dusty.pk]
    assert gallery_ids(client, color="restored") == []

    restore_now(alice, dusty)

    assert gallery_ids(client, color="to_restore") == []
    assert gallery_ids(client, color="restored") == [dusty.pk]
    assert other.pk not in gallery_ids(client, color="colorized")


def test_restored_thumbnails_only_for_who_chose_them(client, restored, alice):
    photo = restored.photo
    client.force_login(alice)

    def thumbnail():
        response = client.get(reverse("gallery"), {"block": "0"}, HTTP_HX_REQUEST="true")
        return response.content.decode()

    restored_url = reverse("restored_image", args=[photo.pk, "400"])
    assert restored_url not in thumbnail()
    client.post(reverse("profile"), {"save_gallery": "1", "gallery_restored": "1"})
    alice.refresh_from_db()
    assert alice.gallery_restored
    assert restored_url in thumbnail()


def test_colour_thumbnails_only_for_who_chose_them_and_over_the_restored(client, restored, alice):
    photo = restored.photo
    old = PhotoVariant.objects.create(photo=photo, engine="zhang2016", image_key="old.jpg")
    newest = PhotoVariant.objects.create(photo=photo, engine="ddcolor", image_key="new.jpg")
    client.force_login(alice)

    def thumbnail():
        response = client.get(reverse("gallery"), {"block": "0"}, HTTP_HX_REQUEST="true")
        return response.content.decode()

    colour_url = reverse("color_image", args=[photo.pk, "400"])
    restored_url = reverse("restored_image", args=[photo.pk, "400"])
    assert colour_url not in thumbnail()
    client.post(
        reverse("profile"), {"save_gallery": "1", "gallery_restored": "1", "gallery_colorized": "1"}
    )
    alice.refresh_from_db()
    assert alice.gallery_colorized and alice.gallery_restored
    html = thumbnail()
    # The colour version wins, the newest one (the one the photo page shows first).
    assert colour_url in html and restored_url not in html
    assert f"c{newest.pk}-" in html and f"c{old.pk}-" not in html


# --- Batches ------------------------------------------------------------------------------


def test_a_batch_from_the_selection(client, dusty, admin_user, alice):
    other = Photo.objects.create(
        scan=dusty.scan, file_name=dusty.file_name, index=1, width=800, height=600
    )
    restore_now(alice, other)
    client.force_login(admin_user)
    sheet = client.get(reverse("admin_restore_batch_sheet"), {"ids": f"{dusty.pk},{other.pk}"})
    assert "1 de 2 fotos no tiene versión restaurada" in sheet.content.decode()

    client.post(
        reverse("admin_restore_batch"),
        {"ids": f"{dusty.pk},{other.pk}", "preset": "custom", "dust": "on", "contrast": "on"},
    )

    batch = ColorizeBatch.objects.get()
    assert batch.operation == "restore" and batch.total == 1
    assert batch.options["scratches"] is False and batch.options["contrast"] is True
    colorize_batches.feed()
    job = ColorizeJob.objects.get(batch=batch)
    assert job.operation == Operation.RESTORE and job.photo == dusty
    assert AuditLog.objects.filter(action="restore.batch").exists()


def test_restore_every_photo_to_restore_and_only_admins(client, dusty, alice, admin_user):
    client.force_login(alice)
    assert client.post(reverse("admin_restore_batch"), {"all": "1"}).status_code == 403
    client.force_login(admin_user)
    admin_page = client.get(reverse("admin_colorize")).content.decode()
    assert "Versiones restauradas" in admin_page and "Restaurar 1 foto" in admin_page

    client.post(reverse("admin_restore_batch"), {"all": "1", "preset": "auto"})

    assert ColorizeBatch.objects.get().pending == [dusty.pk]


def test_the_gallery_selection_offers_restoring(client, dusty, admin_user):
    client.force_login(admin_user)
    content = client.get(reverse("gallery")).content.decode()
    assert 'data-selection="restore"' in content


# --- Report --------------------------------------------------------------------


def test_the_report_and_marking_old_photos(dusty, tmp_path):
    Photo.objects.filter(pk=dusty.pk).update(color_metrics={}, needs_restore=False)
    target = tmp_path / "report.csv"

    call_command("restore_report", str(target))
    rows = list(csv.DictReader(target.open()))
    assert rows[0]["photo_id"] == str(dusty.pk) and rows[0]["needs_restore"] == "1"
    dusty.refresh_from_db()
    assert not dusty.needs_restore  # nothing saved

    call_command("restore_report", str(target), "--save")
    dusty.refresh_from_db()
    assert dusty.needs_restore and dusty.color_metrics["restore"]["dust_per_mp"] > 40
