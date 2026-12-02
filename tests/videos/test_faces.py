import math

import cv2
import numpy as np
import pytest

from videos.services import canvas as canvases
from videos.services import faces

CANVAS = canvases.Canvas(1080, 1080)


def _similarity(points, angle_degrees, scale, offset):
    angle = math.radians(angle_degrees)
    rotation = scale * np.array(
        [[math.cos(angle), -math.sin(angle)], [math.sin(angle), math.cos(angle)]]
    )
    return np.asarray(points) @ rotation.T + offset


@pytest.mark.parametrize("ratio", [0.18, 0.28])
def test_template_puts_the_eyes_at_the_configured_distance(settings, ratio):
    settings.VIDEO_FACE_EYE_DISTANCE = ratio
    points = faces.template(CANVAS)
    left, right = points[0], points[1]
    assert left[1] == pytest.approx(0.38 * 1080) and right[1] == pytest.approx(0.38 * 1080)
    assert right[0] - left[0] == pytest.approx(ratio * 1080)
    assert (left[0] + right[0]) / 2 == pytest.approx(540)


def test_the_default_framing_shows_head_and_shoulders(settings):
    assert settings.VIDEO_FACE_EYE_DISTANCE == pytest.approx(0.18)


def test_highlight_follows_the_framing(settings):
    """A closer framing protects more of the frame; the rest is clearly softened."""
    frame = np.full((1080, 1080, 3), 200, np.uint8)
    settings.VIDEO_FACE_EYE_DISTANCE = 0.18
    far = faces.highlight(frame, CANVAS)
    settings.VIDEO_FACE_EYE_DISTANCE = 0.28
    near = faces.highlight(frame, CANVAS)
    assert (far < 150).mean() > (near < 150).mean()
    assert (far < 150).mean() > 0.4  # most of the background is darkened


@pytest.mark.parametrize("angle,scale", [(0, 0.3), (17, 0.25), (-25, 0.5)])
def test_aligned_eyes_land_on_the_template(angle, scale):
    """Synthetic face: its eyes end up on the template within ±2 px (spec 14)."""
    template = faces.template(CANVAS)
    landmarks = _similarity(template, angle, scale, (180, 140))
    image = np.full((600, 800, 3), 90, np.uint8)
    for x, y in landmarks[:2]:  # a white dot on each eye
        cv2.circle(image, (round(x), round(y)), 3, (255, 255, 255), -1)

    matrix = faces.alignment(landmarks.tolist(), CANVAS)
    assert np.allclose(faces.transform(landmarks[:2], matrix), template[:2], atol=2)

    aligned = faces.align(image, landmarks.tolist(), CANVAS)
    for x, y in template[:2]:
        patch = aligned[round(y) - 2 : round(y) + 3, round(x) - 2 : round(x) + 3]
        assert patch.max() > 200  # the eye dot is there
    assert faces.eye_roll(landmarks.tolist(), CANVAS) < 1


def test_area_outside_the_photo_is_filled_not_black():
    template = faces.template(CANVAS)
    landmarks = _similarity(template, 0, 0.15, (300, 200))  # small face: the photo shrinks
    image = np.full((600, 800, 3), 150, np.uint8)
    aligned = faces.align(image, landmarks.tolist(), CANVAS)
    assert aligned.min() > 100


def test_asymmetry_grows_when_the_face_turns():
    from tests.videos.conftest import frontal_landmarks

    assert faces.asymmetry(frontal_landmarks(0, 0, 100, 100)) < 0.05
    assert faces.asymmetry(frontal_landmarks(0, 0, 100, 100, turn=0.6)) > 0.35
    with pytest.raises(ValueError):
        faces.asymmetry([[0, 0]])


def test_highlight_keeps_the_face_and_darkens_the_background():
    frame = np.full((1080, 1080, 3), 200, np.uint8)
    result = faces.highlight(frame, CANVAS)
    eyes = faces.template(CANVAS)[:2].mean(axis=0)
    assert result[round(eyes[1]) + 60, round(eyes[0])].mean() > 190
    assert result[20, 20].mean() < 160


def test_vertical_template_keeps_the_face_size(settings):
    settings.VIDEO_FACE_EYE_DISTANCE = 0.18
    vertical = canvases.for_format(canvases.VERTICAL)
    left, right = faces.template(vertical)[:2]
    assert right[0] - left[0] == pytest.approx(0.18 * 1080)  # as in the square format
    assert left[1] == pytest.approx(0.38 * 1920)  # shoulders and more below
