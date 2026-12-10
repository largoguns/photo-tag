"""Colorize jobs: queue rules, worker run, cancellation, time limit and variants."""

import cv2
import numpy as np
import pytest
from django.core.exceptions import PermissionDenied

from accounts.models import AuditLog
from catalog.models import ColorizeJob, FileCleanup, Photo, PhotoVariant
from catalog.services import colorize_jobs, eye_colors, variant_storage
from scanner.services import colorize, deletion, images, recrop, rotation
from tests.scanner.test_colorize import ConstantEngine
from tests.scanner.test_recrop import scanned  # noqa: F401

pytestmark = pytest.mark.django_db

Status = ColorizeJob.Status
Mode = Photo.ColorMode


class FakeEngine(ConstantEngine):
    name = "fake"

    def __init__(self):
        super().__init__(a=25.0, b=15.0)


@pytest.fixture(autouse=True)
def fake_engine(settings, monkeypatch):
    monkeypatch.setattr(colorize, "ENGINES", {"fake": FakeEngine})
    settings.COLORIZE_ENGINE = "fake"


@pytest.fixture
def mono(photo):
    Photo.objects.filter(pk=photo.pk).update(color_mode=Mode.GRAYSCALE)
    photo.refresh_from_db()
    return photo


def another_photo(source, index):
    copy = Photo.objects.create(
        scan=source.scan,
        file_name=source.file_name,
        index=index,
        width=source.width,
        height=source.height,
        color_mode=Mode.SEPIA,
    )
    return copy


def run(user, photo, **options):
    job = colorize_jobs.enqueue(user, photo, **options)
    assert colorize_jobs.run_next() == job
    job.refresh_from_db()
    return job


# --- Queue ------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", [Mode.COLOR, Mode.UNKNOWN])
def test_only_monochrome_photos_can_be_colorized(photo, alice, mode):
    Photo.objects.filter(pk=photo.pk).update(color_mode=mode)
    photo.refresh_from_db()

    with pytest.raises(colorize_jobs.ColorizeError):
        colorize_jobs.enqueue(alice, photo)
    assert not ColorizeJob.objects.exists()


@pytest.mark.parametrize("saturation", [0.4, 1.6, "mucho", None])
def test_saturation_must_be_within_range(mono, alice, saturation):
    with pytest.raises(colorize_jobs.ColorizeError):
        colorize_jobs.enqueue(alice, mono, saturation=saturation)


def test_unavailable_engines_are_refused(mono, alice):
    with pytest.raises(colorize_jobs.ColorizeError):
        colorize_jobs.enqueue(alice, mono, engine="zhang2016")  # not in the fake registry


def test_a_job_keeps_its_engine_options_and_requester(mono, alice):
    job = colorize_jobs.enqueue(alice, mono, saturation="1.25")

    assert job.status == Status.QUEUED and job.engine == "fake"
    assert (
        job.options == {"saturation": 1.25, "clean": True, "skin": True}
        and job.requested_by == alice
    )
    entry = AuditLog.objects.get(action="colorize.request")
    assert entry.user == alice and entry.details == {"engine": "fake", "saturation": 1.25}


def test_the_same_photo_and_engine_is_not_queued_twice(mono, alice, bob):
    first = colorize_jobs.enqueue(alice, mono)

    assert colorize_jobs.enqueue(bob, mono) == first
    assert ColorizeJob.objects.count() == 1


def test_each_user_may_have_five_active_jobs(mono, alice, bob):
    photos = [another_photo(mono, index) for index in range(1, 7)]
    for photo in photos[:5]:
        colorize_jobs.enqueue(alice, photo)
    ColorizeJob.objects.filter(photo=photos[0]).update(status=Status.RUNNING)

    with pytest.raises(colorize_jobs.ColorizeError):
        colorize_jobs.enqueue(alice, photos[5])
    assert colorize_jobs.enqueue(bob, photos[5]).requested_by == bob

    ColorizeJob.objects.filter(photo=photos[1]).update(status=Status.DONE)
    assert colorize_jobs.enqueue(alice, mono).requested_by == alice


def test_one_job_at_a_time_oldest_first(mono, alice, bob):
    first = colorize_jobs.enqueue(alice, mono)
    second = colorize_jobs.enqueue(bob, another_photo(mono, 1))

    claimed = colorize_jobs.claim_next()

    assert claimed == first and claimed.status == Status.RUNNING and claimed.started_at
    assert colorize_jobs.claim_next() is None  # one is running
    ColorizeJob.objects.filter(pk=first.pk).update(status=Status.DONE)
    assert colorize_jobs.claim_next() == second


def test_run_next_with_nothing_queued():
    assert colorize_jobs.run_next() is None


# --- Worker -----------------------------------------------------------------------------


def test_a_job_stores_the_colorized_variant(mono, alice):
    job = run(alice, mono, saturation=1.2)

    assert job.status == Status.DONE and job.finished_at and job.error == ""
    variant = job.variant
    assert variant.photo == mono and variant.kind == PhotoVariant.Kind.COLORIZED
    assert (
        variant.engine == "fake"
        and variant.options.items()
        >= {
            "saturation": 1.2,
            "clean": True,
            "skin": True,
        }.items()
    )
    # The eyes were looked at (docs/spec/eye-color.md): faces without a person, untouched.
    assert variant.options["eye_fix_version"] == eye_colors.VERSION and variant.raw_key == ""
    assert variant.created_by == alice
    assert variant.image_key.startswith("colorized/") and variant.image_key.endswith(".jpg")
    path = variant_storage.path(variant.image_key)
    image = cv2.imread(str(path))
    assert image.shape == (mono.height, mono.width, 3)
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(int)
    assert abs(lab[..., 1].mean() - 128 - 30) < 3  # a = 25 × 1.2
    thumbs = [variant_storage.thumb_path(variant.image_key, s) for s in (400, 1600)]
    assert all(thumb.is_file() for thumb in thumbs)
    assert variant.size == path.stat().st_size + sum(t.stat().st_size for t in thumbs)
    assert variant_storage.used_bytes() == variant.size
    # The original is never touched.
    assert cv2.imread(str(images.photo_path(mono.file_name))).std() < 1


def test_regenerating_with_the_same_engine_replaces_the_variant(mono, alice, bob):
    first = run(alice, mono, saturation=0.5).variant
    second = run(bob, mono, saturation=1.5).variant

    assert PhotoVariant.objects.count() == 1 and second.pk == first.pk
    assert (
        second.created_by == bob
        and second.options.items()
        >= {
            "saturation": 1.5,
            "clean": True,
            "skin": True,
        }.items()
    )
    assert second.image_key != first.image_key
    assert FileCleanup.objects.filter(kind=FileCleanup.Kind.PHOTO, name=first.image_key).exists()


def test_an_unreadable_photo_fails_the_job(mono, alice):
    images.photo_path(mono.file_name).unlink()

    job = run(alice, mono)

    assert job.status == Status.FAILED and job.error and job.variant is None
    assert not PhotoVariant.objects.exists()


def test_a_job_that_takes_too_long_stores_nothing(mono, alice, settings):
    settings.COLORIZE_JOB_TIMEOUT_SECONDS = 0

    job = run(alice, mono)

    assert job.status == Status.FAILED and "demasiado" in job.error
    assert not PhotoVariant.objects.exists()


def test_cancelling_a_queued_job(mono, alice):
    job = colorize_jobs.enqueue(alice, mono)

    colorize_jobs.cancel(job, alice)

    assert job.status == Status.CANCELLED and job.finished_at
    assert colorize_jobs.run_next() is None
    assert AuditLog.objects.filter(action="colorize.cancel", user=alice).exists()


def test_cancelling_a_running_job_drops_its_result(mono, alice, admin_user, monkeypatch):
    job = colorize_jobs.enqueue(alice, mono)

    def cancel_meanwhile(self, lightness):
        colorize_jobs.cancel(ColorizeJob.objects.get(pk=job.pk), admin_user)
        return ConstantEngine.predict_ab(self, lightness)

    monkeypatch.setattr(FakeEngine, "predict_ab", cancel_meanwhile)
    colorize_jobs.run_next()

    job.refresh_from_db()
    assert job.status == Status.CANCELLED and job.variant is None
    assert not PhotoVariant.objects.exists()


def test_only_the_requester_or_an_administrator_cancels(mono, alice, bob):
    job = colorize_jobs.enqueue(alice, mono)

    with pytest.raises(PermissionDenied):
        colorize_jobs.cancel(job, bob)
    job.refresh_from_db()
    assert job.status == Status.QUEUED


def test_jobs_interrupted_by_a_restart_fail(mono, alice):
    job = colorize_jobs.enqueue(alice, mono)
    colorize_jobs.claim_next()

    assert colorize_jobs.recover_interrupted() == 1

    job.refresh_from_db()
    assert job.status == Status.FAILED and job.error


# --- Variants -----------------------------------------------------------------------------


def test_deleting_a_variant_is_for_its_creator_or_an_administrator(mono, alice, bob, admin_user):
    variant = run(alice, mono).variant

    with pytest.raises(PermissionDenied):
        colorize_jobs.delete_variant(variant, bob)
    assert colorize_jobs.can_delete_variant(alice, variant)
    assert colorize_jobs.can_delete_variant(admin_user, variant)

    colorize_jobs.delete_variant(variant, alice)

    assert not PhotoVariant.objects.exists()
    assert AuditLog.objects.filter(action="variant.delete", user=alice).exists()


def test_the_worker_removes_the_files_of_a_deleted_variant(mono, alice):
    variant = run(alice, mono).variant
    files = [variant_storage.path(variant.image_key)] + [
        variant_storage.thumb_path(variant.image_key, s) for s in (400, 1600)
    ]
    job = ColorizeJob.objects.get()

    colorize_jobs.delete_variant(variant, alice)
    deletion.run_cleanups()

    assert not any(path.exists() for path in files)
    job.refresh_from_db()
    assert job.variant is None  # the job history stays


def test_deleting_the_photo_removes_its_variants(mono, alice):
    variant = run(alice, mono).variant

    mono.delete()

    assert FileCleanup.objects.filter(kind=FileCleanup.Kind.PHOTO, name=variant.image_key)


def test_a_file_shared_by_two_variants_stays_while_one_uses_it(mono, alice):
    variant = run(alice, mono).variant
    twin = PhotoVariant.objects.create(
        photo=another_photo(mono, 1), engine="fake", image_key=variant.image_key
    )

    variant.delete()
    assert not FileCleanup.objects.exists()
    twin.delete()
    assert FileCleanup.objects.filter(name=variant.image_key).count() == 1


def test_turning_the_photo_discards_its_variants(mono, alice):
    run(alice, mono)

    rotation.request_rotation(alice, mono)
    rotation.apply_pending_rotations()

    assert not PhotoVariant.objects.exists()


def test_cropping_the_photo_discards_its_variants(scanned, admin_user):  # noqa: F811
    Photo.objects.filter(pk=scanned.pk).update(color_mode=Mode.SEPIA)
    scanned.refresh_from_db()
    run(admin_user, scanned)

    recrop.request_crop(admin_user, scanned, (10, 10, scanned.width - 10, scanned.height - 10), 0.0)
    assert recrop.apply_pending_crops() == 1

    assert not PhotoVariant.objects.exists()


def test_reprocessing_the_scan_discards_its_variants(scanned, admin_user):  # noqa: F811
    from scanner.services import pipeline

    Photo.objects.filter(pk=scanned.pk).update(color_mode=Mode.SEPIA)
    scanned.refresh_from_db()
    run(admin_user, scanned)

    pipeline.reprocess(scanned.scan)

    assert not PhotoVariant.objects.exists()


# --- The real model ------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.skipif(not colorize.Zhang2016.available(), reason="model file missing")
@pytest.mark.image
def test_zhang2016_job_colorizes_a_grey_photo(mono, alice, settings, monkeypatch):
    monkeypatch.setattr(colorize, "ENGINES", {"zhang2016": colorize.Zhang2016})
    settings.COLORIZE_ENGINE = "zhang2016"
    rng = np.random.default_rng(0)
    scene = cv2.resize(rng.integers(0, 255, (6, 8), dtype=np.uint8), (800, 600))
    images.save_photo(cv2.cvtColor(scene, cv2.COLOR_GRAY2BGR), mono.file_name)

    job = run(alice, mono)

    assert job.status == Status.DONE
    image = cv2.imread(str(variant_storage.path(job.variant.image_key)))
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(float) - 128
    assert np.hypot(lab[..., 1], lab[..., 2]).mean() > 3
