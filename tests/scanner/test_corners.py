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
    assert (gaps.mask[mask == 0] > 0).all()  # what is filled covers the corners
    band = corners.band_width(mask.shape)
    assert gaps.band == band
    # and of the photo, only the band inside each arc (the print's own edge)
    expected = 4 * math.pi / 4 * (45**2 - (45 - band) ** 2)
    assert (gaps.mask[mask > 0] > 0).sum() == pytest.approx(expected, rel=0.25)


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
    image, mask = print_image(1000, 700, 45)
    crop = on_lid(image, mask)
    crop[:, 880:] = 246  # a wide band of the lid along one side: the crop is likely wrong
    gaps = corners.find_gaps(crop, LID)
    assert gaps.rounded and gaps.large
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
    assert info["filled_with"] == corners.LAMA
    assert lid_in_corners(filled) == 0
    assert np.array_equal(filled[gaps.mask == 0], crop[gaps.mask == 0])


def edged(image, mask, width=6, colour=(30, 30, 30)):
    """The print with a dark edge of `width` px all around (its card showing)."""
    size = 2 * width + 1
    inner = cv2.erode(
        mask,
        cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size)),
        borderType=cv2.BORDER_CONSTANT,
        borderValue=0,
    )
    image = image.copy()
    edge = (mask > 0) & (inner == 0)
    image[edge] = colour
    return image, edge


def test_the_dark_edge_of_the_print_is_filled_too():
    image, mask = print_image(1000, 700, 45)
    image, edge = edged(image, mask)
    crop = on_lid(image, mask)
    gaps = corners.find_gaps(crop, LID)
    assert corners.EDGE in {r["kind"] for r in gaps.regions}
    assert gaps.rounded == 4 and not gaps.large
    assert (edge & (gaps.mask == 0)).mean() < 0.0005  # hardly a pixel of the edge left
    filled, _info = corners.fill(crop, gaps)
    assert np.array_equal(filled[gaps.mask == 0], crop[gaps.mask == 0])
    gray = cv2.cvtColor(filled, cv2.COLOR_BGR2GRAY)
    assert gray[:3, 100:900].mean() > 60  # no dark line along the top any more


def broken(image, mask, cut=90, shadow=14):
    """The bottom-right corner broken off along a diagonal, with the dark shadow of the
    lifted piece along the break: (image, mask, shadow mask)."""
    height, width = mask.shape
    mask = mask.copy()
    x1, y1 = width - 1, height - 1
    cv2.fillPoly(mask, [np.array([[x1, y1 - cut], [x1, y1], [x1 - cut, y1]])], 0)
    dark = np.zeros_like(mask)
    band = [[x1, y1 - cut - shadow], [x1, y1 - cut], [x1 - cut, y1], [x1 - cut - shadow, y1]]
    cv2.fillPoly(dark, [np.array(band)], 255)
    image = image.copy()
    image[dark > 0] = (25, 25, 25)
    return image, mask, dark > 0


def test_a_broken_corner_is_filled_with_its_shadow_and_does_not_skew_the_others():
    image, mask = print_image(1000, 700, 45)
    image, mask, shadow = broken(image, mask)
    crop = on_lid(image, mask)
    fits = corners.fit_corners(crop)
    assert "br" not in fits or abs(fits["br"][0] - 45) <= 45 * corners.COHERENCE
    assert all(abs(fits[c][0] - 45) <= 2 for c in ("tl", "tr", "bl"))
    gaps = corners.find_gaps(crop, LID)
    assert not (shadow & (gaps.mask == 0)).any()
    filled, _info = corners.fill(crop, gaps)
    assert not (cv2.cvtColor(filled, cv2.COLOR_BGR2GRAY)[shadow] < 40).any()
    assert np.array_equal(filled[gaps.mask == 0], crop[gaps.mask == 0])


def test_without_lama_the_corners_wait_unfilled(monkeypatch):
    monkeypatch.setattr(corners, "lama_available", lambda: False)
    image, mask = print_image(800, 600, 40)
    crop = on_lid(image, mask)
    treated = corners.treat(crop, 4, LID)
    assert treated.corners["filled_with"] == corners.PENDING
    assert treated.corners["pending"] is True
    assert treated.corners["rounded"] == 4 and treated.corners["version"] == corners.VERSION
    assert np.array_equal(treated.image, crop[4:-4, 4:-4])  # nothing painted meanwhile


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


def test_crop_mode_shrinks_just_enough_on_each_side():
    image, mask = print_image(1000, 700, 45)
    crop = on_lid(image, mask)
    treated = corners.treat(crop, 4, LID, mode=corners.CROP)
    band = corners.band_width(mask.shape)
    expected = math.ceil(45 - (45 - band) / math.sqrt(2))  # past the arc and its band
    assert treated.mode == corners.CROP
    assert set(treated.shrink) == set(corners.SIDES)
    for side in corners.SIDES:
        assert treated.shrink[side] == pytest.approx(expected - 4, abs=1), side
    assert not lid_left(np.ascontiguousarray(treated.image)).any()
    height, width = treated.image.shape[:2]
    shrink = treated.shrink
    assert 1000 - 8 - width == shrink["left"] + shrink["right"]
    assert 700 - 8 - height == shrink["top"] + shrink["bottom"]


def one_rounded_corner(width, height, radius, corner="tl"):
    """A print with only its `corner` rounded, on the lid."""
    image, mask = print_image(width, height, radius)
    full = np.full_like(mask, 255)
    half_w, half_h = width // 2, height // 2
    region = {
        "tl": (slice(0, half_h), slice(0, half_w)),
        "tr": (slice(0, half_h), slice(half_w, None)),
        "br": (slice(half_h, None), slice(half_w, None)),
        "bl": (slice(half_h, None), slice(0, half_w)),
    }[corner]
    full[region] = mask[region]
    return on_lid(image, full)


def test_crop_mode_with_one_rounded_corner_only_moves_its_two_sides():
    radius = 110
    crop = one_rounded_corner(1400, 1000, radius, "tl")
    treated = corners.treat(crop, 4, LID, mode=corners.CROP)
    assert treated.mode == corners.CROP
    assert treated.shrink["left"] <= 0.3 * radius and treated.shrink["top"] <= 0.3 * radius
    assert treated.shrink["left"] > 0 and treated.shrink["top"] > 0
    assert treated.shrink["right"] == 0 and treated.shrink["bottom"] == 0
    assert not lid_left(np.ascontiguousarray(treated.image)).any()


def test_crop_mode_with_corners_all_round_stays_under_the_formula():
    radius = 110
    image, mask = print_image(1400, 1000, radius)
    treated = corners.treat(on_lid(image, mask), 4, LID, mode=corners.CROP)
    assert treated.mode == corners.CROP
    assert all(0 < treated.shrink[side] <= 0.3 * radius for side in corners.SIDES)


def test_crop_mode_that_would_take_too_much_falls_back_to_keep(monkeypatch):
    # Within RADIUS_RANGE an arc alone stays under 4 %: lower the cap to reach it.
    monkeypatch.setattr(corners, "CROP_CAP", 0.02)
    image, mask = print_image(1000, 700, 80)  # ≈ 0.29·80 + band > 2 % of 700
    crop = on_lid(image, mask)
    treated = corners.treat(crop, 4, LID, mode=corners.CROP)
    assert treated.mode == corners.KEEP
    assert not treated.shrunk
    assert treated.corners["notice"] == corners.NOTICE_TOO_MUCH
    assert treated.corners["rounded"] == 4
    assert np.array_equal(treated.image, crop[4:-4, 4:-4])


def test_keep_mode_cuts_exactly_the_box():
    image, mask = print_image(1000, 700, 45)
    crop = on_lid(image, mask)
    treated = corners.treat(crop, 4, LID, mode=corners.KEEP)
    assert treated.mode == corners.KEEP and not treated.shrunk
    assert treated.corners["rounded"] == 4 and not treated.corners["filled_with"]
    assert "pending" not in treated.corners
    assert np.array_equal(treated.image, crop[4:-4, 4:-4])


@pytest.mark.parametrize("mode", [corners.FILL, corners.CROP, corners.KEEP])
def test_square_corners_get_no_treatment_in_any_mode(mode):
    image, mask = print_image(1000, 700, 0)
    crop = on_lid(image, mask)
    crop[:, :14] = 246  # the box takes in a strip of the scan bed, no rounded corner
    treated = corners.treat(crop, 4, LID, mode=mode)
    assert treated.corners == {"rounded": 0}
    assert not treated.shrunk and not treated.reasons
    assert np.array_equal(treated.image, crop[4:-4, 4:-4])


def test_a_strip_of_the_bed_is_told_apart():
    image, mask = print_image(1000, 700, 0)
    crop = on_lid(image, mask)
    crop[:, :14] = 246
    assert corners.bed_strip(corners.find_gaps(crop, LID))


# ---------------------------------------------------------------------------
# fit_corner
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("behind", [246, 128, 10], ids=["lid", "grey-shadow", "black"])
@pytest.mark.parametrize("radius", [20, 45, 80])
def test_the_arc_is_found_whatever_is_behind(behind, radius):
    image, mask = print_image(1000, 700, radius)
    crop = on_lid(image, mask, behind)
    for corner in corners.CORNER_NAMES:
        found = corners.fit_corner(crop, corner)
        assert found and abs(found[0] - radius) <= 2, (corner, found)


def test_the_arc_is_found_with_a_dark_edge_on_the_print():
    image, mask = print_image(1000, 700, 45)
    image, _edge = edged(image, mask)
    crop = on_lid(image, mask)
    for corner in corners.CORNER_NAMES:
        found = corners.fit_corner(crop, corner)
        assert found and abs(found[0] - 45) <= 2, (corner, found)


@pytest.mark.parametrize("behind", [246, 10])
def test_a_square_corner_has_no_radius(behind):
    image, mask = print_image(1000, 700, 0)
    crop = on_lid(image, mask, behind)
    assert corners.fit_corners(crop) == {}
    assert all(corners.fit_corner(crop, c) is None for c in corners.CORNER_NAMES)


def test_a_square_corner_in_a_loose_crop_has_no_radius():
    """A crop a couple of pixels larger than the print: thin lines of lid along the sides,
    which the inset trims; no arc is made up where they meet."""
    image, mask = print_image(1000, 700, 0)
    crop = np.full((704, 1004, 3), 255, np.uint8)
    crop[2:702, 2:1002] = image
    assert corners.fit_corners(crop) == {}


def test_a_square_corner_is_not_touched():
    image, mask = print_image(1000, 700, 0)
    crop = on_lid(image, mask, 10)  # black behind: no lid colour to find either
    treated = corners.treat(crop, 4, LID)
    assert treated.corners == {"rounded": 0}
    assert np.array_equal(treated.image, crop[4:-4, 4:-4])


def test_an_odd_corner_is_fitted_again_near_the_others():
    image, mask = print_image(1000, 700, 45)
    crop = on_lid(image, mask)
    fits = corners.fit_corners(crop)
    assert len(fits) == 4
    assert max(abs(r - 45) for r, _s in fits.values()) <= 2


# ---------------------------------------------------------------------------
# LaMa's context
# ---------------------------------------------------------------------------


def test_a_large_gap_grows_its_window_until_it_is_a_small_share():
    mask = np.zeros((1400, 2000), np.uint8)
    cv2.fillPoly(mask, [np.array([[0, 0], [230, 0], [0, 230]])], 255)  # a broken corner
    side = corners.corner_side(mask, "tl", None, 700)
    assert side > corners.TILE
    assert (mask[:side, :side] > 0).mean() <= corners.HOLE_SHARE


def test_the_window_is_at_least_three_radii():
    mask = np.zeros((1400, 2000), np.uint8)
    assert corners.corner_side(mask, "br", 120, 700) == 360
    assert corners.corner_side(mask, "br", 30, 700) == corners.TILE


def test_lama_sees_the_gap_neutral_not_the_shadow():
    image, mask = print_image(1000, 700, 45)
    image, mask, _shadow = broken(image, mask)
    crop = on_lid(image, mask)
    gaps = corners.find_gaps(crop, LID)
    seen = []

    def inpaint(mosaic, holes):
        seen.append(cv2.cvtColor(mosaic, cv2.COLOR_BGR2GRAY)[holes > 0])
        return mosaic

    with corners.Filler(inpaint) as filler:
        corners.fill(crop, gaps, filler=filler)
    assert seen and np.percentile(seen[0], 1) > 60  # no dark shadow or white lid in the gap


def test_faces_are_boxes():
    assert corners.face_boxes([DetectedFace(1, 2, 3, 4, 0.9)]) == [(1, 2, 3, 4)]
