"""DINOv2 scene, background and clothing fingerprints and the «mismo sitio» geometry
check (docs/spec/event-matching.md, 1.1 and 1.2)."""

import cv2
import numpy as np
import pytest

from catalog.models import Photo
from scanner.services import geo_match, scene_v2

# --- background and clothes, without the model --------------------------------------------


def test_the_people_are_masked_down_to_the_body():
    mask = scene_v2.people_mask((448, 448), [(196, 28, 56, 56)])  # a face up in the middle
    assert mask[1:3, 7:9].all()  # the face
    assert mask[4:15, 6:10].all()  # its body below, ×3 the width
    assert not mask[:, :4].any() and not mask[:, 12:].any()


def test_a_background_needs_a_quarter_of_the_photo():
    rng = np.random.default_rng(0)
    tokens = rng.normal(size=(257, scene_v2.DIM)).astype(np.float32)
    empty = scene_v2.background(tokens, (448, 448), [])
    assert empty.shape == (scene_v2.DIM,) and np.linalg.norm(empty) == pytest.approx(1, abs=1e-5)
    huge_face = [(20, 0, 400, 300)]  # a face covering most of the photo, and its body
    assert scene_v2.background(tokens, (448, 448), huge_face) is None


def test_the_clothes_box_is_under_the_chin_and_clamped():
    assert scene_v2.clothes_box((600, 800), (100, 100, 100, 100)) == (40, 200, 260, 450)
    assert scene_v2.clothes_box((600, 800), (700, 560, 100, 100)) is None  # off the photo


# --- with the model ----------------------------------------------------------------------

needs_model = pytest.mark.skipif(
    not scene_v2.available(), reason="DINOv2 is not in REMOTE_MODELS_DIR"
)


@pytest.fixture
def onnx():
    pytest.importorskip("onnxruntime")


@pytest.mark.image
@needs_model
def test_fingerprints_have_their_size_and_norm(onnx):
    rng = np.random.default_rng(1)
    image = rng.integers(0, 255, (600, 800, 3), dtype=np.uint8)
    faces = [(300, 100, 80, 80, True), (600, 100, 30, 30, True), (100, 100, 80, 80, False)]
    scene, back, clothes = scene_v2.compute(image, faces)
    for vector in (scene, back):
        assert vector.shape == (384,) and np.linalg.norm(vector) == pytest.approx(1, abs=1e-4)
    assert set(clothes) == {0}  # only the named face wider than 40 px
    vector, colour = clothes[0]
    assert vector.shape == (384,) and len(colour) == 3


@pytest.mark.image
@needs_model
def test_a_photo_and_its_named_faces_are_stored(onnx, photo, admin_user):
    from catalog.models import Person

    face = photo.faces.first()
    face.person = Person.objects.create(display_name="María")
    face.save()
    assert scene_v2.fingerprint(photo)
    stored = Photo.objects.filter(pk=photo.pk).values_list("scene_v2", "background_v2").get()
    assert len(scene_v2.from_bytes(stored[0])) == 384
    face.refresh_from_db()
    assert len(scene_v2.from_bytes(face.clothing_embedding)) == 384
    assert scene_v2.missing().filter(pk=photo.pk).count() == 0


# --- «mismo sitio» -----------------------------------------------------------------------


def pattern(seed, size=(900, 1200)):
    """A printed pattern: tiles, shapes and text, like a wall or a bench."""
    rng = np.random.default_rng(seed)
    image = np.full((*size, 3), 200, np.uint8)
    for _ in range(140):
        x, y = int(rng.integers(0, size[1])), int(rng.integers(0, size[0]))
        colour = [int(c) for c in rng.integers(0, 255, 3)]
        if rng.random() < 0.5:
            cv2.rectangle(
                image,
                (x, y),
                (x + int(rng.integers(20, 90)), y + int(rng.integers(20, 90))),
                colour,
                -1,
            )
        else:
            cv2.circle(image, (x, y), int(rng.integers(8, 45)), colour, -1)
    return image


@pytest.mark.image
def test_geo_is_high_for_the_same_place_and_low_for_another():
    place = pattern(3)
    matrix = cv2.getRotationMatrix2D((600, 450), 4, 0.92)
    turned = cv2.warpAffine(place, matrix, (1200, 900), borderValue=(200, 200, 200))
    same = geo_match.match(geo_match.features(place), geo_match.features(turned))
    other = geo_match.match(geo_match.features(place), geo_match.features(pattern(4)))
    assert same.same_place and same.score >= 0.5
    assert not other.same_place and other.score == 0
