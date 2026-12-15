"""Eye colour with the database (docs/spec/eye-color.md): samples and references, the
correction when a coloured version is saved, the «Ojos» tool, batches, undoing and who
may do it. The mesh is replaced by the synthetic eyes' own points."""

import datetime
import io
import json
from datetime import timedelta

import cv2
import numpy as np
import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from catalog.models import (
    ColorizeJob,
    EyeFixBatch,
    EyeFixJob,
    EyeSample,
    Face,
    Person,
    PersonEyeColor,
    Photo,
    PhotoVariant,
    Scan,
)
from catalog.services import colorize_jobs, eye_colors, eye_fix_jobs, variant_storage
from scanner.services import colorize, eye_color, face_mesh, images
from tests.scanner.test_eye_color import BLUE, BROWN, SCLERA, SKIN, eye_points

pytestmark = pytest.mark.django_db

Status = EyeFixJob.Status
FACE = (300, 200, 240, 280)  # x, y, w, h of the face in a 1000×800 photo


def eye_centres(x, y, w, h):
    return [(x + 0.3 * w, y + 0.4 * h), (x + 0.7 * w, y + 0.4 * h)], 0.07 * w


def paint(image, iris, box=FACE):
    centres, radius = eye_centres(*box)
    for cx, cy in centres:
        axes = (int(2.2 * radius), int(1.1 * radius))
        cv2.ellipse(image, (int(cx), int(cy)), axes, 0, 0, 360, SCLERA, -1)
        cv2.circle(image, (int(cx), int(cy)), int(radius), iris, -1)
        cv2.circle(image, (int(cx), int(cy)), int(radius * 0.28), (15, 15, 15), -1)
    return image


def fake_mesh(image, box):
    centres, radius = eye_centres(box.x, box.y, box.w, box.h)
    points = np.zeros((face_mesh.POINTS, 2))
    for index, centre in enumerate(centres):
        eye_points(points, index, centre, radius)
    return points


@pytest.fixture(autouse=True)
def mesh(monkeypatch, settings):
    monkeypatch.setattr(face_mesh, "points_for_face", fake_mesh)


@pytest.fixture
def person(db):
    return Person.objects.create(display_name="Mamá")


def new_photo(person, iris=BROWN, mode=Photo.ColorMode.COLOR, date=None, index=0, name=None):
    scan, _created = Scan.objects.get_or_create(
        sha256="e" * 64, defaults={"reviewed": True, "file_name": "eyes.jpg"}
    )
    image = paint(np.full((800, 1000, 3), SKIN, np.uint8), iris)
    file_name = name or f"eeeeeeeeeeee_{index:02d}.jpg"
    images.save_photo(image, file_name)
    images.make_thumbnails(file_name)
    photo = Photo.objects.create(
        scan=scan,
        file_name=file_name,
        index=index,
        width=1000,
        height=800,
        color_mode=mode,
        date_value=date or datetime.date(2020, 6, 1),
        date_precision=Photo.DatePrecision.EXACT,
    )
    x, y, w, h = FACE
    centres, _radius = eye_centres(*FACE)
    Face.objects.create(
        photo=photo,
        x=x,
        y=y,
        w=w,
        h=h,
        person=person,
        landmarks=[list(c) for c in centres] + [[x + w / 2, y + h * 0.6]] * 3,
        sharpness=400,
    )
    return photo


def blue_reference(person):
    return eye_colors.set_manual(person, eye_color.EYE_PRESETS[eye_color.BLUE])


def save_colorized(photo, user=None, iris=BROWN, engine="fake", fix=True):
    """A coloured version as an engine made it (brown eyes) and, with `fix`, its eyes
    corrected by hand as a batch does (saving never corrects them)."""
    image = paint(np.full((800, 1000, 3), SKIN, np.uint8), iris)
    job = ColorizeJob(photo=photo, engine=engine, requested_by=user, options={"saturation": 1})
    variant = colorize_jobs._save_variant(job, colorize.encode_jpeg(image))
    return fix_now(variant) if fix else variant


def fix_now(variant):
    job = EyeFixJob.objects.create(
        variant=variant, apply_directly=True, status=EyeFixJob.Status.RUNNING
    )
    eye_fix_jobs.run(job)
    if job.status == EyeFixJob.Status.APPLIED:
        job.delete()  # a correction of the past: no job of it is left around
    variant.refresh_from_db()
    return variant


def iris_label(variant, key=None):
    image = cv2.imread(str(variant_storage.path(key or variant.image_key)))
    box = eye_color.FaceBox(*FACE)
    measured = eye_color.measure_face(image, box, fake_mesh(image, box), min_radius=3)
    return eye_color.label_for(measured.lab)


# --- Samples and references -------------------------------------------------------------


def test_colour_photos_are_measured_and_give_a_reference(data_dirs, person):
    new_photo(person, BLUE)
    rows = eye_colors.measure_and_refresh()
    sample = EyeSample.objects.get()
    assert sample.rejected_reason == "" and sample.radius >= 6
    row = rows[person.pk]
    assert row.label == eye_color.BLUE and row.source == PersonEyeColor.Source.AUTO
    assert row.samples == 1 and row.confident  # one big iris on a recent photo
    assert eye_colors.measure_pending() == set()  # never measured twice


def test_no_samples_from_monochrome_photos_or_babies(data_dirs, person):
    new_photo(person, BLUE, mode=Photo.ColorMode.GRAYSCALE)
    assert eye_colors.measure_pending() == set()
    Person.objects.filter(pk=person.pk).update(birth_date=datetime.date(2019, 1, 1))
    person.refresh_from_db()
    new_photo(person, BLUE, date=datetime.date(2020, 3, 1), index=1)
    eye_colors.measure_and_refresh()
    assert EyeSample.objects.get().rejected_reason == eye_color.BABY
    assert not PersonEyeColor.objects.get(person=person).has_color


def test_samples_never_come_from_coloured_versions(data_dirs, person):
    photo = new_photo(person, BROWN, mode=Photo.ColorMode.GRAYSCALE)
    blue_reference(person)
    save_colorized(photo)  # blue eyes in the version
    eye_colors.measure_and_refresh(all_persons=True)
    assert not EyeSample.objects.exists()


def test_a_manual_reference_is_not_recalculated(data_dirs, person):
    new_photo(person, BROWN)
    blue_reference(person)
    eye_colors.measure_and_refresh()
    row = PersonEyeColor.objects.get(person=person)
    assert row.source == PersonEyeColor.Source.MANUAL and row.label == eye_color.BLUE
    assert row.auto["label"] in (eye_color.BROWN, eye_color.DARK_BROWN)
    row = eye_colors.set_automatic(person)
    assert row.label in (eye_color.BROWN, eye_color.DARK_BROWN)


# --- Saving a coloured version ----------------------------------------------------------


@pytest.fixture
def mono(data_dirs, person):
    return new_photo(person, BROWN, mode=Photo.ColorMode.GRAYSCALE)


def test_saving_a_coloured_version_leaves_the_eyes_alone(mono, person, admin_user):
    """The eyes are corrected only by hand: saving keeps the engine's image as it is."""
    blue_reference(person)
    variant = save_colorized(mono, admin_user, fix=False)
    assert variant.raw_key == "" and "eye_fix" not in variant.options
    assert iris_label(variant) in (eye_color.BROWN, eye_color.DARK_BROWN)
    assert not EyeFixJob.objects.exists()


def test_correcting_a_coloured_version_by_hand(mono, person, admin_user):
    blue_reference(person)
    variant = save_colorized(mono, admin_user)
    assert variant.raw_key and variant.raw_key != variant.image_key
    assert variant.options["eye_fix_version"] == eye_colors.VERSION
    entry = variant.options["eye_fix"][0]
    assert entry["applied"] and entry["person_id"] == person.pk and not entry["manual"]
    assert iris_label(variant) in (eye_color.BLUE, eye_color.GRAY)
    assert iris_label(variant, variant.raw_key) in (eye_color.BROWN, eye_color.DARK_BROWN)
    assert eye_colors.corrected_names(variant) == ["Mamá"]


def test_without_a_reference_nothing_changes(mono, person):
    variant = save_colorized(mono)
    assert variant.raw_key == ""
    assert variant.options["eye_fix"][0]["reason"] == eye_color.NO_REFERENCE


def test_disabled_and_doubtful_references_are_not_used(mono, person):
    blue_reference(person)
    eye_colors.set_disabled(person, True)
    assert save_colorized(mono).options["eye_fix"][0]["reason"] == eye_color.DISABLED
    PersonEyeColor.objects.filter(person=person).update(disabled=False, confident=False)
    assert save_colorized(mono).options["eye_fix"][0]["reason"] == eye_color.NOT_CONFIDENT


def test_restored_versions_are_not_corrected(mono, person):
    blue_reference(person)
    image = paint(np.full((800, 1000, 3), SKIN, np.uint8), BROWN)
    job = ColorizeJob(photo=mono, engine="classic", options={})
    variant = colorize_jobs._save_variant(
        job, colorize.encode_jpeg(image), PhotoVariant.Kind.RESTORED
    )
    assert variant.raw_key == "" and "eye_fix" not in variant.options


def test_a_failure_leaves_the_version_as_the_engine_made_it(mono, person, monkeypatch):
    blue_reference(person)

    def boom(*args, **kwargs):
        raise RuntimeError("mesh exploded")

    monkeypatch.setattr(eye_color, "fix", boom)
    variant = save_colorized(mono)
    assert variant.raw_key == "" and "eye_fix" not in variant.options
    assert "mesh exploded" in EyeFixJob.objects.get().error  # a failed job is kept
    assert iris_label(variant) in (eye_color.BROWN, eye_color.DARK_BROWN)


def test_versions_saved_in_web_are_left_alone_too(mono, person, admin_user):
    """External uploads and trials kept: no job corrects them on its own."""
    blue_reference(person)
    image = paint(np.full((800, 1000, 3), SKIN, np.uint8), BROWN)
    key, size = variant_storage.store(colorize.encode_jpeg(image))
    job = ColorizeJob(photo=mono, engine="external", requested_by=admin_user, options={})
    variant = colorize_jobs._save_variant(job, None, stored=(key, size))
    assert variant.raw_key == "" and variant.image_key == key
    assert not EyeFixJob.objects.exists()


# --- The «Ojos» tool --------------------------------------------------------------------


@pytest.fixture
def variant(mono, person):
    return save_colorized(mono)  # no reference yet: as the engine made it


def preview(user, variant, person, hex_value="#3a78c2", save=True):
    face = Face.objects.get(photo=variant.photo)
    faces = [{"face_id": face.pk, "mode": "color", "hex": hex_value, "intensity": 1}]
    job = eye_fix_jobs.request_preview(user, variant, faces, [person.pk] if save else [])
    eye_fix_jobs.run_tool_jobs()
    job.refresh_from_db()
    return job


def test_preview_then_apply(variant, person, admin_user):
    job = preview(admin_user, variant, person)
    assert job.status == Status.PREVIEW and job.preview_key
    assert variant_storage.path(job.preview_key).exists()
    variant.refresh_from_db()
    assert variant.raw_key == ""  # nothing applied yet
    eye_fix_jobs.request_apply(admin_user, job)
    eye_fix_jobs.run_tool_jobs()
    job.refresh_from_db()
    variant.refresh_from_db()
    assert job.status == Status.APPLIED
    assert variant.raw_key and variant.image_key != variant.raw_key
    for size in (400, 800, 1600):
        assert variant_storage.thumb_path(variant.image_key, size).exists()
    entry = variant.options["eye_fix"][0]
    assert entry["manual"] and entry["mode"] == "color" and entry["lab"]
    assert iris_label(variant) in (eye_color.BLUE, eye_color.GRAY)
    row = PersonEyeColor.objects.get(person=person)
    assert row.source == PersonEyeColor.Source.MANUAL and row.confident
    assert not variant_storage.path(job.preview_key).exists()


def test_a_preview_with_a_face_left_untouched_shows_its_status(variant, person, admin_user, client):
    """«No tocar» leaves a reason for the face: the status (polled while the worker works)
    must still render, or the sheet stays at «En cola…»."""
    client.force_login(admin_user)
    face = Face.objects.get(photo=variant.photo)
    response = client.post(
        reverse("eye_tool_preview", args=[variant.pk]),
        {"faces": json.dumps([{"face_id": face.pk, "mode": "skip"}])},
    )
    assert response.status_code == 200
    # Its own target: inside #photo-workspace it would replace the whole photo.
    assert 'hx-target="this"' in response.content.decode()
    eye_fix_jobs.run_tool_jobs()
    job = EyeFixJob.objects.get()
    assert job.status == Status.PREVIEW
    status = client.get(reverse("eye_tool_status", args=[job.pk]))
    assert status.status_code == 200
    assert 'data-eye-status="preview"' in status.content.decode()
    assert client.get(reverse("eye_tool", args=[variant.photo_id])).status_code == 200


def test_remove_adjustments_goes_back_to_the_engine(variant, person, admin_user):
    job = preview(admin_user, variant, person, save=False)
    eye_fix_jobs.request_apply(admin_user, job)
    eye_fix_jobs.run_tool_jobs()
    variant.refresh_from_db()
    raw = variant.raw_key
    eye_fix_jobs.request_remove(admin_user, variant)
    eye_fix_jobs.run_tool_jobs()
    variant.refresh_from_db()
    assert variant.image_key == raw and variant.raw_key == ""
    assert variant.options["eye_fix_removed"]


def test_a_new_preview_discards_the_previous(variant, person, admin_user):
    first = preview(admin_user, variant, person)
    second = preview(admin_user, variant, person, "#2a8a4a")
    first.refresh_from_db()
    assert first.status == Status.DISCARDED and second.status == Status.PREVIEW
    eye_fix_jobs.purge()
    first.refresh_from_db()
    assert first.preview_key == ""


def test_previews_are_dropped_after_a_day(variant, person, admin_user):
    job = preview(admin_user, variant, person)
    path = variant_storage.path(job.preview_key)
    eye_fix_jobs.purge(timezone.now() + timedelta(hours=25))
    job.refresh_from_db()
    assert job.status == Status.DISCARDED and not path.exists()


def test_the_intensity_and_choices_are_checked(variant, person):
    face = Face.objects.get(photo=variant.photo)
    faces = eye_fix_jobs.clean_faces(
        variant,
        [
            {"face_id": face.pk, "mode": "color", "hex": "#123456", "intensity": 9},
            {"face_id": 99999, "mode": "color", "hex": "#123456"},
            {"face_id": face.pk, "mode": "paint"},
        ],
    )
    assert len(faces) == 1 and faces[0]["intensity"] == 1.2 and len(faces[0]["lab"]) == 3


# --- Batches, the nightly job and undoing -----------------------------------------------


def test_a_changed_reference_is_corrected_again_only_by_hand(mono, person, admin_user):
    blue_reference(person)
    variant = save_colorized(mono)
    raw = variant.raw_key
    assert eye_colors.pending_variants() == []
    eye_colors.set_manual(person, eye_color.EYE_PRESETS[eye_color.GREEN])
    assert eye_colors.pending_variants() == [variant]
    eye_fix_jobs.nightly()  # measures, never corrects
    assert not EyeFixBatch.objects.exists() and iris_label(variant) == eye_color.BLUE
    batch = eye_fix_jobs.create_batch(admin_user, {"type": "all"})
    eye_fix_jobs.run_batch_chunk()
    variant.refresh_from_db()
    batch.refresh_from_db()
    assert batch.status == EyeFixBatch.Status.DONE and batch.done_count == 1
    assert variant.raw_key == raw  # always from the engine's image
    assert iris_label(variant) == eye_color.GREEN
    assert eye_colors.pending_variants() == []


def test_faces_set_by_hand_are_respected(variant, person, admin_user):
    job = preview(admin_user, variant, person, save=False)
    eye_fix_jobs.request_apply(admin_user, job)
    eye_fix_jobs.run_tool_jobs()
    blue_reference(person)
    assert eye_colors.pending_variants() == []
    plan = eye_colors.plan_scope({"type": "all"}, {"redo": True})
    assert plan["faces"] == 0 and plan["skipped"] == {eye_colors.MANUAL: 1}
    plan = eye_colors.plan_scope({"type": "all"}, {"redo": True, "redo_manual": True})
    assert plan["faces"] == 1
    batch = eye_fix_jobs.create_batch(admin_user, {"type": "all"}, {"redo": 1, "redo_manual": 1})
    eye_fix_jobs.run_batch_chunk()
    variant.refresh_from_db()
    assert not variant.options["eye_fix"][0]["manual"]
    assert batch.jobs.get().status == Status.APPLIED


def test_calculating_changes_nothing_and_counts_skips(mono, person, data_dirs):
    other = Person.objects.create(display_name="Aly")
    blue_reference(person)
    variant = save_colorized(mono)
    PhotoVariant.objects.filter(pk=variant.pk).update(options={})  # made before this
    Face.objects.create(photo=mono, x=10, y=10, w=50, h=50, person=other)
    Face.objects.create(photo=mono, x=80, y=10, w=50, h=50)
    before = PhotoVariant.objects.get(pk=variant.pk).image_key
    plan = eye_colors.plan_scope({"type": "all"})
    assert plan["versions"] == 1 and plan["faces"] == 1
    assert plan["skipped"] == {eye_color.NO_REFERENCE: 2}
    assert PhotoVariant.objects.get(pk=variant.pk).image_key == before
    assert not EyeFixJob.objects.exists()


def test_only_one_batch_and_pause_resume_cancel(mono, person, admin_user):
    blue_reference(person)
    save_colorized(mono)
    eye_colors.set_manual(person, eye_color.EYE_PRESETS[eye_color.GREEN])
    batch = eye_fix_jobs.create_batch(admin_user, {"type": "all"})
    with pytest.raises(eye_fix_jobs.EyeFixError):
        eye_fix_jobs.create_batch(admin_user, {"type": "all"})
    eye_fix_jobs.pause(admin_user, batch)
    assert eye_fix_jobs.run_batch_chunk() == 0
    eye_fix_jobs.resume(admin_user, batch)
    batch.refresh_from_db()
    assert batch.status == EyeFixBatch.Status.RUNNING
    eye_fix_jobs.cancel(admin_user, batch)
    batch.refresh_from_db()
    assert batch.status == EyeFixBatch.Status.CANCELLED
    assert eye_fix_jobs.run_batch_chunk() == 0
    eye_fix_jobs.create_batch(admin_user, {"type": "all"})  # free again


def test_the_tool_goes_before_a_batch(variant, mono, person, admin_user):
    blue_reference(person)
    face = Face.objects.get(photo=mono)
    EyeFixJob.objects.create(
        variant=variant, faces=[{"face_id": face.pk, "mode": "skip"}], created_by=admin_user
    )
    batch = eye_fix_jobs.create_batch(admin_user, {"type": "all"})
    assert eye_fix_jobs.run_batch_chunk() == 0
    batch.refresh_from_db()
    assert batch.total == 1 and batch.jobs.get().status == Status.QUEUED
    eye_fix_jobs.run_tool_jobs()
    assert eye_fix_jobs.run_batch_chunk() == 1


def test_undo_one_version_and_a_whole_batch(mono, person, admin_user, monkeypatch):
    sent = []
    monkeypatch.setattr(eye_fix_jobs, "_push", lambda *args: sent.append(args) or 1)
    blue_reference(person)
    variant = save_colorized(mono)
    corrected_blue = variant.image_key
    eye_colors.set_manual(person, eye_color.EYE_PRESETS[eye_color.GREEN])
    batch = eye_fix_jobs.create_batch(admin_user, {"type": "all"})
    eye_fix_jobs.run_batch_chunk()
    batch.refresh_from_db()
    assert batch.status == EyeFixBatch.Status.DONE and len(sent) == 1
    assert "1 foto" in eye_fix_jobs.done_text(batch)
    done = batch.jobs.get()
    assert done.report["previous_key"] == corrected_blue
    eye_fix_jobs.request_undo(admin_user, done)
    eye_fix_jobs.run_tool_jobs()
    variant.refresh_from_db()
    assert variant.image_key == corrected_blue  # exactly the state before the batch
    done.refresh_from_db()
    assert done.report["undone"]
    # The whole batch, again from the state before it.
    eye_colors.set_manual(person, eye_color.EYE_PRESETS[eye_color.HAZEL])
    second = eye_fix_jobs.create_batch(admin_user, {"type": "all"})
    eye_fix_jobs.run_batch_chunk()
    eye_fix_jobs.undo_batch(admin_user, second)
    eye_fix_jobs.run_batch_chunk()
    variant.refresh_from_db()
    second.refresh_from_db()
    assert variant.image_key == corrected_blue and second.undoing
    assert second.status == EyeFixBatch.Status.DONE


def test_undo_of_a_never_corrected_version_goes_back_to_the_engine(mono, person, admin_user):
    variant = save_colorized(mono)
    PhotoVariant.objects.filter(pk=variant.pk).update(options={})
    engine_key = variant.image_key
    blue_reference(person)
    batch = eye_fix_jobs.create_batch(admin_user, {"type": "all"})
    eye_fix_jobs.run_batch_chunk()
    done = batch.jobs.get()
    eye_fix_jobs.request_undo(admin_user, done)
    eye_fix_jobs.run_tool_jobs()
    variant.refresh_from_db()
    assert variant.image_key == engine_key and variant.raw_key == ""
    assert "eye_fix" not in variant.options


def test_pending_matches_the_summary_and_administration(mono, person, admin_user, client):
    blue_reference(person)
    variant = save_colorized(mono)
    PhotoVariant.objects.filter(pk=variant.pk).update(options={})
    assert len(eye_colors.pending_variants()) == 1
    assert eye_colors.summary()["pending"] == 1
    client.force_login(admin_user)
    page = client.get(reverse("admin_home")).content.decode()
    assert "1 versión por corregir" in page  # the row of «Imagen e IA»
    assert "ojos por corregir" not in page  # not a task: corrected only by hand


def test_versions_corrected_with_an_older_method_are_corrected_again(mono, person):
    blue_reference(person)
    variant = save_colorized(mono)
    assert eye_colors.pending_variants() == []
    options = dict(variant.options) | {"eye_fix_version": 1}
    PhotoVariant.objects.filter(pk=variant.pk).update(options=options)
    assert [v.pk for v in eye_colors.pending_variants()] == [variant.pk]
    # A face adjusted by hand stays as it was.
    manual = [dict(e, manual=True) for e in options["eye_fix"]]
    PhotoVariant.objects.filter(pk=variant.pk).update(options=options | {"eye_fix": manual})
    assert eye_colors.pending_variants() == []


# --- Screens and permissions ------------------------------------------------------------


def test_screens_for_an_administrator(variant, person, admin_user, client):
    client.force_login(admin_user)
    face = Face.objects.get(photo=variant.photo)
    assert client.get(reverse("eye_tool", args=[variant.photo_id])).status_code == 200
    response = client.post(
        reverse("eye_tool_preview", args=[variant.pk]),
        {"faces": json.dumps([{"face_id": face.pk, "mode": "color", "hex": "#3a78c2"}])},
    )
    assert response.status_code == 200
    job = EyeFixJob.objects.get()
    assert client.get(reverse("eye_tool_status", args=[job.pk])).status_code == 200
    crop = client.get(reverse("eye_crop", args=[variant.pk, face.pk, "before"]))
    assert crop.status_code == 200 and crop["Content-Type"] == "image/jpeg"
    blue_reference(person)
    assert client.get(reverse("person_detail", args=[person.pk])).status_code == 200
    assert client.get(reverse("admin_eye_color")).status_code == 200
    plan = client.post(reverse("admin_eye_plan"), {"scope": "pending"})
    assert plan.status_code == 200


def test_every_photo_view_with_ojos_has_its_sheet(variant, admin_user, client):
    """«Ojos» opens #eye-sheet from «Editar» (Mejorar ▾, and the colour version's panel);
    «Ver» no longer has it (photo-view-edit-redesign.md 3)."""
    client.force_login(admin_user)
    url = reverse("photo_detail", args=[variant.photo_id])
    for query in ("?edit=1", "?v=color&edit=1"):
        content = client.get(url + query).content.decode()
        assert "data-eye-open" in content, query
        assert content.count('id="eye-sheet"') == 1, query
    content = client.get(url + "?v=color").content.decode()
    assert "data-eye-open" not in content and 'id="eye-sheet"' not in content


def test_a_person_colour_can_be_set_by_hand(person, admin_user, client):
    client.force_login(admin_user)
    url = reverse("person_eye_color", args=[person.pk])
    client.post(url, {"action": "preset", "preset": "green"})
    assert PersonEyeColor.objects.get(person=person).label == eye_color.GREEN
    client.post(url, {"action": "disabled", "disabled": "1"})
    assert PersonEyeColor.objects.get(person=person).disabled
    client.post(url, {"action": "disabled"})
    assert not PersonEyeColor.objects.get(person=person).disabled


def test_collaborators_get_403_and_anonymous_users_the_login(variant, alice, client):
    face = Face.objects.get(photo=variant.photo)
    job = EyeFixJob.objects.create(variant=variant)
    batch = EyeFixBatch.objects.create()
    urls = [
        ("get", reverse("eye_tool", args=[variant.photo_id])),
        ("post", reverse("eye_tool_preview", args=[variant.pk])),
        ("post", reverse("eye_tool_remove", args=[variant.pk])),
        ("get", reverse("eye_crop", args=[variant.pk, face.pk, "before"])),
        ("get", reverse("eye_raw_image", args=[variant.pk, "1600"])),
        ("get", reverse("eye_tool_status", args=[job.pk])),
        ("post", reverse("eye_tool_apply", args=[job.pk])),
        ("post", reverse("eye_tool_discard", args=[job.pk])),
        ("get", reverse("eye_job_crop", args=[job.pk, face.pk, "before"])),
        ("post", reverse("person_eye_color", args=[face.person_id])),
        ("get", reverse("admin_eye_color")),
        ("post", reverse("admin_eye_plan")),
        ("post", reverse("admin_eye_launch")),
        ("get", reverse("admin_eye_progress")),
        ("post", reverse("admin_eye_measure")),
        ("get", reverse("admin_eye_batch", args=[batch.pk])),
        ("post", reverse("admin_eye_batch_action", args=[batch.pk, "pause"])),
        ("post", reverse("admin_eye_undo", args=[job.pk])),
    ]
    for method, url in urls:
        response = getattr(client, method)(url)
        assert response.status_code == 302 and "/login" in response["Location"], url
    client.force_login(alice)
    for method, url in urls:
        assert getattr(client, method)(url).status_code == 403, url
    page = client.get(reverse("photo_detail", args=[variant.photo_id]) + "?v=color")
    assert b"data-eye-open" not in page.content


def test_the_debug_sheet_shows_each_eye_before_and_after(variant, person, tmp_path):
    from io import StringIO

    from django.core.management import call_command

    blue_reference(person)
    out, path = StringIO(), tmp_path / "debug.png"
    call_command("eye_colors", "--debug", str(variant.pk), str(path), stdout=out)
    text = out.getvalue()
    assert "applied True" in text and "changed" in text and "Lab before" in text
    sheet = cv2.imread(str(path))
    assert sheet is not None and sheet.shape[0] >= 200


# --- Undoing every correction (eye_colors --undo-all) -------------------------------------


def test_undo_all_puts_every_version_back_as_its_engine_made_it(mono, person, admin_user):
    blue_reference(person)
    variant = save_colorized(mono, admin_user)
    engine_key = variant.raw_key
    untouched = save_colorized(mono, admin_user, engine="other", fix=False)
    open_job = EyeFixJob.objects.create(variant=untouched)
    out = io.StringIO()
    call_command("eye_colors", "--undo-all", "--dry-run", stdout=out)
    assert "1 versions with corrected eyes" in out.getvalue()
    assert PhotoVariant.objects.get(pk=variant.pk).raw_key == engine_key  # nothing changed

    call_command("eye_colors", "--undo-all", stdout=io.StringIO())
    variant.refresh_from_db()
    assert variant.image_key == engine_key and variant.raw_key == ""
    assert iris_label(variant) in (eye_color.BROWN, eye_color.DARK_BROWN)
    assert variant.options["eye_fix_removed"]
    open_job.refresh_from_db()
    assert open_job.status == EyeFixJob.Status.DISCARDED
    assert list(eye_fix_jobs.corrected_versions()) == []
