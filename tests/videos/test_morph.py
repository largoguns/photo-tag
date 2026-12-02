import numpy as np
import pytest

from videos.services import canvas as canvases
from videos.services import morph

CANVAS = canvases.Canvas(320, 240)


def _face_points(shift=0.0, scale=1.0):
    """A ring of 40 points (a stand-in for a face mesh) around the canvas centre."""
    angles = np.linspace(0, 2 * np.pi, 40, endpoint=False)
    radius = 60 * scale
    return np.stack([160 + shift + radius * np.cos(angles), 120 + radius * np.sin(angles)], axis=1)


def _gradient(seed):
    rng = np.random.default_rng(seed)
    base = np.zeros((240, 320, 3), np.uint8)
    base[...] = rng.integers(40, 220, 3)
    base[:, :, 0] = np.linspace(0, 255, 320, dtype=np.uint8)
    return base


def test_the_triangulation_covers_the_whole_canvas():
    points = morph.with_border(_face_points(), CANVAS)
    triangles = morph.triangulate(points, CANVAS)
    assert len(triangles) > 40
    assert set(range(len(points))) == set(triangles.ravel())  # every point is used
    m = morph.Morph(_gradient(1), _face_points(), _gradient(2), _face_points(10), CANVAS)
    points_mid = m.points_at(0.5)
    _, valid = morph._inverse_affines(m.points_a, points_mid, m.triangles)
    index = m._triangle_map(points_mid, valid)
    assert (index != morph.NO_TRIANGLE).mean() > 0.99


def test_ends_are_the_two_images():
    a, b = _gradient(1), _gradient(2)
    m = morph.Morph(a, _face_points(), b, _face_points(20, 1.2), CANVAS)
    assert np.array_equal(m.frame(0.0), a)
    assert np.array_equal(m.frame(1.0), b)


def test_same_image_and_points_stay_the_same():
    a = _gradient(3)
    m = morph.Morph(a, _face_points(), a, _face_points(), CANVAS)
    middle = m.frame(0.5)
    assert np.abs(middle.astype(int) - a.astype(int)).mean() < 1.5
    assert (middle.max(axis=2) == 0).sum() == 0  # no black holes


def test_points_are_interpolated_and_eased():
    m = morph.Morph(_gradient(1), _face_points(), _gradient(2), _face_points(40), CANVAS)
    assert m.points_at(0.5)[0, 0] == pytest.approx(_face_points(20)[0, 0])
    border = morph.border_points(CANVAS)
    assert np.allclose(m.points_at(0.3)[-8:], border)  # the border never moves


def test_a_moved_dot_follows_the_points():
    """A bright dot at a face point travels with that point during the morph."""
    a, b = np.zeros((240, 320, 3), np.uint8), np.zeros((240, 320, 3), np.uint8)
    pa, pb = _face_points(), _face_points(40)
    x0, y0 = pa[0].round().astype(int)
    x1, y1 = pb[0].round().astype(int)
    a[y0 - 2 : y0 + 3, x0 - 2 : x0 + 3] = 255
    b[y1 - 2 : y1 + 3, x1 - 2 : x1 + 3] = 255
    m = morph.Morph(a, pa, b, pb, CANVAS)
    middle = m.frame(0.5, eased=False)
    xm, ym = m.points_at(0.5)[0].round().astype(int)
    assert middle[ym, xm].max() > 200
