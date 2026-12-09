"""Fusing the phone shots of a print (docs/spec/mobile-scan.md, «Procesado»), on synthetic
shots: a test photo on a dark table, a different perspective and a glare spot in each."""

import tracemalloc

import cv2
import numpy as np
import pytest

from scanner.services import cropping, mobile_scan
from tests.scanner import mobile_synthetic as ms

pytestmark = pytest.mark.image


def _fit(result, print_img):
    """The fused image, the size of the test photo, without the thin edge the quadrilateral
    may take from the table."""
    height, width = print_img.shape[:2]
    image = cv2.resize(result.image, (width, height), interpolation=cv2.INTER_AREA)
    edge = 12
    return image[edge:-edge, edge:-edge].astype(int), print_img[edge:-edge, edge:-edge].astype(int)


def _glare_left(image, print_img, glare):
    x, y, _radius = glare
    zone = (slice(y - 30, y + 30), slice(x - 30, x + 30))
    return np.abs(image[zone].astype(int) - print_img[zone].astype(int)).mean()


@pytest.fixture(scope="module")
def fused():
    print_img, shots = ms.batch()
    return print_img, shots, mobile_scan.fuse(shots)


def test_the_glare_is_taken_out(fused):
    print_img, shots, result = fused
    image, expected = _fit(result, print_img)
    assert result.shots_used == 5
    assert result.warnings == []
    assert np.abs(image - expected).mean() < 10
    resized = cv2.resize(result.image, print_img.shape[1::-1], interpolation=cv2.INTER_AREA)
    for glare in ms.GLARES:
        # In its shot, the spot is white (≈ 100 away from the photo there).
        assert _glare_left(resized, print_img, glare) < 12


def test_the_print_comes_out_straight(fused):
    print_img, _shots, result = fused
    height, width = result.image.shape[:2]
    assert abs(width / height - print_img.shape[1] / print_img.shape[0]) < 0.04
    # Its corners match the photo's: the corner patches look alike.
    resized = cv2.resize(result.image, print_img.shape[1::-1], interpolation=cv2.INTER_AREA)
    for ys, xs in (
        (slice(20, 80), slice(20, 80)),
        (slice(20, 80), slice(-80, -20)),
        (slice(-80, -20), slice(-80, -20)),
        (slice(-80, -20), slice(20, 80)),
    ):
        assert np.abs(resized[ys, xs].astype(int) - print_img[ys, xs].astype(int)).mean() < 20


def test_the_fused_side_is_limited(settings):
    settings.MOBILE_SCAN_MAX_SIDE = 500
    _print_img, shots = ms.batch(glares=ms.GLARES[:3], corners=ms.CORNERS[:3])
    result = mobile_scan.fuse(shots)
    assert max(result.image.shape[:2]) == 500


def test_a_shaken_shot_is_left_out():
    print_img, shots = ms.batch()
    shots[2] = ms.shot(print_img, ms.CORNERS[2], ms.GLARES[2], blur=25)
    result = mobile_scan.fuse(shots)
    assert result.shots_used == 4
    assert mobile_scan.BLURRY not in result.warnings


def test_with_every_shot_but_one_shaken_the_best_is_used():
    print_img, shots = ms.batch()
    for index in range(1, 5):
        shots[index] = ms.shot(print_img, ms.CORNERS[index], ms.GLARES[index], blur=25)
    result = mobile_scan.fuse(shots)
    assert result.shots_used == 1
    assert mobile_scan.BLURRY in result.warnings


def test_a_shot_of_another_photo_is_left_out():
    print_img, shots = ms.batch()
    other = ms.print_image(seed=11)
    shots[3] = ms.shot(other, ms.CORNERS[3], ms.GLARES[3])
    result = mobile_scan.fuse(shots)
    assert result.shots_used == 4


def test_glare_in_the_same_place_is_reported():
    same = [(400, 300, 120)] * 5
    _print_img, shots = ms.batch(glares=same)
    result = mobile_scan.fuse(shots)
    assert result.glare_percent > mobile_scan.WARN_GLARE
    assert mobile_scan.GLARE_LEFT in result.warnings


def test_a_print_like_the_table_has_no_edges():
    flat = np.full((*ms.PRINT, 3), (30, 32, 35), np.uint8)  # the table's colour
    shots = [ms.shot(flat, corners, None, table_noise=False) for corners in ms.CORNERS[:3]]
    with pytest.raises(mobile_scan.MobileScanError) as error:
        mobile_scan.fuse(shots, mobile_scan.SINGLE)
    assert error.value.code == mobile_scan.NO_EDGES
    assert "superficie oscura" in mobile_scan.warning_text(error.value.code)


def test_a_page_without_edges_uses_the_whole_frame():
    flat = np.full((*ms.PRINT, 3), (30, 32, 35), np.uint8)
    shots = [ms.shot(flat, corners, None, table_noise=False) for corners in ms.CORNERS[:3]]
    result = mobile_scan.fuse(shots, mobile_scan.PAGE)
    assert result.image.shape[:2] == ms.FRAME


@pytest.mark.parametrize("background", ["black", "colour", "textured"])
@pytest.mark.parametrize("count", [2, 3, 4])
def test_album_pages_are_split(background, count):
    page, slots = ms.album_page(count, background)
    result = cropping.split_scan(page, 0.03, 4, background="estimate")
    assert len(result.crops) == count
    assert result.review_reasons == []
    for crop, (_top, _left, height, width) in zip(result.crops, slots, strict=True):
        found = sorted(crop.image.shape[:2])
        assert abs(found[0] - min(height, width)) < 15 and abs(found[1] - max(height, width)) < 15


@pytest.mark.parametrize("background", ["black", "colour", "textured"])
def test_an_empty_album_page_has_no_photos(background):
    page, _slots = ms.album_page(0, background)
    assert cropping.split_scan(page, 0.03, 4, background="estimate").crops == []


def test_a_photographed_album_page_is_split():
    page, _slots = ms.album_page(3, "black")
    frame = [[150, 60], [1850, 80], [1830, 1440], [170, 1420]]
    shots = [
        ms.shot(page, [[x + dx, y + dy] for x, y in frame], glare, background=(200, 200, 200))
        for (dx, dy), glare in zip(
            [(0, 0), (-12, 6), (10, -8), (6, 10), (-8, -6)],
            [(300, 300, 80), (700, 900, 80), (200, 1100, 80), (800, 300, 80), (500, 700, 80)],
            strict=True,
        )
    ]
    result = mobile_scan.fuse(shots, mobile_scan.PAGE)
    split = cropping.split_scan(result.image, 0.03, 4, background="estimate")
    assert len(split.crops) == 3


def test_memory_stays_under_the_limit(settings):
    """5 shots of 12 MP: what the fusion allocates beyond the shots stays under the limit."""
    settings.MOBILE_SCAN_MAX_MEMORY_MB = 1500
    big = (3000, 4000)
    print_img = ms.print_image()
    scale = big[1] / ms.FRAME[1]
    shots = []
    for corners, glare in zip(ms.CORNERS, ms.GLARES, strict=True):
        small = ms.shot(print_img, corners, glare, table_noise=False)
        shots.append(cv2.resize(small, (big[1], big[0]), interpolation=cv2.INTER_LINEAR))
    del small
    assert scale == 2
    tracemalloc.start()
    try:
        result = mobile_scan.fuse(shots)
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    shots_bytes = sum(shot.nbytes for shot in shots)
    assert result.shots_used == 5
    assert (peak + shots_bytes) / 1024 / 1024 < settings.MOBILE_SCAN_MAX_MEMORY_MB


def test_a_tight_memory_limit_makes_the_image_smaller(settings):
    _print_img, shots = ms.batch(glares=ms.GLARES[:3], corners=ms.CORNERS[:3])
    wide = mobile_scan.fuse(shots).image.shape
    settings.MOBILE_SCAN_MAX_MEMORY_MB = int(sum(s.nbytes for s in shots) / 1024 / 1024) + 4
    narrow = mobile_scan.fuse(shots).image.shape
    assert narrow[0] < wide[0] and narrow[1] < wide[1]


@pytest.mark.parametrize("surface", ["wood", "light", "dark"])
@pytest.mark.parametrize("corners", [ms.CORNERS[0], ms.BIG], ids=["normal", "big"])
def test_the_print_is_found_on_real_looking_tables(surface, corners):
    """Grain, light laminate or cloth with a window's light; the print small or filling
    the frame. The editor's detection alone misses or picks something else on wood."""
    image = ms.on_table(ms.print_image(), corners, ms.table(surface))
    quad = mobile_scan._quad(image, mobile_scan.SINGLE)
    assert np.abs(quad - np.float32(corners)).max() < 6


def test_a_bordered_print_is_found_on_wood():
    image = ms.on_table(ms.bordered_print(), ms.CORNERS[0], ms.table("wood"))
    quad = mobile_scan._quad(image, mobile_scan.SINGLE)
    assert np.abs(quad - np.float32(ms.CORNERS[0])).max() < 6


def test_a_bare_table_has_no_print():
    with pytest.raises(mobile_scan.MobileScanError):
        mobile_scan._quad(ms.table("wood"), mobile_scan.SINGLE)
