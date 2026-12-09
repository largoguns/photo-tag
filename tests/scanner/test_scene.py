import cv2
import numpy as np
import pytest
from django.core.management import call_command

from catalog.models import Face, Photo, Scan, Upload
from scanner.services import pipeline, recrop, rotation, scene
from tests.scanner.test_pipeline import put_scan
from tests.scanner.test_recrop import ONE_PHOTO

pytestmark = pytest.mark.django_db


def picture(seed, size=(300, 400)):
    """A smooth random 'scene': blurred blobs, more photo-like than plain noise."""
    rng = np.random.default_rng(seed)
    small = rng.integers(0, 255, (6, 8, 3), dtype=np.uint8)
    return cv2.resize(small, (size[1], size[0]), interpolation=cv2.INTER_CUBIC)


def test_scene_embedding_is_normalized_1280_vector():
    vector = scene.compute_scene_embedding(picture(0))

    assert vector.shape == (scene.SCENE_DIM,)
    assert np.linalg.norm(vector) == pytest.approx(1, abs=1e-4)


def test_scene_embedding_roundtrip_bytes_as_float16():
    vector = np.linspace(0, 1, scene.SCENE_DIM, dtype=np.float32)
    data = scene.to_bytes(vector)
    assert len(data) == scene.SCENE_DIM * 2
    assert np.allclose(scene.from_bytes(data), vector, atol=1e-3)


def test_same_picture_resized_is_closer_than_another_picture():
    image = picture(1)
    same = scene.compute_scene_embedding(cv2.resize(image, (200, 150)))
    other = scene.compute_scene_embedding(picture(2))
    reference = scene.compute_scene_embedding(image)

    assert reference @ same > reference @ other
    assert reference @ same > 0.9


def make_photo(width=800, height=600, single=False, scan_size=(2480, 3508)):
    scan = Scan.objects.create(
        reviewed=True,
        sha256=f"{Scan.objects.count():064d}",
        file_name="scan.png",
        width=scan_size[0],
        height=scan_size[1],
    )
    if single:
        Upload.objects.create(
            original_name="x.jpg",
            stored_name="x.jpg",
            kind=Upload.Kind.SINGLE,
            sha256=scan.sha256,
            size=1,
            scan=scan,
        )
    return Photo.objects.create(scan=scan, file_name="p.jpg", index=0, width=width, height=height)


def test_print_features_tell_black_and_white_from_colour():
    photo = make_photo()
    colour = picture(3)
    grey = cv2.cvtColor(cv2.cvtColor(colour, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)

    assert scene.compute_print_features(grey, photo)["colorfulness"] < 1
    assert scene.compute_print_features(colour, photo)["colorfulness"] > 20


def test_print_features_see_a_sepia_tone_and_a_white_border():
    photo = make_photo()
    sepia = np.zeros((300, 400, 3), np.uint8)
    sepia[:] = (90, 140, 190)  # BGR: warm brown
    framed = sepia.copy()
    framed[:20], framed[-20:], framed[:, :20], framed[:, -20:] = 250, 250, 250, 250

    plain = scene.compute_print_features(sepia, photo)
    assert plain["b"] > 15  # yellow-brown
    assert plain["border"] == 0
    assert scene.compute_print_features(framed, photo)["border"] > 0.9


def test_print_size_comes_from_the_a4_scan_and_is_left_out_for_single_photos():
    # 300 dpi A4 is 3508 px tall: 1181 px is 10 cm.
    features = scene.compute_print_features(picture(4), make_photo(width=1181, height=827))
    assert features["size_cm"] == pytest.approx(10, abs=0.05)
    assert features["aspect"] == pytest.approx(1181 / 827, abs=1e-3)

    single = scene.compute_print_features(picture(4), make_photo(single=True))
    assert "size_cm" not in single


def test_compute_missing_reads_the_thumbnail(photo):
    assert scene.compute_missing() == 1

    photo = Photo.objects.only("scene_embedding", "print_features").get(pk=photo.pk)
    assert len(photo.scene_embedding) == scene.SCENE_DIM * 2
    assert photo.print_features["colorfulness"] == pytest.approx(0, abs=1)
    assert scene.compute_missing() == 0


def test_photos_waiting_for_a_rotation_or_crop_are_not_fingerprinted_yet(photo):
    Photo.objects.filter(pk=photo.pk).update(pending_rotation=90)
    assert scene.compute_missing() == 0


def test_the_default_manager_does_not_load_the_fingerprint(photo):
    scene.compute_missing()
    loaded = Photo.objects.get(pk=photo.pk)
    assert "scene_embedding" in loaded.get_deferred_fields()


@pytest.fixture
def fake_faces(monkeypatch):
    from scanner.services import faces

    monkeypatch.setattr(faces, "detect_faces", lambda image, model, threshold: [])


def test_scanning_fingerprints_every_photo(data_dirs, settings, fake_faces):
    put_scan(settings.SCANS_INBOX_DIR)
    pipeline.process_inbox()

    assert Photo.objects.count() == 4
    assert not Photo.objects.filter(scene_embedding__isnull=True).exists()
    assert not Photo.objects.filter(print_features__isnull=True).exists()


def test_rotating_clears_the_fingerprint_for_the_worker(data_dirs, settings, fake_faces):
    put_scan(settings.SCANS_INBOX_DIR, specs=ONE_PHOTO)
    (scan,) = pipeline.process_inbox()
    photo = scan.photos.get()
    rotation.request_rotation(None, photo)

    rotation.apply_pending_rotations()

    assert Photo.objects.filter(pk=photo.pk, scene_embedding__isnull=True).exists()
    assert scene.compute_missing() == 1


def test_recropping_recomputes_the_fingerprint(data_dirs, settings, fake_faces, admin_user):
    put_scan(settings.SCANS_INBOX_DIR, specs=ONE_PHOTO)
    (scan,) = pipeline.process_inbox()
    photo = scan.photos.get()
    before = Photo.objects.values_list("print_features", flat=True).get(pk=photo.pk)
    recrop.request_crop(
        admin_user, photo, (60, 0, photo.width - 60, photo.height), photo.crop_rect["angle"]
    )

    assert recrop.apply_pending_crops() == 1

    after = Photo.objects.values_list("print_features", flat=True).get(pk=photo.pk)
    assert after and after["aspect"] != before["aspect"]


def test_compute_embeddings_command_also_fingerprints_photos(photo):
    Face.objects.update(embedding=b"\0" * 512)
    call_command("compute_embeddings", "--all")
    assert not Photo.objects.filter(scene_embedding__isnull=True).exists()


def test_sharpness_is_stored_and_comparable_at_any_size(photo):
    assert scene.compute_missing() == 1
    assert Photo.objects.get(pk=photo.pk).sharpness is not None

    rng = np.random.default_rng(1)
    detailed = rng.integers(0, 255, (300, 400, 3), dtype=np.uint8)
    blurred = cv2.GaussianBlur(detailed, (0, 0), 3)
    assert scene.compute_sharpness(detailed) > 10 * scene.compute_sharpness(blurred)
    big = cv2.resize(detailed, (1600, 1200), interpolation=cv2.INTER_NEAREST)
    assert scene.compute_sharpness(big) == pytest.approx(scene.compute_sharpness(detailed), rel=0.5)


def test_photos_without_sharpness_are_backfilled(photo):
    scene.compute_missing()
    Photo.objects.filter(pk=photo.pk).update(sharpness=None)
    assert scene.compute_missing() == 1
    assert Photo.objects.get(pk=photo.pk).sharpness is not None


def test_rotating_clears_the_sharpness(data_dirs, settings, fake_faces):
    put_scan(settings.SCANS_INBOX_DIR, specs=ONE_PHOTO)
    (scan,) = pipeline.process_inbox()
    photo = scan.photos.get()
    assert Photo.objects.get(pk=photo.pk).sharpness is not None
    rotation.request_rotation(None, photo)
    rotation.apply_pending_rotations()
    assert Photo.objects.get(pk=photo.pk).sharpness is None


def test_wrong_scene_embeddings_are_forgotten_by_the_migration(photo):
    """OpenCV 5 stored 1000 class scores instead of the 1280-value descriptor."""
    import importlib

    from django.apps import apps

    migration = importlib.import_module("catalog.migrations.0043_recompute_scene_embeddings")
    other = Photo.objects.create(
        scan=photo.scan, file_name=photo.file_name, index=1, width=800, height=600
    )
    good = scene.to_bytes(np.ones(scene.SCENE_DIM, np.float32))
    Photo.objects.filter(pk=photo.pk).update(scene_embedding=good)
    Photo.objects.filter(pk=other.pk).update(scene_embedding=scene.to_bytes(np.ones(1000)))

    migration.forget_wrong_embeddings(apps, None)

    kept = dict(Photo.objects.values_list("pk", "scene_embedding"))
    assert bytes(kept[photo.pk]) == good and kept[other.pk] is None


def test_another_layer_is_never_stored(monkeypatch):
    class Classes:  # what OpenCV 5's new engine returns for any layer
        def setInput(self, tensor):
            pass

        def forward(self, layer):
            return np.ones((1, 1000, 1, 1), np.float32)

    monkeypatch.setattr(scene, "_network", lambda path: (Classes(), scene.SCENE_LAYER))
    with pytest.raises(ValueError):
        scene.compute_scene_embedding(picture(0))
