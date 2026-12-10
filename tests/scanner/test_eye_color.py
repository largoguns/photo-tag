"""The eye colour's image work (docs/spec/eye-color.md, 1–3) on synthetic eyes: masks,
measuring with a colour cast, the reference of a person and the correction."""

import datetime
import math

import cv2
import numpy as np
import pytest

from scanner.services import eye_color, face_mesh

SKIN = (150, 170, 205)  # BGR
SCLERA = (235, 235, 235)
BROWN = (40, 70, 110)  # BGR of a brown iris
BLUE = (170, 120, 70)


def eye_points(points, index, center, radius, opening=1.1, width=2.2):
    """Fill the mesh points of one eye: iris centre and border, and the eyelid contour."""
    center_index, border = face_mesh.IRISES[index]
    cx, cy = center
    points[center_index] = center
    for k, (dx, dy) in zip(border, ((1, 0), (0, 1), (-1, 0), (0, -1)), strict=True):
        points[k] = (cx + dx * radius, cy + dy * radius)
    contour = face_mesh.EYE_CONTOURS[index]
    for k, mesh_index in enumerate(contour):
        angle = math.pi + k * 2 * math.pi / len(contour)
        points[mesh_index] = (
            cx + width * radius * math.cos(angle),
            cy + opening * radius * math.sin(angle),
        )


def synthetic_face(iris=BROWN, radius=12, size=(240, 320), opening=1.1, red_pupil=False, cast=None):
    """A BGR image with two eyes and its 478 mesh points (only the eyes filled)."""
    height, width = size
    image = np.full((height, width, 3), SKIN, np.uint8)
    points = np.zeros((face_mesh.POINTS, 2))
    centers = [(width * 0.35, height * 0.45), (width * 0.65, height * 0.45)]
    for index, (cx, cy) in enumerate(centers):
        eye_points(points, index, (cx, cy), radius, opening)
        axes = (int(2.2 * radius), max(1, int(opening * radius)))
        cv2.ellipse(image, (int(cx), int(cy)), axes, 0, 0, 360, SCLERA, -1, cv2.LINE_AA)
        mask = np.zeros(image.shape[:2], np.uint8)
        cv2.ellipse(mask, (int(cx), int(cy)), axes, 0, 0, 360, 255, -1)
        iris_layer = image.copy()
        cv2.circle(iris_layer, (int(cx), int(cy)), radius, iris, -1, cv2.LINE_AA)
        # A little texture, as real irises have.
        noise = np.random.default_rng(index).integers(-8, 8, iris_layer.shape)
        iris_layer = np.clip(iris_layer.astype(int) + noise, 0, 255).astype(np.uint8)
        pupil = (40, 40, 200) if red_pupil else (15, 15, 15)
        cv2.circle(iris_layer, (int(cx), int(cy)), int(radius * 0.28), pupil, -1)
        cv2.circle(
            iris_layer, (int(cx + radius * 0.4), int(cy - radius * 0.4)), 2, (255, 255, 255), -1
        )
        image = np.where(mask[..., None] > 0, iris_layer, image)
    if cast is not None:
        image = np.clip(image.astype(int) + np.array(cast), 0, 255).astype(np.uint8)
    box = eye_color.FaceBox(width * 0.15, height * 0.15, width * 0.7, height * 0.75)
    return image, box, points


def lab_of(bgr):
    pixel = np.array([[bgr]], np.uint8)
    return tuple(float(v) for v in cv2.cvtColor(pixel, cv2.COLOR_BGR2LAB)[0, 0])


# --- 1. Iris mask -----------------------------------------------------------------------


def test_the_mask_covers_the_iris_without_pupil_highlights_or_eyelid():
    image, box, points = synthetic_face(radius=14)
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    eyes = [r.eye for r in eye_color.locate_eyes(lab, box, points, 3)]
    assert all(eye is not None for eye in eyes)
    for eye in eyes:
        x0, y0, x1, y1 = eye.roi
        cx, cy = eye.center[0] - x0, eye.center[1] - y0
        yy, xx = np.mgrid[0 : y1 - y0, 0 : x1 - x0]
        distance = np.hypot(xx - cx, yy - cy)
        hard = eye.hard
        # Inside the iris ring, not in the pupil.
        assert hard[(distance > 0.4 * eye.radius) & (distance < 0.8 * eye.radius)].mean() > 0.8
        assert not hard[distance < 0.25 * eye.radius].any()
        # Nothing outside the circle (the eyelid and the white of the eye).
        assert not hard[distance > eye.radius + 0.5].any()
        # The highlight is out.
        hx, hy = int(round(cx + 0.4 * eye.radius)), int(round(cy - 0.4 * eye.radius))
        assert not hard[hy, hx]


def test_the_eyelid_cuts_the_iris():
    image, box, points = synthetic_face(radius=14, opening=0.8)
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    eye = eye_color.locate_eyes(lab, box, points, 3)[0].eye
    x0, y0, _x1, _y1 = eye.roi
    top = int(eye.center[1] - y0 - 0.95 * eye.radius)
    assert not eye.circle[: max(0, top), :].any()


def test_a_closed_eye_or_a_small_iris_is_discarded():
    image, box, points = synthetic_face(radius=14, opening=0.1)
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    assert {r.reason for r in eye_color.locate_eyes(lab, box, points, 3)} == {eye_color.CLOSED}
    image, box, points = synthetic_face(radius=2)
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    assert {r.reason for r in eye_color.locate_eyes(lab, box, points, 3)} == {eye_color.TOO_SMALL}


def test_a_mesh_outside_the_face_is_not_used():
    image, _box, points = synthetic_face()
    far = eye_color.FaceBox(0, 0, 20, 20)
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    assert {r.reason for r in eye_color.locate_eyes(lab, far, points, 3)} == {eye_color.NO_MESH}


# --- 2. Measuring -----------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["added", "multiplied"])
def test_a_brown_eye_with_an_orange_cast_is_measured_brown(kind):
    clean, box, points = synthetic_face(BROWN, radius=14)
    real = eye_color.measure_face(clean, box, points, min_radius=6)
    if kind == "added":
        cast, _box, _points = synthetic_face(BROWN, radius=14, cast=(-20, 0, 18))
    else:  # a faded print: every channel scaled differently
        cast = np.clip(clean.astype(float) * (0.82, 0.98, 1.1), 0, 255).astype(np.uint8)
    measured = eye_color.measure_face(cast, box, points, min_radius=6)
    assert measured.lab is not None and real.lab is not None
    chroma_only = (real.lab[0], measured.lab[1], measured.lab[2])
    assert eye_color.delta_e(chroma_only, real.lab) < 5
    assert eye_color.label_for(measured.lab) in (eye_color.BROWN, eye_color.DARK_BROWN)


def test_a_red_pupil_discards_the_sample():
    image, box, points = synthetic_face(BROWN, radius=14, red_pupil=True)
    # A red flash reflection all over the iris too.
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    for eye in [r.eye for r in eye_color.locate_eyes(lab, box, points, 3)]:
        cv2.circle(image, tuple(int(v) for v in eye.center), int(eye.radius), (30, 30, 210), -1)
    measured = eye_color.measure_face(image, box, points, min_radius=6)
    assert measured.lab is None and measured.reason == eye_color.RED_EYE


def test_labels():
    assert eye_color.label_for(lab_of(BLUE)) == eye_color.BLUE
    for key, lab in eye_color.EYE_PRESETS.items():
        assert eye_color.label_for(lab) == key


# --- Reference --------------------------------------------------------------------------

TODAY = datetime.date(2026, 12, 10)


def sample(lab, years_ago=None, radius=8.0, weight=None):
    taken = TODAY.replace(year=TODAY.year - years_ago) if years_ago is not None else None
    w = weight if weight is not None else eye_color.sample_weight(radius, 300, taken, today=TODAY)
    return eye_color.Sample(lab, w, radius, taken)


def test_recent_photos_weigh_more():
    assert eye_color.recency(TODAY.replace(year=2016), TODAY) == 1.0
    assert eye_color.recency(TODAY.replace(year=1960), TODAY) == eye_color.OLDEST_WEIGHT
    assert eye_color.recency(None, TODAY) == eye_color.UNDATED_WEIGHT
    old = eye_color.recency(TODAY.replace(year=1990), TODAY)
    assert eye_color.OLDEST_WEIGHT < old < 1.0
    green, brown = (120, 118, 145), (95, 140, 150)
    result = eye_color.reference(
        [sample(green, 2), sample(green, 3), sample(brown, 45), sample(brown, 48)], TODAY
    )
    assert eye_color.delta_e(result.lab, green) < eye_color.delta_e(result.lab, brown)


def test_wild_samples_are_left_out():
    brown = (95, 140, 150)
    near = [(96, 141, 151), (94, 139, 149), (95, 141, 150), (97, 140, 152)]
    result = eye_color.reference([sample(c, 5) for c in near] + [sample((140, 120, 105), 5)])
    assert result.samples == 4
    assert eye_color.delta_e(result.lab, brown) < 3


def test_confident_rules():
    brown = (95, 140, 150)
    three = [sample(brown, 5), sample((96, 141, 150), 6), sample((94, 139, 151), 7)]
    assert eye_color.reference(three, TODAY).confident
    assert not eye_color.reference(three[:2], TODAY).confident  # small irises
    big_recent = [sample(brown, 3, radius=11), sample(brown, 4, radius=12)]
    assert eye_color.reference(big_recent, TODAY).confident
    big_old = [sample(brown, 30, radius=11)]
    assert not eye_color.reference(big_old, TODAY).confident
    spread = [sample((95, 140, 150), 5), sample((95, 150, 160), 5), sample((95, 130, 140), 5)]
    assert not eye_color.reference(spread, TODAY).confident


# --- 3. Correcting ----------------------------------------------------------------------


def target_for(box, lab, **extra):
    return eye_color.Target(1, 1, box, lab=lab, **extra)


def test_a_darker_iris_is_never_lightened_and_only_the_iris_changes():
    image, box, points = synthetic_face(BROWN, radius=14)
    blue = eye_color.EYE_PRESETS[eye_color.BLUE]
    fixed, report = eye_color.fix(image, [target_for(box, blue)], mesh=lambda *_: points)
    assert report[0]["applied"] and report[0]["delta_e"] > 6
    before = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(int)
    after = cv2.cvtColor(fixed, cv2.COLOR_BGR2LAB).astype(int)
    # The brown iris is darker than blue's reference: its L stays (a BGR round trip may
    # move it by a unit or two).
    assert np.abs(after[..., 0] - before[..., 0]).max() <= 3
    changed = np.abs(after[..., 1:] - before[..., 1:]).max(axis=2) > 3
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    allowed = np.zeros(changed.shape, bool)
    for eye in [r.eye for r in eye_color.locate_eyes(lab, box, points, 3)]:
        x0, y0, x1, y1 = eye.roi
        allowed[y0:y1, x0:x1] |= cv2.dilate(eye.circle.astype(np.uint8), np.ones((5, 5))) > 0
    assert changed.any() and not (changed & ~allowed).any()
    measured = eye_color.measure_face(fixed, box, points, min_radius=6)
    assert eye_color.label_for(measured.lab) in (eye_color.BLUE, eye_color.GRAY)


LIGHT_GREY_BLUE = (190, 180, 168)  # BGR: the light iris an engine may give dark eyes


def test_a_light_iris_is_darkened_towards_the_reference_keeping_its_texture():
    image, box, points = synthetic_face(LIGHT_GREY_BLUE, radius=14)
    dark_brown = eye_color.EYE_PRESETS[eye_color.DARK_BROWN]
    fixed, report = eye_color.fix(image, [target_for(box, dark_brown)], mesh=lambda *_: points)
    assert report[0]["applied"]
    lab_before = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    lab_after = cv2.cvtColor(fixed, cv2.COLOR_BGR2LAB)
    for eye in [r.eye for r in eye_color.locate_eyes(lab_before, box, points, 3)]:
        x0, y0, x1, y1 = eye.roi
        before = lab_before[y0:y1, x0:x1, 0].astype(float)
        after = lab_after[y0:y1, x0:x1, 0].astype(float)
        gain = eye_color.light_gain(np.median(before[eye.hard]), dark_brown[0])
        assert gain < 0.6
        assert np.median(after[eye.hard]) == pytest.approx(
            np.median(before[eye.hard]) * gain, abs=4
        )
        # The texture is scaled, not flattened.
        assert np.std(after[eye.hard]) == pytest.approx(np.std(before[eye.hard]) * gain, abs=2)
        # The highlights keep their light.
        highlights = eye.circle & ~eye.pupil & ~eye.hard
        assert highlights.any()
        assert np.median(after[highlights]) >= np.median(before[highlights]) - 6
    measured = eye_color.measure_face(fixed, box, points, min_radius=6)
    assert eye_color.label_for(measured.lab) in (eye_color.DARK_BROWN, eye_color.BROWN)


def test_the_change_spares_the_white_of_the_eye_the_highlights_and_the_pupil():
    size, centre, radius = 41, 20, 10
    yy, xx = np.mgrid[:size, :size]
    distance = np.hypot(xx - centre, yy - centre)
    lightness = np.full((size, size), 200.0, np.float32)  # the white of the eye
    lightness[distance <= radius - 2] = 60.0  # the real iris, smaller than its circle
    lightness[distance <= 3] = 15.0  # pupil
    lightness[14:16, 24:26] = 250.0  # a highlight
    lightness[23:25, 15:17] = 110.0  # a lighter fleck of the iris, not a highlight
    lightness[20:24, 11:13] = 60.0  # iris where the pupil was placed a little off
    pupil = (distance <= 3) | ((yy >= 20) & (yy < 24) & (xx >= 11) & (xx < 13))
    eye = eye_color.Eye(
        center=(centre, centre),
        radius=radius,
        roi=(0, 0, size, size),
        soft=np.zeros((size, size), np.float32),
        hard=(distance <= radius - 2) & (distance > 3),
        circle=distance <= radius,
        pupil=pupil,
        sclera=distance > radius,
    )
    mask = eye_color.change_mask(lightness, eye, 60.0)
    iris = (lightness == 60.0) & eye.circle
    assert (mask[iris] == 1.0).all()  # full inside: no lighter ring nor specks
    assert (mask[lightness >= 200] == 0).all()  # the white of the eye and the highlight
    assert (mask[lightness == 110.0] == 1.0).all()  # a fleck is darkened with the rest
    assert (mask[distance <= 3] == 0).all()  # the real pupil, darker than the iris
    assert (mask[pupil & (lightness == 60.0)] == 1.0).all()


def test_the_intensity_darkens_only_part_of_the_way():
    assert eye_color.light_gain(200, 70) == pytest.approx(0.35)
    assert eye_color.light_gain(140, 70) == pytest.approx(0.5)
    assert eye_color.light_gain(140, 70, intensity=0.5) == pytest.approx(0.75)
    assert eye_color.light_gain(60, 70) == 1.0  # never lighter
    assert eye_color.light_gain(140, 70, intensity=1.2) == pytest.approx(0.5)


def test_same_hue_but_much_lighter_is_not_already_close():
    image, box, points = synthetic_face(LIGHT_GREY_BLUE, radius=14)
    measured = eye_color.measure_face(image, box, points, min_radius=6)
    darker = (measured.lab[0] * 0.5, measured.lab[1], measured.lab[2])
    fixed, report = eye_color.fix(image, [target_for(box, darker)], mesh=lambda *_: points)
    assert report[0]["applied"] and fixed is not image


def test_an_eye_already_close_is_left_alone():
    image, box, points = synthetic_face(BROWN, radius=14)
    measured = eye_color.measure_face(image, box, points, min_radius=6)
    fixed, report = eye_color.fix(image, [target_for(box, measured.lab)], mesh=lambda *_: points)
    assert fixed is image
    assert report[0]["reason"] == eye_color.ALREADY_CLOSE_REASON


def test_faces_without_a_colour_are_left_as_they_are():
    image, box, points = synthetic_face(BROWN, radius=14)
    targets = [
        eye_color.Target(1, None, box, reason=eye_color.NO_REFERENCE),
        eye_color.Target(2, 5, box, reason=eye_color.DISABLED),
        eye_color.Target(3, 6, box, mode="skip"),
    ]
    fixed, report = eye_color.fix(image, targets, mesh=lambda *_: points)
    assert fixed is image
    assert [e["reason"] for e in report] == [
        eye_color.NO_REFERENCE,
        eye_color.DISABLED,
        eye_color.SKIPPED,
    ]


def test_no_mesh_is_said():
    image, box, _points = synthetic_face()
    _fixed, report = eye_color.fix(
        image, [target_for(box, eye_color.EYE_PRESETS["blue"])], mesh=lambda *_: None
    )
    assert report[0]["reason"] == eye_color.NO_MESH


def test_a_picked_colour_and_intensity():
    picked = eye_color.hex_to_lab("#2f6db5")
    back = eye_color.lab_to_hex(picked)
    channels = [(int(back[i : i + 2], 16), int("#2f6db5"[i : i + 2], 16)) for i in (1, 3, 5)]
    assert all(abs(got - wanted) <= 2 for got, wanted in channels)
    assert eye_color.hex_to_lab("azul") is None
    almost_black = eye_color.picked_reference((10, 140, 120))
    assert almost_black[0] == pytest.approx(30 * 255 / 100)
    image, box, points = synthetic_face(BROWN, radius=14)
    blue = eye_color.EYE_PRESETS[eye_color.BLUE]
    soft, _r = eye_color.fix(
        image, [target_for(box, blue, intensity=0.5, manual=True)], mesh=lambda *_: points
    )
    strong, _r = eye_color.fix(
        image, [target_for(box, blue, intensity=1.2, manual=True)], mesh=lambda *_: points
    )
    eye = eye_color.locate_eyes(cv2.cvtColor(image, cv2.COLOR_BGR2LAB), box, points, 3)[0].eye
    x0, y0, x1, y1 = eye.roi

    def chroma(img):
        roi = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)[y0:y1, x0:x1][eye.hard].astype(float)
        return np.hypot(roi[:, 1] - 128, roi[:, 2] - 128).mean()

    assert chroma(strong) > chroma(soft) * 1.5


def test_circles_marked_by_hand_only_change_inside():
    image, box, _points = synthetic_face(BROWN, radius=14)
    circle = {"x": 320 * 0.35, "y": 240 * 0.45, "r": 14}
    target = target_for(box, eye_color.EYE_PRESETS["green"], circles=[circle], manual=True)
    fixed, report = eye_color.fix(image, [target], mesh=lambda *_: None)
    assert report[0]["applied"]
    diff = np.abs(fixed.astype(int) - image.astype(int)).max(axis=2) > 3
    yy, xx = np.mgrid[0 : image.shape[0], 0 : image.shape[1]]
    inside = np.hypot(xx - circle["x"], yy - circle["y"]) <= circle["r"] + 2
    assert diff.any() and not (diff & ~inside).any()


def test_baby_age():
    assert eye_color.age_at(datetime.date(2020, 5, 1), datetime.date(2021, 4, 30)) == 0
    assert eye_color.age_at(datetime.date(2020, 5, 1), datetime.date(2023, 5, 1)) == 3
    assert eye_color.age_at(None, datetime.date(2023, 5, 1)) is None
