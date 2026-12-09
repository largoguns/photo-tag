import numpy as np
import pytest
from django.core.management import call_command

from catalog.models import Face
from scanner.services import embeddings, faces, pipeline
from tests.scanner.test_pipeline import put_scan

pytestmark = pytest.mark.django_db


def test_embedding_is_normalized_128_vector_without_landmarks():
    image = np.random.default_rng(0).integers(0, 255, (600, 800, 3), dtype=np.uint8)

    vector = embeddings.compute_embedding(image, (100, 100, 80, 100))

    assert vector.shape == (128,)
    assert np.linalg.norm(vector) == pytest.approx(1, abs=1e-4)


def test_embedding_roundtrip_bytes():
    vector = np.arange(128, dtype=np.float32)
    assert np.array_equal(embeddings.from_bytes(embeddings.to_bytes(vector)), vector)


def test_compute_missing_fills_only_missing(photo):
    first, second = photo.faces.all()
    Face.objects.filter(pk=second.pk).update(embedding=b"\0" * 512, landmarks=[])

    assert embeddings.compute_missing() == 1

    first.refresh_from_db()
    assert len(first.embedding) == 512
    assert embeddings.compute_missing() == 0


def test_removed_faces_are_skipped(photo):
    Face.objects.filter(photo=photo).update(status=Face.Status.REMOVED)
    assert embeddings.compute_missing() == 0


def test_compute_embeddings_command_recomputes_all(photo):
    Face.objects.update(embedding=b"\0" * 512)
    call_command("compute_embeddings", "--all")
    assert not Face.objects.filter(embedding=b"\0" * 512).exists()


@pytest.fixture
def fake_faces(monkeypatch):
    monkeypatch.setattr(
        faces,
        "detect_faces",
        lambda image, model, threshold: [faces.DetectedFace(30, 30, 60, 60, 0.95)],
    )


@pytest.mark.image
def test_scanning_stores_embeddings(data_dirs, settings, fake_faces):
    put_scan(settings.SCANS_INBOX_DIR)
    pipeline.process_inbox()

    assert Face.objects.count() == 4
    assert not Face.objects.filter(embedding__isnull=True).exists()


@pytest.mark.image
def test_reprocessing_recomputes_kept_face_embeddings(data_dirs, settings, fake_faces):
    put_scan(settings.SCANS_INBOX_DIR)
    scan = pipeline.process_inbox()[0]
    face = Face.objects.first()
    Face.objects.filter(pk=face.pk).update(source=Face.Source.MANUAL, embedding=b"\0" * 512)

    pipeline.reprocess(scan)

    face.refresh_from_db()
    assert face.embedding != b"\0" * 512
    assert not Face.objects.filter(embedding__isnull=True).exists()


def test_faces_without_landmarks_are_backfilled(photo):
    """Faces embedded before landmarks existed get them on the next worker run."""
    Face.objects.filter(photo=photo).update(embedding=b"\0" * 512, landmarks=None)
    assert embeddings.compute_missing() == 2
    # No real face in the synthetic photo: points not found, never retried.
    assert list(Face.objects.values_list("landmarks", "sharpness")) == [([], None), ([], None)]
    assert embeddings.compute_missing() == 0


class _FakeDetector:
    """YuNet stand-in: one face covering the target, with known points (crop pixels)."""

    def __init__(self, row):
        self.row = row

    def setInputSize(self, size):  # noqa: N802 (OpenCV API)
        pass

    def detect(self, image):
        return 1, np.array([self.row], np.float32)


def test_landmarks_are_stored_in_photo_coordinates(photo, monkeypatch):
    face = photo.faces.get(x=100)  # box (100, 100, 80, 100) in an 800x600 photo
    # Crop with 50 % margin: (50, 50)–(230, 250) → 180x200, scaled to 320 px high (x1.6).
    scale = 1.6
    box = [(100 - 50) * scale, (100 - 50) * scale, 80 * scale, 100 * scale]
    points = [(130, 150), (170, 150), (150, 175), (135, 195), (165, 195)]
    crop_points = [((px - 50) * scale, (py - 50) * scale) for px, py in points]
    row = [*box, *[c for point in crop_points for c in point], 0.99]
    monkeypatch.setattr(faces, "_detector", lambda *args: _FakeDetector(row))

    assert embeddings.embed_faces(np.full((600, 800, 3), 128, np.uint8), [face]) == 1
    face.refresh_from_db()
    assert np.allclose(face.landmarks, points, atol=0.2)
    assert face.sharpness is not None and face.embedding


def test_rotating_a_photo_invalidates_landmarks(photo):
    from scanner.services import rotation

    Face.objects.filter(photo=photo).update(landmarks=[[1, 2]] * 5, sharpness=3.0)
    photo.pending_rotation = 90
    photo.save(update_fields=["pending_rotation"])
    rotation.apply_pending_rotations()
    assert not Face.objects.filter(photo=photo, landmarks__isnull=False).exists()
