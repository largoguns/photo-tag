from pathlib import Path

import cv2
import numpy as np
import pytest
from django.conf import settings

from scanner.services import embeddings
from scanner.services import faces as detector
from videos.services import canvas as canvases
from videos.services import faces, mesh

PORTRAIT = Path(__file__).resolve().parents[1] / "fixtures" / "portrait_lincoln_1863.jpg"
CANVAS = canvases.Canvas(1080, 1080)


def test_the_model_is_in_the_repository_and_loads():
    assert Path(settings.FACE_MESH_MODEL_PATH).is_file()
    assert mesh._net(settings.FACE_MESH_MODEL_PATH) is not None


def test_no_face_gives_no_points():
    assert mesh.face_points(np.full((1080, 1080, 3), 128, np.uint8), CANVAS) is None


def test_points_land_on_a_real_face():
    """Public domain portrait (tests/fixtures/README.md): aligned, then meshed."""
    image = cv2.imread(str(PORTRAIT))
    box = max(detector.detect_faces(image, settings.YUNET_MODEL_PATH, 0.5), key=lambda f: f.w * f.h)
    _, landmarks = embeddings._aligned_face(image, (box.x, box.y, box.w, box.h))
    frame = faces.align(image, landmarks, CANVAS)
    points = mesh.face_points(frame, CANVAS)
    assert points is not None and points.shape == (478, 2)
    template = faces.template(CANVAS)
    eye_distance = template[1, 0] - template[0, 0]
    irises = points[[468, 473]]  # the two iris centres of the 478-point model
    nearest = [np.linalg.norm(irises - eye, axis=1).min() for eye in template[:2]]
    assert max(nearest) < 0.25 * eye_distance


@pytest.mark.parametrize("width,height", [(1080, 1080), (1920, 1080)])
def test_crop_is_centred_on_the_template_face(width, height):
    canvas = canvases.Canvas(width, height)
    matrix, (x0, y0, side) = mesh._crop_matrix(canvas)
    template = faces.template(canvas)
    eyes = template[:2].mean(axis=0)
    assert x0 < eyes[0] < x0 + side and y0 < eyes[1] < y0 + side
    corner = matrix @ np.array([x0 + side, y0 + side, 1.0])
    assert corner == pytest.approx([mesh.INPUT, mesh.INPUT])
