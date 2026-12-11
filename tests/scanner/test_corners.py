"""Rounded corners (docs/spec/rounded-corners.md): the scanner lid left inside a crop is
found (corners and edge strips touching the edges, the lid's colour), filled instead of
cropping inwards, or left out in «Recortar» mode; old photos cropped inwards can recover
their whole print."""

import math

import cv2
import numpy as np
import pytest

from scanner.services import corners, cropping
from scanner.services.faces import DetectedFace

LID = cropping.Lid(gray=246.0, saturation=3.0, lab=(96.55, 0.0, 0.0))
WALL = (241, 229, 241)  # bright and colourless enough, but ΔE 8.8 from the lid


def print_image(width, height, radius, seed=0, gray=False):
    """A print with rounded corners of `radius` on the lid: (image, its mask)."""
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:height, 0:width]
    image = np.stack(
        [xx * 200 / width + 30, yy * 150 / height + 50, np.full((height, width), 110.0)], -1
    )
    image = np.clip(image + rng.normal(0, 6, image.shape), 0, 255).astype(np.uint8)
    if gray:
        image = cv2.cvtColor(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
    mask = np.full((height, width), 255, np.uint8)
    if radius:
        for cx, cy in (
            (radius, radius),
            (width - radius - 1, radius),
            (width - radius - 1, height - radius - 1),
            (radius, height - radius - 1),
        ):
            circle = np.zeros_like(mask)
            cv2.circle(circle, (cx, cy), radius, 255, -1)
            x0 = 0 if cx == radius else cx
            y0 = 0 if cy == radius else cy
            square = np.zeros(mask.shape, bool)
            square[y0 : y0 + radius + 1, x0 : x0 + radius + 1] = True
            mask[square & (circle == 0)] = 0
    return image, mask


def on_lid(image, mask, lid_value=246):
    """The print over the lid's white (the crop as split_scan warps it)."""
    out = np.full(image.shape, lid_value, np.uint8)
    out[mask > 0] = image[mask > 0]
    return out


def scan_with(prints, size=(2400, 1800), angle=0.0):
    """A lid scan with prints [(image, mask, (x, y))]."""
    rng = np.random.default_rng(1)
    scan = np.full((size[1], size[0], 3), 246, np.uint8)
    scan = np.clip(scan + rng.normal(0, 1.5, scan.shape), 0, 255).astype(np.uint8)
    for image, mask, (x, y) in prints:
        height, width = mask.shape
        canvas = np.zeros_like(scan)
        where = np.zeros(scan.shape[:2], np.uint8)
        canvas[y : y + height, x : x + width] = image
        where[y : y + height, x : x + width] = mask
        if angle:
            matrix = cv2.getRotationMatrix2D((x + width / 2, y + height / 2), angle, 1)
            canvas = cv2.warpAffine(canvas, matrix, size)
            where = cv2.warpAffine(where, matrix, size, flags=cv2.INTER_NEAREST)
        scan[where > 0] = canvas[where > 0]
    return scan


def lid_left(image, lid=LID):
    """Pixels of the lid touching the edges of `image` (what find_gaps would fill)."""
    return corners.find_gaps(image, lid).mask > 0


# ---------------------------------------------------------------------------
# find_gaps
# ---------------------------------------------------------------------------


def test_four_rounded_corners_with_their_radius():
    image, mask = print_image(1000, 700, 45)
    gaps = corners.find_gaps(on_lid(image, mask), LID)
    assert gaps.rounded == 4
    assert gaps.radius == pytest.approx(45, rel=0.1)
    assert {r["kind"] for r in gaps.regions} == {corners.ROUNDED}
    assert {r["corner"] for r in gaps.regions} == {"tl", "tr", "br", "bl"}
    size = 2 * corners.DILATE + 1
    grown = cv2.dilate(gaps.mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size)))
    inner = (slice(4, -4), slice(4, -4))  # the inset trims the outer pixels anyway
    assert (grown[inner][mask[inner] == 0] > 0).all()  # what is filled covers the corners
    assert (gaps.mask[mask > 0] > 0).mean() < 0.001  # and hardly anything of the photo


def test_a_white_shirt_inside_the_photo_is_not_a_gap():
    image, mask = print_image(1000, 700, 45)
    image[250:450, 400:600] = 246  # the same white as the lid, but not touching the edge
    gaps = corners.find_gaps(on_lid(image, mask), LID)
    assert not gaps.mask[250:450, 400:600].any()
    assert gaps.rounded == 4


def test_a_white_wall_reaching_the_edge_with_another_colour_is_not_a_gap():
    image, mask = print_image(1000, 700, 0)
    image[:, 850:] = WALL
    assert not corners.find_gaps(on_lid(image, mask), LID).any()


def test_a_slightly_turned_photo_leaves_edge_strips():
    image, mask = print_image(1000, 700, 0)
    matrix = cv2.getRotationMatrix2D((500, 350), 1.0, 0.985)
    turned = cv2.warpAffine(image, matrix, (1000, 700), borderValue=(246, 246, 246))
    where = cv2.warpAffine(mask, matrix, (1000, 700), flags=cv2.INTER_NEAREST)
    gaps = corners.find_gaps(on_lid(turned, where), LID)
    assert gaps.any()
    assert corners.STRIP in {r["kind"] for r in gaps.regions}
    assert not gaps.large


def test_too_much_background_goes_to_review_and_is_not_filled():
    image, mask = print_image(1000, 700, 200)  # ≈ 5 % of the photo
    crop = on_lid(image, mask)
    gaps = corners.find_gaps(crop, LID)
    assert gaps.large
    treated = corners.treat(crop, 4, LID)
    assert treated.reasons == [{"code": "corners_large"}]
    assert treated.corners["large"] and not treated.corners["filled_with"]
    assert np.array_equal(treated.image, crop[4:-4, 4:-4])


# ---------------------------------------------------------------------------
# fill
# ---------------------------------------------------------------------------


def lid_in_corners(image, lid=LID, side=60):
    like = cropping.lid_like(image, lid)
    height, width = like.shape
    return sum(
        int(like[y0:y1, x0:x1].sum())
        for y0, y1, x0, x1 in (
            (0, side, 0, side),
            (0, side, width - side, width),
            (height - side, height, 0, side),
            (height - side, height, width - side, width),
        )
    )


def test_no_lid_is_left_in_the_corners_and_nothing_else_changes():
    image, mask = print_image(1000, 700, 45)
    crop = on_lid(image, mask)
    gaps = corners.find_gaps(crop, LID)
    filled, info = corners.fill(crop, gaps)
    assert lid_in_corners(filled) == 0
    size = 2 * corners.DILATE + 1
    grown = cv2.dilate(gaps.mask, np.ones((size + 4, size + 4), np.uint8))
    assert np.array_equal(filled[grown == 0], crop[grown == 0])


def test_without_lama_telea_is_used_and_noted():
    image, mask = print_image(800, 600, 40)
    treated = corners.treat(on_lid(image, mask), 4, LID)
    assert treated.corners["filled_with"] == "telea"
    assert treated.corners["rounded"] == 4 and treated.corners["version"] == corners.VERSION


def test_with_lama_its_inpaint_fills_the_four_corners_in_one_run():
    image, mask = print_image(800, 600, 40)
    runs = []

    def inpaint(crop, holes):
        runs.append(holes.shape)
        return np.full(crop.shape, 120, np.uint8)

    with corners.Filler(inpaint) as filler:
        treated = corners.treat(on_lid(image, mask), 4, LID, filler=filler)
    assert treated.corners["filled_with"] == "lama"
    assert runs == [(512, 512)]
    assert lid_in_corners(treated.image) == 0


def test_a_face_next_to_a_corner_sends_it_to_review():
    image, mask = print_image(800, 600, 40)

    def detect(_image):
        return [(8, 8, 120, 140)]

    treated = corners.treat(on_lid(image, mask), 4, LID, detect=detect)
    assert treated.reasons == [{"code": "corners_face"}]
    assert treated.corners["filled_with"]  # filled anyway
    far = corners.treat(on_lid(image, mask), 4, LID, detect=lambda _i: [(300, 200, 100, 100)])
    assert far.reasons == []


def test_a_black_and_white_photo_gets_no_colour():
    image, mask = print_image(800, 600, 40, gray=True)

    def colourful(crop, holes):
        return np.full(crop.shape, (40, 90, 220), np.uint8)  # LaMa inventing red

    with corners.Filler(colourful) as filler:
        treated = corners.treat(on_lid(image, mask), 4, LID, filler=filler)
    hsv = cv2.cvtColor(treated.image, cv2.COLOR_BGR2HSV)
    assert hsv[..., 1].max() <= 3


def test_crop_mode_shrinks_just_enough_and_centred():
    image, mask = print_image(1000, 700, 45)
    crop = on_lid(image, mask)
    treated = corners.treat(crop, 4, LID, mode=corners.CROP)
    expected = math.ceil(45 * (1 - 1 / math.sqrt(2)))
    assert treated.shrink == pytest.approx(expected - 4, abs=3)
    assert not lid_left(np.ascontiguousarray(treated.image)).any()
    height, width = treated.image.shape[:2]
    assert (1000 - 8 - width, 700 - 8 - height) == (2 * treated.shrink, 2 * treated.shrink)


def test_faces_are_boxes():
    assert corners.face_boxes([DetectedFace(1, 2, 3, 4, 0.9)]) == [(1, 2, 3, 4)]
