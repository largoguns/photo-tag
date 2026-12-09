"""Then and now (docs/spec/then-and-now.md)."""

import io
import json
import shutil
import subprocess

import cv2
import numpy as np
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import translation
from PIL import Image

from accounts.models import AuditLog
from catalog.models import FileCleanup, Location, NowPhoto, Photo
from catalog.services import then_now
from catalog.services.names import name_key
from gamification.models import ScoreEvent
from scanner.services import images

pytestmark = pytest.mark.django_db
needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffprobe"), reason="ffmpeg not installed")


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


def scene(width=800, height=600, seed=3):
    """A textured «street»: many shapes and lines, with plenty of corners to match."""
    rng = np.random.default_rng(seed)
    image = np.full((height, width, 3), 200, np.uint8)
    for _ in range(140):
        x, y = int(rng.integers(0, width)), int(rng.integers(0, height))
        w, h = int(rng.integers(10, 80)), int(rng.integers(10, 80))
        color = [int(c) for c in rng.integers(0, 255, 3)]
        if rng.random() < 0.5:
            cv2.rectangle(image, (x, y), (x + w, y + h), color, -1)
        else:
            cv2.circle(image, (x, y), w // 2, color, 2)
    return image


def homography(width, height, angle=8, scale=1.25, shift=(40, -30)):
    centre = (width / 2, height / 2)
    affine = cv2.getRotationMatrix2D(centre, angle, scale)
    affine[:, 2] += shift
    return np.vstack([affine, [0, 0, 1]])


def sepia(image):
    grey = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    return cv2.merge([(grey * 0.7).astype(np.uint8), (grey * 0.85).astype(np.uint8), grey])


@pytest.fixture
def old(photo):
    """The old photo: a sepia, textured scene."""
    images.save_photo(sepia(scene()), photo.file_name)
    images.make_thumbnails(photo.file_name)
    return photo


def jpeg(image, exif=None):
    buffer = io.BytesIO()
    Image.fromarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB)).save(
        buffer, "JPEG", quality=92, exif=exif or Image.Exif()
    )
    return buffer.getvalue()


def gps_exif():
    exif = Image.Exif()
    exif[0x8769] = {36867: "2026:05:17 12:00:00"}
    exif[0x8825] = {1: "N", 2: (37.0, 23.0, 0.0), 3: "W", 4: (5.0, 59.0, 0.0)}
    return exif


def today_of(old_image, matrix):
    """The scene as seen today: in colour, from a slightly different spot."""
    inverse = np.linalg.inv(matrix)
    height, width = old_image.shape[:2]
    return cv2.warpPerspective(scene(), inverse, (width, height), borderValue=(90, 120, 90))


def upload(client, photo, data, name="hoy.jpg", content_type="image/jpeg"):
    return client.post(
        reverse("now_new", args=[photo.pk]),
        {"photo": SimpleUploadedFile(name, data, content_type=content_type)},
    )


# --- Receiving ------------------------------------------------------------------------


def test_the_photo_of_today_is_received_with_its_date_and_position(client, old, alice):
    client.force_login(alice)
    matrix = homography(800, 600)

    response = upload(client, old, jpeg(today_of(scene(), matrix), gps_exif()))

    now = NowPhoto.objects.get()
    assert response.status_code == 302 and response["Location"].endswith(f"?now={now.pk}")
    assert now.status == NowPhoto.Status.PROCESSING and now.author == alice
    assert then_now.incoming_path(now.incoming_name).exists()
    assert str(now.taken_at) == "2026-05-17"
    assert now.latitude == pytest.approx(37.3833, abs=1e-3)
    assert now.longitude == pytest.approx(-5.9833, abs=1e-3)
    assert AuditLog.objects.filter(action="now_photo.create").exists()


def test_limits_and_session(client, old, alice, settings):
    assert upload(client, old, b"x").status_code == 302  # to the login
    assert not NowPhoto.objects.exists()
    client.force_login(alice)
    upload(client, old, b"%PDF", name="x.pdf", content_type="application/pdf")
    settings.THEN_NOW_MAX_UPLOAD_MB = 0
    upload(client, old, jpeg(scene()))
    assert not NowPhoto.objects.exists()


# --- Alignment ------------------------------------------------------------------------


def test_automatic_alignment_recovers_the_homography():
    then_image = sepia(scene())
    matrix = homography(800, 600)
    now_image = today_of(then_image, matrix)

    found = then_now.find_alignment(then_image, now_image)

    assert found is not None
    corners = np.float32([[100, 100], [700, 100], [700, 500], [100, 500]]).reshape(-1, 1, 2)
    expected = cv2.perspectiveTransform(corners, matrix)
    got = cv2.perspectiveTransform(corners, found)
    assert np.abs(expected - got).max() < 4  # pixels


def test_unrelated_photos_are_not_aligned():
    assert then_now.find_alignment(scene(seed=1), scene(seed=2)) is None


def test_a_big_turn_is_not_the_same_spot():
    assert not then_now.reasonable(homography(800, 600, angle=45))
    assert not then_now.reasonable(homography(800, 600, scale=4))
    assert then_now.reasonable(homography(800, 600))


@pytest.mark.image
def test_the_worker_aligns_strips_the_exif_and_shares(client, old, alice):
    client.force_login(alice)
    upload(client, old, jpeg(today_of(scene(), homography(800, 600)), gps_exif()))
    now = NowPhoto.objects.get()
    incoming = then_now.incoming_path(now.incoming_name)

    assert then_now.process_pending() == 1

    now.refresh_from_db()
    assert now.status == NowPhoto.Status.READY and now.alignment == NowPhoto.Alignment.AUTO
    assert not incoming.exists()
    aligned = cv2.imread(str(then_now.path(now.aligned_key)))
    assert aligned.shape[:2] == (old.height, old.width)
    with Image.open(then_now.path(now.original_key)) as stored:
        assert not stored.getexif()  # no date, no GPS
    assert then_now.path(now.share_key).exists()
    assert ScoreEvent.objects.filter(user=alice, reason="then_now").exists()


@pytest.mark.image
def test_without_alignment_it_is_ready_scaled_and_centred(client, old, alice):
    client.force_login(alice)
    upload(client, old, jpeg(scene(seed=9)))

    then_now.process_pending()

    now = NowPhoto.objects.get()
    assert now.status == NowPhoto.Status.READY and now.alignment == NowPhoto.Alignment.NONE
    assert not ScoreEvent.objects.filter(reason="then_now").exists()  # not aligned: no points
    content = client.get(reverse("now_view", args=[old.pk])).content.decode()
    assert "No se ha podido alinear automáticamente" in content


@pytest.mark.image
def test_manual_alignment_with_four_points(client, old, alice):
    client.force_login(alice)
    upload(client, old, jpeg(scene(seed=9)))
    then_now.process_pending()
    now = NowPhoto.objects.get()
    then_points = [[100, 100], [700, 100], [700, 500], [100, 500]]
    now_points = [[120, 90], [690, 120], [680, 520], [110, 480]]
    data = {}
    for i in range(4):
        data[f"t{i}x"], data[f"t{i}y"] = then_points[i]
        data[f"n{i}x"], data[f"n{i}y"] = now_points[i]

    client.post(reverse("now_align", args=[now.pk]), data)
    assert then_now.process_pending() == 1

    now.refresh_from_db()
    assert now.alignment == NowPhoto.Alignment.MANUAL and now.manual_points is None
    matrix = np.array(now.homography)
    mapped = cv2.perspectiveTransform(np.float32(now_points).reshape(-1, 1, 2), matrix)
    assert np.abs(mapped.reshape(-1, 2) - np.float32(then_points)).max() < 0.5
    assert AuditLog.objects.filter(action="now_photo.align").exists()


@needs_ffmpeg
@pytest.mark.image
def test_the_short_video_to_share(client, old, alice):
    client.force_login(alice)
    upload(client, old, jpeg(today_of(scene(), homography(800, 600))))
    then_now.process_pending()
    now = NowPhoto.objects.get()

    probe = json.loads(
        subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_format",
                "-of",
                "json",
                str(then_now.path(now.video_key)),
            ],
            capture_output=True,
            check=True,
            text=True,
        ).stdout
    )
    assert 6 <= float(probe["format"]["duration"]) <= 8


# --- Viewing, map, gallery and deleting ------------------------------------------------


@pytest.fixture
def ready_now(client, old, alice):
    Photo.objects.filter(pk=old.pk).update(date_value="1979-01-01", date_precision="year")
    client.force_login(alice)
    upload(client, old, jpeg(today_of(scene(), homography(800, 600)), gps_exif()))
    then_now.process_pending()
    return NowPhoto.objects.get()


def test_the_comparator(client, ready_now, alice):
    content = client.get(reverse("now_view", args=[ready_now.photo_id])).content.decode()

    assert "data-comparator" in content and 'value="fade"' in content and 'value="side"' in content
    assert "Antes · 1979" in content and "Ahora · 2026" in content
    assert reverse("now_image", args=[ready_now.pk, "aligned", "1600"]) in content
    photo_page = client.get(reverse("photo_detail", args=[ready_now.photo_id])).content.decode()
    assert reverse("now_view", args=[ready_now.photo_id]) in photo_page


def test_files_need_a_session(client, ready_now):
    url = reverse("now_image", args=[ready_now.pk, "aligned", "full"])
    client.logout()
    assert client.get(url).status_code == 302


def test_gallery_home_and_map(client, ready_now, admin_user):
    photo = ready_now.photo
    home = Location.objects.create(name="Plaza", name_key=name_key("Plaza"))
    Photo.objects.filter(pk=photo.pk).update(location=home)

    response = client.get(reverse("gallery"), {"then_now": "1"})
    assert [pk for block in response.context["blocks"] for pk in block.ids] == [photo.pk]
    assert "Antes y ahora" in client.get(reverse("home")).content.decode()
    # The place has no position: an administrator can use the GPS of today's photo.
    client.force_login(admin_user)
    page = client.get(reverse("now_view", args=[photo.pk])).content.decode()
    assert "Usar esta posición para situar «Plaza»" in page
    client.post(reverse("now_locate", args=[ready_now.pk]))
    home.refresh_from_db()
    assert home.latitude == pytest.approx(37.3833, abs=1e-3)
    from catalog.services import geo

    (place,) = geo.map_locations()
    assert place["now"]["url"] == reverse("now_view", args=[photo.pk])


def test_only_the_author_or_an_administrator_deletes(client, ready_now, bob, admin_user):
    client.force_login(bob)
    assert client.post(reverse("now_delete", args=[ready_now.pk])).status_code == 403
    client.force_login(admin_user)
    client.post(reverse("now_delete", args=[ready_now.pk]))

    assert not NowPhoto.objects.exists()
    assert FileCleanup.objects.filter(kind=FileCleanup.Kind.NOW).count() >= 3
    assert not ScoreEvent.objects.filter(reason="then_now").exists()
    assert AuditLog.objects.filter(action="now_photo.delete").exists()


def test_the_ghost_edges(client, old, alice):
    client.force_login(alice)
    response = client.get(reverse("now_ghost", args=[old.pk]))
    assert response.status_code == 200 and response["Content-Type"] == "image/png"
    page = client.get(reverse("now_new", args=[old.pk])).content.decode()
    assert "data-now-camera" in page and 'capture="environment"' in page
