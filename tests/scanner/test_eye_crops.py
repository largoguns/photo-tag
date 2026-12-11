"""Eye strips of the eye games (docs/spec/quiz-eyes.md, 1), on synthetic faces with the
mesh simulated (the real model is not needed to check the geometry and the rules)."""

import datetime
import math

import cv2
import numpy as np
import pytest

from catalog.models import EyeCrop, Face, Person, Photo, PhotoVariant, Scan
from scanner.services import eye_color, eye_crops, face_mesh, images

SKIN = (150, 170, 205)
IRIS = (40, 75, 120)
SIZE = (1200, 1600)  # height, width
LEFT, RIGHT = (700.0, 500.0), (900.0, 500.0)
IRIS_R = 20.0


def _rotate(points, angle, center):
    radians = math.radians(angle)
    rotation = np.array(
        [[math.cos(radians), -math.sin(radians)], [math.sin(radians), math.cos(radians)]]
    )
    return (np.asarray(points, float) - center) @ rotation.T + center


def mesh(left=LEFT, right=RIGHT, iris=IRIS_R, opening=22.0, angle=0.0, scale=1.0):
    """478 points with the irises, the eyelids and the brows of a face looking ahead."""
    left, right = np.array(left) * scale, np.array(right) * scale
    iris, opening = iris * scale, opening * scale
    points = np.tile((left + right) / 2, (face_mesh.POINTS, 1))
    for (center_index, border), eye in zip(face_mesh.IRISES, (left, right), strict=True):
        points[center_index] = eye
        for index, (dx, dy) in zip(
            border, ((iris, 0), (0, -iris), (-iris, 0), (0, iris)), strict=True
        ):
            points[index] = eye + (dx, dy)
    for contour, eye in zip(face_mesh.EYE_CONTOURS, (left, right), strict=True):
        for k, index in enumerate(contour):
            theta = math.pi - k * math.pi / 8
            points[index] = eye + (45 * scale * math.cos(theta), -opening * math.sin(theta))
    for k, index in enumerate(eye_crops.BROWS):
        eye = left if k < 10 else right
        points[index] = eye + ((k % 10 - 4.5) * 10 * scale, -60 * scale)
    return _rotate(points, angle, (left + right) / 2)


def face_image(angle=0.0, scale=1.0, iris=IRIS, opening=22.0):
    height, width = SIZE
    image = np.full((height, width, 3), SKIN, np.uint8)
    for eye in (LEFT, RIGHT):
        center = (round(eye[0] * scale), round(eye[1] * scale))
        cv2.ellipse(
            image,
            center,
            (round(45 * scale), round(opening * scale)),
            0,
            0,
            360,
            (235, 235, 235),
            -1,
        )
        cv2.circle(image, center, round(IRIS_R * scale), iris, -1)
        cv2.circle(image, center, round(6 * scale), (15, 15, 15), -1)
        brow = (center[0], center[1] - round(60 * scale))
        cv2.line(
            image,
            (brow[0] - round(45 * scale), brow[1]),
            (brow[0] + round(45 * scale), brow[1]),
            (40, 50, 60),
            max(1, round(8 * scale)),
        )
    if angle:
        middle = ((LEFT[0] + RIGHT[0]) / 2 * scale, (LEFT[1] + RIGHT[1]) / 2 * scale)
        matrix = cv2.getRotationMatrix2D(middle, -angle, 1.0)
        image = cv2.warpAffine(image, matrix, (width, height), borderMode=cv2.BORDER_REPLICATE)
    return image


def box(scale=1.0, width=400):
    return eye_color.FaceBox(600 * scale, 380 * scale, width * scale, 400 * scale)


# --- Image rules ---------------------------------------------------------------------------


@pytest.mark.parametrize("angle", [0.0, 20.0, -12.0])
def test_strip_is_level_with_the_proportion_and_both_eyes(angle):
    strip = eye_crops.measure(face_image(angle), box(), mesh(angle=angle))
    assert strip.usable and strip.image.shape[1] == eye_crops.WIDTH
    (x0, y0), (x1, y1), _br, (x3, y3) = strip.box
    width, height = math.hypot(x1 - x0, y1 - y0), math.hypot(x3 - x0, y3 - y0)
    assert 2.8 - 0.01 <= width / height <= 3.4 + 0.01
    assert math.degrees(math.atan2(y1 - y0, x1 - x0)) == pytest.approx(angle, abs=0.5)
    # Both irises (the dark blobs) on the same row of the strip: turned to horizontal.
    grey = cv2.cvtColor(strip.image, cv2.COLOR_BGR2GRAY)
    rows = []
    for half in (grey[:, : eye_crops.WIDTH // 2], grey[:, eye_crops.WIDTH // 2 :]):
        ys, _xs = np.nonzero(half < 60)
        rows.append(ys.mean())
    assert abs(rows[0] - rows[1]) < 3


def test_strip_is_widened_to_the_proportion_inside_the_photo():
    # Brows far above: too tall, so it is widened by the sides.
    points = mesh()
    for index in eye_crops.BROWS:
        points[index][1] -= 120
    corners, width = eye_crops.strip_box(points)
    height = math.hypot(*(corners[3] - corners[0]))
    assert width / height == pytest.approx(2.8, abs=0.01)
    # Near the photo's edge it is moved inside, not cut.
    image = face_image()[:, 560:]
    shifted = mesh() - (560, 0)
    strip = eye_crops.measure(image, eye_color.FaceBox(40, 380, 400, 400), shifted)
    assert min(x for x, _y in strip.box) >= 0


def test_closed_eyes_sunglasses_small_and_profile_faces_are_not_usable():
    closed = eye_crops.measure(face_image(opening=4), box(), mesh(opening=4))
    assert closed.reason == eye_crops.CLOSED
    covered = eye_crops.measure(face_image(iris=(12, 12, 12)), box(), mesh())
    assert covered.reason == eye_crops.COVERED
    small = eye_crops.measure(face_image(scale=0.2), box(0.2), mesh(scale=0.2))
    assert small.reason == eye_crops.TOO_SMALL
    profile = eye_crops.measure(face_image(), box(width=800), mesh())
    assert profile.reason == eye_crops.PROFILE_REASON
    assert eye_crops.measure(face_image(), box(), None).reason == eye_crops.NO_MESH
    blurry = eye_crops.measure(face_image(), box(), mesh(), face_sharpness=10, blur_floor=50)
    assert blurry.reason == eye_crops.BLURRY


# --- Database ------------------------------------------------------------------------------


@pytest.fixture
def portrait(db, data_dirs, monkeypatch):
    """A stored photo of 1985 with one face of María (born 1978): 7 years old there."""
    monkeypatch.setattr(face_mesh, "points_for_face", lambda image, face_box: mesh())
    scan = Scan.objects.create(reviewed=True, sha256="e" * 64, file_name="eyes.jpg")
    images.save_photo(face_image(), "eyes_00.jpg")
    photo = Photo.objects.create(
        scan=scan,
        file_name="eyes_00.jpg",
        index=0,
        width=SIZE[1],
        height=SIZE[0],
        date_value=datetime.date(1985, 6, 1),
        date_precision=Photo.DatePrecision.EXACT,
    )
    maria = Person.objects.create(
        display_name="María", birth_date=datetime.date(1978, 1, 10), birth_precision="day"
    )
    Face.objects.create(
        photo=photo, x=600, y=380, w=400, h=400, person=maria, landmarks=[[700, 500], [900, 500]]
    )
    return photo


def test_strips_are_cut_once_with_the_age_and_saved(portrait):
    assert eye_crops.run() == (1, 1)
    crop = EyeCrop.objects.get()
    assert crop.usable and crop.age == 7 and crop.is_child and crop.version == eye_crops.VERSION
    assert eye_crops.strip_path(crop.image_key).exists()
    assert eye_crops.run() == (0, 0)  # nothing left to do


def test_the_strip_comes_from_a_restored_version_without_colour(portrait, monkeypatch):
    seen = []

    def points(image, face_box):
        seen.append(int(image[0, 0, 0]))
        return mesh()

    monkeypatch.setattr(face_mesh, "points_for_face", points)
    from catalog.services import variant_storage

    def variant(kind, engine, value):
        image = face_image()
        image[0, 0] = value
        ok, data = cv2.imencode(".png", image)
        key, _size = variant_storage.store(data.tobytes(), prefix="restored")
        PhotoVariant.objects.create(photo=portrait, kind=kind, engine=engine, image_key=key)

    variant(PhotoVariant.Kind.COLORIZED, "ai", 7)
    eye_crops.run()
    assert seen == [SKIN[0]]  # the original, never the coloured version
    variant(PhotoVariant.Kind.RESTORED, "ai", 3)
    eye_crops.run(redo_all=True)
    assert seen[-1] == 3


def test_a_new_person_follows_and_a_new_crop_cuts_it_again(portrait):
    eye_crops.run()
    crop = EyeCrop.objects.get()
    pablo = Person.objects.create(
        display_name="Pablo", birth_date=datetime.date(1950, 1, 1), birth_precision="year"
    )
    Face.objects.filter(pk=crop.face_id).update(person=pablo)
    eye_crops.sync_people()
    crop.refresh_from_db()
    assert crop.person == pablo and crop.age in (34, 35) and not crop.is_child
    old_key = crop.image_key
    Photo.objects.filter(pk=portrait.pk).update(image_version=1)
    assert eye_crops.run() == (1, 1)
    crop.refresh_from_db()
    assert crop.image_version == 1 and crop.image_key != old_key
    assert not eye_crops.strip_path(old_key).exists()


def test_pets_and_discarded_photos_are_left_out(portrait):
    face = Face.objects.get()
    Person.objects.filter(pk=face.person_id).update(is_pet=True)
    eye_crops.run()
    assert EyeCrop.objects.get().rejected_reason == eye_crops.PET
    EyeCrop.objects.all().delete()
    Person.objects.filter(pk=face.person_id).update(is_pet=False)
    Photo.objects.filter(pk=portrait.pk).update(discarded=True)
    eye_crops.run()
    assert EyeCrop.objects.get().rejected_reason == eye_crops.DISCARDED
    Photo.objects.filter(pk=portrait.pk).update(discarded=False)
    eye_crops.run()  # back in the catalogue: cut again
    assert EyeCrop.objects.get().usable
