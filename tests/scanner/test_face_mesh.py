"""The shared face mesh on a photo (docs/spec/eye-color.md, 1): from YuNet's eyes."""

from pathlib import Path

import cv2
import numpy as np
import pytest
from django.conf import settings

from scanner.services import embeddings, eye_color, face_mesh
from scanner.services import faces as detector

PORTRAIT = Path(__file__).resolve().parents[1] / "fixtures" / "portrait_lincoln_1863.jpg"


@pytest.mark.image
@pytest.mark.parametrize("angle", [0, 12])
def test_irises_are_found_from_yunet_eyes_even_when_the_head_is_tilted(angle):
    image = cv2.imread(str(PORTRAIT))
    if angle:
        height, width = image.shape[:2]
        turn = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1.0)
        image = cv2.warpAffine(image, turn, (width, height), borderMode=cv2.BORDER_REPLICATE)
    box = max(detector.detect_faces(image, settings.YUNET_MODEL_PATH, 0.5), key=lambda f: f.w * f.h)
    _aligned, landmarks = embeddings._aligned_face(image, (box.x, box.y, box.w, box.h))
    face = eye_color.FaceBox(box.x, box.y, box.w, box.h, [list(p) for p in landmarks[:2]])
    points = face_mesh.points_for_face(image, face)
    assert points is not None and points.shape == (478, 2)
    eye_distance = np.linalg.norm(np.subtract(landmarks[1], landmarks[0]))
    irises = points[[468, 473]]
    nearest = [np.linalg.norm(irises - eye, axis=1).min() for eye in landmarks[:2]]
    assert max(nearest) < 0.25 * eye_distance
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    found = eye_color.locate_eyes(lab, face, points, 3)
    assert any(result.eye is not None for result in found)


def test_the_crop_follows_the_eye_line():
    matrix = face_mesh.crop_matrix_from_eyes((100, 100), (200, 140))
    eyes = np.array([[100, 100, 1], [200, 140, 1]]) @ matrix.T
    assert eyes[0, 1] == pytest.approx(eyes[1, 1])  # level in the crop
    assert 0 < eyes[0, 0] < eyes[1, 0] < face_mesh.INPUT
    assert face_mesh.crop_matrix_from_eyes((100, 100), (101, 100)) is None
