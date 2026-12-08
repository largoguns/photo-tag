"""Fitting an image edited outside onto the original (docs/spec/external-versions.md,
«Procesado»): synthetic edits of a test photo."""

from io import BytesIO

import cv2
import numpy as np
import pytest
from PIL import Image

from scanner.services import external_fit
from tests.scanner.test_restore import textured


def photo(seed=3, size=(600, 800)):
    image = textured(size, seed=seed)
    rng = np.random.default_rng(seed)
    for _ in range(60):
        centre = (int(rng.integers(0, size[1])), int(rng.integers(0, size[0])))
        colour = [int(v) for v in rng.integers(0, 255, 3)]
        cv2.circle(image, centre, int(rng.integers(5, 25)), colour, -1)
    return image


def close(a, b, margin=30, tolerance=3):
    inner = (slice(margin, -margin), slice(margin, -margin))
    return float(np.abs(a[inner].astype(int) - b[inner]).mean()) < tolerance


def test_another_resolution_is_stretched_to_the_exact_size():
    original = photo()
    result = external_fit.fit(original, cv2.resize(original, (1200, 900)))
    assert result.fit == "stretch" and result.image.shape == original.shape
    assert result.correlation > 0.95 and close(result.image, original)


def test_borders_added_up_to_another_ratio():
    original = photo()
    padded = cv2.copyMakeBorder(
        original, 0, 0, 100, 100, cv2.BORDER_CONSTANT, value=(250, 250, 250)
    )
    result = external_fit.fit(original, cv2.resize(padded, (1000, 600)))
    assert result.fit == "borders" and close(result.image, original)


def test_cropped_by_five_percent_at_the_sides():
    original = photo()
    cropped = cv2.resize(original[:, 40:760], (1080, 900))
    result = external_fit.fit(original, cropped)
    assert result.fit == "cropped"
    assert result.mask[:, :30].mean() < 0.5  # the cropped edges are not reached…
    final = external_fit.over(original, result)
    assert final.shape == original.shape and close(
        final, original, margin=10
    )  # …the original fills them


def test_moved_and_slightly_turned_is_corrected():
    original = photo()
    height, width = original.shape[:2]
    matrix = cv2.getRotationMatrix2D((width / 2, height / 2), 3, 1.0)
    matrix[:, 2] += (12, -8)
    moved = cv2.warpAffine(original, matrix, (width, height), borderMode=cv2.BORDER_REFLECT)
    result = external_fit.fit(original, moved)
    assert result.correlation > 0.95 and close(result.image, original, margin=40)


def test_another_photo_fits_with_doubts():
    result = external_fit.fit(photo(), photo(seed=9))
    assert result.correlation < 0.6


def jpeg_with_exif(image):
    buffer = BytesIO()
    exif = Image.Exif()
    exif[0x0112] = 6  # turned 90°
    exif[0x010F] = "Camara"
    Image.fromarray(image[..., ::-1]).save(buffer, "JPEG", exif=exif.tobytes())
    return buffer.getvalue()


def test_reading_applies_the_orientation_and_drops_the_metadata():
    image = photo(size=(300, 400))
    read = external_fit.read(jpeg_with_exif(image), 40_000_000)
    assert read.shape[:2] == (400, 300)  # turned by its EXIF


def test_what_is_not_an_image_or_too_big_is_refused():
    with pytest.raises(external_fit.NotAnImage):
        external_fit.read(b"not an image at all", 40_000_000)
    buffer = BytesIO()
    Image.new("RGB", (10, 10)).save(buffer, "GIF")
    with pytest.raises(external_fit.NotAnImage):
        external_fit.read(buffer.getvalue(), 40_000_000)
    with pytest.raises(external_fit.TooManyPixels):
        external_fit.read(jpeg_with_exif(photo(size=(300, 400))), 1000)


def test_colour_is_told_apart_from_grey_and_sepia():
    grey = cv2.cvtColor(cv2.cvtColor(photo(), cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
    sepia = grey.copy()
    sepia[..., 0] = (sepia[..., 0] * 0.7).astype(np.uint8)
    assert not external_fit.has_colour(grey)
    assert not external_fit.has_colour(sepia)
    assert external_fit.has_colour(photo())
