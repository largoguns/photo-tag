"""Colour mode of each photo: classification, scanner integration and classify_color."""

import csv
import os
import time

import cv2
import numpy as np
import pytest
from django.core.management import call_command

from catalog.models import Photo, Scan
from scanner.services import color, images, pipeline, recrop
from tests.conftest import FOUR_PHOTOS, synthetic_scan
from tests.scanner.test_recrop import ONE_PHOTO

Mode = Photo.ColorMode


def picture(seed=0, size=(300, 400)):
    """A smooth random colour 'scene' (blurred blobs of varied hues)."""
    rng = np.random.default_rng(seed)
    small = rng.integers(0, 255, (6, 8, 3), dtype=np.uint8)
    return cv2.resize(small, (size[1], size[0]), interpolation=cv2.INTER_CUBIC)


def gray(image):
    return cv2.cvtColor(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)


def tint(image, a, b):
    """Same lightness, a single colour cast (a, b in Lab units)."""
    lab = cv2.cvtColor(gray(image), cv2.COLOR_BGR2LAB)
    lab[..., 1], lab[..., 2] = 128 + a, 128 + b
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


def desaturate(image, factor):
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)
    lab[..., 1:] = 128 + (lab[..., 1:] - 128) * factor
    return cv2.cvtColor(np.clip(lab, 0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR)


# --- Classification ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("make", "expected"),
    [
        (lambda: gray(picture()), Mode.GRAYSCALE),
        (lambda: tint(picture(), 8, 20), Mode.SEPIA),
        (lambda: tint(picture(), -5, -18), Mode.TINTED),
        (lambda: picture(), Mode.COLOR),
        (lambda: desaturate(picture(), 0.15), Mode.COLOR),
    ],
    ids=["grayscale", "sepia", "blue", "colour", "faded colour"],
)
def test_synthetic_images_are_classified(make, expected):
    result = color.classify(make())

    assert result.mode == expected
    # And the restoring metrics (docs/spec/restore.md).
    assert set(result.metrics) == {"chroma_p90", "hue_spread", "hue_mean", "valid_ratio", "restore"}
    assert set(result.metrics["restore"]) == {"cast", "chroma", "dust_per_mp"}


def test_sepia_hue_and_spread_are_measured():
    metrics = color.classify(tint(picture(), 8, 20)).metrics

    assert 60 < metrics["hue_mean"] < 75  # atan2(20, 8) ≈ 68°
    assert metrics["hue_spread"] < 5
    assert metrics["chroma_p90"] == pytest.approx(21.5, abs=1.5)


def test_large_photos_are_measured_on_a_small_copy():
    small = tint(picture(), 8, 20)
    large = cv2.resize(small, (2000, 1500), interpolation=cv2.INTER_CUBIC)

    assert color.classify(large).mode == Mode.SEPIA


def test_the_border_does_not_count():
    image = gray(picture(size=(400, 400)))
    image[:10], image[-10:], image[:, :10], image[:, -10:] = (0, 0, 255), (255, 0, 0), 0, 0

    assert color.classify(image).mode == Mode.GRAYSCALE


def test_near_white_and_near_black_pixels_do_not_count():
    # A sepia print half covered by a strongly coloured but near-white and near-black area.
    image = tint(picture(), 8, 20)
    image[:, :200] = (240, 252, 255)  # very pale yellow: L > 95
    image[:100, 200:] = (12, 0, 0)  # very dark blue: L < 10

    assert color.classify(image).mode == Mode.SEPIA


def test_a_blank_photo_is_unknown():
    result = color.classify(np.full((300, 400, 3), 250, np.uint8))

    assert result.mode == Mode.UNKNOWN
    assert result.metrics["valid_ratio"] == 0
    assert result.metrics["chroma_p90"] is None


def test_single_channel_images_are_accepted():
    assert color.classify(cv2.cvtColor(picture(), cv2.COLOR_BGR2GRAY)).mode == Mode.GRAYSCALE


def test_thresholds_come_from_the_settings(settings):
    sepia = tint(picture(), 8, 20)

    settings.COLOR_SEPIA_HUE_MIN, settings.COLOR_SEPIA_HUE_MAX = 80, 120
    assert color.classify(sepia).mode == Mode.TINTED
    settings.COLOR_GRAYSCALE_MAX_CHROMA = 40
    assert color.classify(sepia).mode == Mode.GRAYSCALE
    settings.COLOR_GRAYSCALE_MAX_CHROMA, settings.COLOR_MONO_MAX_HUE_SPREAD = 6, 0.1
    assert color.classify(sepia).mode == Mode.COLOR


# --- Scanner -------------------------------------------------------------------------


def put_gray_scan(directory, specs, name="gray.png"):
    path = directory / name
    cv2.imwrite(str(path), cv2.cvtColor(synthetic_scan(specs), cv2.COLOR_BGR2GRAY))
    old = time.time() - 60
    os.utime(path, (old, old))
    return path


@pytest.mark.django_db
@pytest.mark.image
def test_processing_a_scan_classifies_every_photo(data_dirs, settings):
    put_gray_scan(settings.SCANS_INBOX_DIR, FOUR_PHOTOS)

    (scan,) = pipeline.process_inbox()

    photos = list(scan.photos.all())
    assert len(photos) == 4
    assert all(p.color_mode == Mode.GRAYSCALE and p.color_metrics for p in photos)


@pytest.fixture
def scanned(db, data_dirs, settings):
    put_gray_scan(settings.SCANS_INBOX_DIR, ONE_PHOTO)
    (scan,) = pipeline.process_inbox()
    return scan.photos.get()


def _colour_the_scan(scan, settings):
    """Swap the scan's original for a colour one (same geometry)."""
    cv2.imwrite(str(settings.SCANS_PROCESSED_DIR / scan.file_name), synthetic_scan(ONE_PHOTO))


@pytest.mark.image
def test_applying_a_new_crop_reclassifies(scanned, admin_user, settings):
    _colour_the_scan(scanned.scan, settings)
    recrop.request_crop(
        admin_user, scanned, (0, 0, scanned.width, scanned.height), scanned.crop_rect["angle"]
    )

    assert recrop.apply_pending_crops() == 1

    scanned.refresh_from_db()
    assert scanned.color_mode != Mode.GRAYSCALE
    assert scanned.color_metrics["chroma_p90"] > 6


@pytest.mark.image
def test_a_new_crop_keeps_a_manual_correction(scanned, admin_user, settings):
    Photo.objects.filter(pk=scanned.pk).update(color_mode=Mode.SEPIA, color_mode_manual=True)
    scanned.refresh_from_db()
    _colour_the_scan(scanned.scan, settings)
    recrop.request_crop(
        admin_user, scanned, (0, 0, scanned.width, scanned.height), scanned.crop_rect["angle"]
    )
    recrop.apply_pending_crops()

    scanned.refresh_from_db()
    assert scanned.color_mode == Mode.SEPIA and scanned.color_mode_manual
    assert scanned.color_metrics["chroma_p90"] > 6  # metrics still refreshed


@pytest.mark.image
def test_reprocessing_reclassifies_but_keeps_manual_corrections(scanned, settings):
    _colour_the_scan(scanned.scan, settings)
    pipeline.reprocess(scanned.scan)
    scanned.refresh_from_db()
    assert scanned.color_mode != Mode.GRAYSCALE

    Photo.objects.filter(pk=scanned.pk).update(color_mode=Mode.TINTED, color_mode_manual=True)
    pipeline.reprocess(scanned.scan)
    scanned.refresh_from_db()
    assert scanned.color_mode == Mode.TINTED


# --- classify_color -------------------------------------------------------------------


def make_photo(image, mode=Mode.UNKNOWN, metrics=None, manual=False):
    index = Photo.objects.count()
    scan = Scan.objects.create(reviewed=True, sha256=f"{index:064d}", file_name=f"scan{index}.png")
    name = f"photo{index}.jpg"
    images.save_photo(image, name)
    return Photo.objects.create(
        scan=scan,
        file_name=name,
        index=0,
        width=image.shape[1],
        height=image.shape[0],
        color_mode=mode,
        color_metrics=metrics,
        color_mode_manual=manual,
    )


@pytest.fixture
def library(db, data_dirs):
    return {
        "new": make_photo(gray(picture(1))),
        "classified": make_photo(tint(picture(2), 8, 20), Mode.COLOR, {"chroma_p90": 1}),
        "unknown": make_photo(tint(picture(3), -5, -18), Mode.UNKNOWN, {"chroma_p90": None}),
        "manual": make_photo(picture(4), Mode.SEPIA, {"chroma_p90": 1}, manual=True),
    }


def _modes(library):
    return {key: Photo.objects.get(pk=p.pk).color_mode for key, p in library.items()}


def test_command_classifies_only_photos_never_classified(library, capsys):
    call_command("classify_color")

    assert _modes(library) == {
        "new": Mode.GRAYSCALE,
        "classified": Mode.COLOR,
        "unknown": Mode.UNKNOWN,
        "manual": Mode.SEPIA,
    }
    assert "classified=1 skipped=0 grayscale=1" in capsys.readouterr().out


def test_command_only_unknown(library):
    call_command("classify_color", "--only-unknown")

    modes = _modes(library)
    # Photos never classified are unknown too.
    assert (modes["unknown"], modes["new"]) == (Mode.TINTED, Mode.GRAYSCALE)
    assert (modes["classified"], modes["manual"]) == (Mode.COLOR, Mode.SEPIA)


def test_command_all_reclassifies_but_keeps_manual_corrections(library):
    call_command("classify_color", "--all")

    assert _modes(library) == {
        "new": Mode.GRAYSCALE,
        "classified": Mode.SEPIA,
        "unknown": Mode.TINTED,
        "manual": Mode.SEPIA,
    }
    manual = Photo.objects.get(pk=library["manual"].pk)
    assert manual.color_mode_manual and manual.color_metrics["chroma_p90"] > 6


def test_command_skips_missing_files_and_discarded_photos(library, capsys):
    images.photo_path(library["new"].file_name).unlink()
    Photo.objects.filter(pk=library["unknown"].pk).update(discarded=True)

    call_command("classify_color", "--all")

    assert "classified=2 skipped=1" in capsys.readouterr().out
    assert _modes(library)["unknown"] == Mode.UNKNOWN


def test_report_writes_a_csv_and_saves_nothing(library, tmp_path):
    before = list(Photo.objects.order_by("pk").values_list("color_mode", "color_metrics"))
    report = tmp_path / "report.csv"

    call_command("classify_color", "--report", str(report))

    assert list(Photo.objects.order_by("pk").values_list("color_mode", "color_metrics")) == before
    with report.open(encoding="utf-8") as handle:
        rows = {int(row["photo_id"]): row for row in csv.DictReader(handle)}
    assert len(rows) == 4
    manual = rows[library["manual"].pk]
    assert manual["color_mode"] == Mode.COLOR and manual["stored_mode"] == Mode.SEPIA
    assert manual["manual"] == "1"
    sepia = rows[library["classified"].pk]
    assert sepia["color_mode"] == Mode.SEPIA and float(sepia["hue_mean"]) > 30
    assert float(rows[library["new"].pk]["chroma_p90"]) < 6
    assert rows[library["new"].pk]["hue_mean"] == ""


def test_report_can_be_limited_to_unknown_photos(library, tmp_path):
    report = tmp_path / "report.csv"

    call_command("classify_color", "--report", str(report), "--only-unknown")

    with report.open(encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert [int(r["photo_id"]) for r in rows] == [library["new"].pk, library["unknown"].pk]
