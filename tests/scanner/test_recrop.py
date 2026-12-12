"""Manual crop adjustment: geometry, worker application, reprocessing and views."""

import re

import cv2
import numpy as np
import pytest
from django.urls import reverse

from catalog.models import Face, Person, Photo, Scan
from scanner.services import images, pipeline, recrop, rotation
from tests.scanner.test_pipeline import put_scan

ONE_PHOTO = [((620, 870), (600, 400), 0)]


def fake_photo(rotation=0, angle=4.0, inset=4, scan_size=(2000, 2000)):
    """An unsaved photo cut from a known rectangle (no files, no database)."""
    w, h = 600.0, 400.0
    width, height = int(w - 2 * inset), int(h - 2 * inset)
    if rotation % 180:
        width, height = height, width
    scan = Scan(width=scan_size[0], height=scan_size[1])
    return Photo(
        scan=scan,
        width=width,
        height=height,
        rotation=rotation,
        crop_rect={"cx": 1000.0, "cy": 900.0, "w": w, "h": h, "angle": angle},
    )


# --- Geometry -------------------------------------------------------------------------


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_unchanged_box_gives_the_same_rectangle(turn):
    photo = fake_photo(rotation=turn)
    rect = recrop.new_rect(photo, (0, 0, photo.width, photo.height), photo.crop_rect["angle"])
    assert rect == pytest.approx(photo.crop_rect, abs=0.11)


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
@pytest.mark.parametrize("angle", [4.0, -3.5])
def test_box_corners_become_the_corners_of_the_new_photo(turn, angle):
    # What the editor shows at a corner of the box is what the worker puts at that corner.
    photo = fake_photo(rotation=turn)
    box = (-30, 12, photo.width + 25, photo.height - 40)
    rect = recrop.new_rect(photo, box, angle)
    margin = recrop.inset(photo)
    for (x, y), expected in [
        ((box[0], box[1]), (0, 0)),
        ((box[2], box[3]), (box[2] - box[0], box[3] - box[1])),
    ]:
        scan_point = recrop.view_to_scan(photo, x, y, angle)
        assert recrop.scan_to_view(rect, margin, turn, *scan_point) == pytest.approx(
            expected, abs=0.2
        )


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_cut_matches_the_view_mapping(turn):
    # Pixel content: the new photo shows, at each point, the scan point the editor drew.
    rng = np.random.default_rng(1)
    scan_image = cv2.GaussianBlur(rng.integers(0, 255, (1800, 2000, 3), dtype=np.uint8), (0, 0), 12)
    photo = fake_photo(rotation=turn, angle=5.0)
    rect = recrop.new_rect(photo, (0, 0, photo.width, photo.height), 5.0)
    image = recrop.cut(scan_image, rect, recrop.inset(photo), turn)
    assert image.shape[1] == pytest.approx(photo.width, abs=1)
    assert image.shape[0] == pytest.approx(photo.height, abs=1)
    for x, y in [(50, 60), (photo.width - 80, 40), (photo.width // 2, photo.height - 70)]:
        sx, sy = recrop.view_to_scan(photo, x, y)
        expected = scan_image[round(sy), round(sx)].astype(int)
        assert np.abs(image[y, x].astype(int) - expected).max() <= 6


def test_a_box_flush_with_the_scan_edge_is_accepted():
    # Regression: the trimmed inset may fall outside the scan; only what is shown counts.
    photo = fake_photo(angle=0.0)
    left_edge_on_scan = photo.crop_rect["cx"] - photo.crop_rect["w"] / 2 + recrop.inset(photo)
    photo.crop_rect["cx"] -= left_edge_on_scan  # the photo touches the left of the scan
    rect = recrop.new_rect(photo, (0, 0, photo.width, photo.height), 0.0)
    assert rect["cx"] - rect["w"] / 2 < 0  # the inset sticks out, and that is fine


def test_limits_are_enforced():
    photo = fake_photo()
    current = photo.crop_rect["angle"]
    with pytest.raises(recrop.CropError):
        recrop.new_rect(photo, (0, 0, 30, 30), current)  # too small
    with pytest.raises(recrop.CropError):
        recrop.new_rect(photo, (0, 0, photo.width, photo.height), current + 11)  # too rotated
    with pytest.raises(recrop.CropError):
        recrop.new_rect(photo, (-900, 0, photo.width, photo.height), current)  # off the scan


# --- Worker ---------------------------------------------------------------------------


@pytest.fixture
def scanned(db, data_dirs, settings):
    put_scan(settings.SCANS_INBOX_DIR, specs=ONE_PHOTO)
    (scan,) = pipeline.process_inbox()
    return scan.photos.get()


def test_processing_leaves_a_preview_and_the_scan_size(scanned):
    scan = scanned.scan
    assert (scan.width, scan.height) == (1240, 1754)
    assert images.preview_path(scan.sha256).exists()
    assert recrop.editor_ready(scanned)


def test_previews_are_made_for_older_scans(scanned):
    Scan.objects.filter(pk=scanned.scan_id).update(width=None, height=None)
    images.preview_path(scanned.scan.sha256).unlink()
    orphan = Scan.objects.create(reviewed=True, sha256="f" * 64, file_name="gone.png")

    assert recrop.make_missing_previews() == 1

    scanned.scan.refresh_from_db()
    orphan.refresh_from_db()
    assert scanned.scan.width == 1240 and images.preview_path(scanned.scan.sha256).exists()
    assert orphan.width == 0  # original missing: not retried forever


def test_applying_a_crop_moves_faces_and_refreshes_the_photo(scanned, admin_user):
    maria = Person.objects.create(display_name="María")
    named = Face.objects.create(photo=scanned, x=200, y=100, w=60, h=60, person=maria)
    Face.objects.create(photo=scanned, x=400, y=150, w=50, h=50)  # automatic, untouched
    width, height = scanned.width, scanned.height
    version = scanned.image_version

    # Trim 30 px on the left and recover 40 px of the lid on the right.
    recrop.request_crop(
        admin_user, scanned, (30, 0, width + 40, height), scanned.crop_rect["angle"]
    )
    assert recrop.apply_pending_crops() == 1

    scanned.refresh_from_db()
    assert scanned.width == pytest.approx(width + 10, abs=2)
    assert scanned.height == pytest.approx(height, abs=2)
    assert scanned.crop_manual and scanned.pending_crop is None
    assert scanned.image_version == version + 1 and scanned.catalog_changed_at
    named.refresh_from_db()
    assert named.x == pytest.approx(170, abs=2) and named.y == pytest.approx(100, abs=2)
    assert named.embedding is not None  # recomputed on the new crop
    assert not scanned.faces.filter(person__isnull=True, source=Face.Source.AUTO).exists()
    image = cv2.imread(str(images.photo_path(scanned.file_name)))
    assert image.shape[1] == scanned.width
    assert image[:, -20:].mean() > 240  # the recovered strip is the white lid


def test_a_failing_crop_is_not_retried_forever(scanned, admin_user, settings):
    recrop.request_crop(
        admin_user, scanned, (0, 0, scanned.width, scanned.height), scanned.crop_rect["angle"]
    )
    (settings.SCANS_PROCESSED_DIR / scanned.scan.file_name).unlink()
    assert recrop.apply_pending_crops() == 0
    scanned.refresh_from_db()
    assert scanned.pending_crop is None and not scanned.crop_manual


def test_reprocessing_keeps_a_manual_crop(scanned, admin_user):
    recrop.request_crop(admin_user, scanned, (30, 20, scanned.width - 30, scanned.height - 20), 2.0)
    recrop.apply_pending_crops()
    scanned.refresh_from_db()
    rect, size = dict(scanned.crop_rect), (scanned.width, scanned.height)

    pipeline.reprocess(scanned.scan)

    (photo,) = scanned.scan.photos.all()
    assert photo.pk == scanned.pk and photo.crop_manual
    assert photo.crop_rect == rect
    assert (photo.width, photo.height) == pytest.approx(size, abs=1)


def test_rotation_bumps_the_image_version(scanned, admin_user):
    rotation.request_rotation(admin_user, scanned)
    rotation.apply_pending_rotations()
    scanned.refresh_from_db()
    assert scanned.image_version == 1


# --- Views ----------------------------------------------------------------------------


def test_crop_editor_is_for_admins_only(client, scanned, alice):
    client.force_login(alice)
    assert client.get(reverse("crop_photo", args=[scanned.pk])).status_code == 403
    assert client.post(reverse("crop_photo", args=[scanned.pk]), {}).status_code == 403
    assert client.get(reverse("scan_preview", args=[scanned.scan_id])).status_code == 403
    content = client.get(reverse("photo_detail", args=[scanned.pk])).content.decode()
    assert reverse("crop_photo", args=[scanned.pk]) not in content


def test_admin_opens_the_editor_and_saves_a_crop(client, scanned, admin_user):
    client.force_login(admin_user)
    content = client.get(reverse("photo_detail", args=[scanned.pk]), {"edit": "1"}).content.decode()
    assert reverse("crop_photo", args=[scanned.pk]) in content

    content = client.get(reverse("crop_photo", args=[scanned.pk])).content.decode()
    assert "data-crop-editor" in content and 'id="crop-data"' in content
    assert 'min="-10.0" max="10.0"' in content  # not "10,0": the Spanish locale breaks it
    assert client.get(reverse("scan_preview", args=[scanned.scan_id])).status_code == 200

    response = client.post(
        reverse("crop_photo", args=[scanned.pk]),
        {"x0": "10", "y0": "10", "x1": scanned.width - 10, "y1": scanned.height - 10, "angle": "1"},
    )
    assert response.status_code == 302
    scanned.refresh_from_db()
    assert scanned.pending_crop["angle"] == 1.0
    content = client.get(reverse("photo_detail", args=[scanned.pk]), {"edit": "1"}).content.decode()
    assert "Aplicando el recorte" in content and 'hx-trigger="every 3s"' in content


def test_invalid_crop_is_refused(client, scanned, admin_user):
    client.force_login(admin_user)
    response = client.post(
        reverse("crop_photo", args=[scanned.pk]),
        {"x0": "-5000", "y0": "0", "x1": "100", "y1": "100", "angle": "0"},
    )
    assert response.status_code == 400 and "se sale del escaneo" in response.content.decode()
    scanned.refresh_from_db()
    assert scanned.pending_crop is None


def test_editor_waits_for_the_preview(client, scanned, admin_user):
    images.preview_path(scanned.scan.sha256).unlink()
    client.force_login(admin_user)
    content = client.get(reverse("crop_photo", args=[scanned.pk])).content.decode()
    assert "data-crop-editor" not in content and "Vuelve a intentarlo en un minuto" in content


def test_single_upload_can_be_cropped_inwards_and_straightened(
    db, data_dirs, settings, alice, admin_user
):
    # A phone photo of a paper print: trim the table around it and level it.
    from catalog.models import Upload
    from scanner.services.uploads import save_upload
    from tests.scanner.test_uploads import image_file, settle_inbox

    save_upload(alice, image_file(size=(1200, 900)), Upload.Kind.SINGLE)
    settle_inbox(settings)
    pipeline.process_inbox()
    photo = Photo.objects.get()
    assert recrop.editor_ready(photo) and recrop.inset(photo) == 0

    with pytest.raises(recrop.CropError):  # nothing to recover beyond the picture itself
        recrop.new_rect(photo, (-20, 0, photo.width, photo.height), 0)
    recrop.request_crop(admin_user, photo, (100, 80, 1100, 820), 3.0)
    assert recrop.apply_pending_crops() == 1

    photo.refresh_from_db()
    assert (photo.width, photo.height) == pytest.approx((1000, 740), abs=2)
    assert photo.crop_manual and photo.crop_rect["angle"] == 3.0


# --- Perspective (four corners) -------------------------------------------------------


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_corner_order_follows_the_turn(turn):
    points = [[0, 0], [10, 0], [10, 10], [0, 10]]
    photo_order = recrop.view_order_to_photo(points, turn)
    assert recrop.photo_order_to_view(photo_order, turn) == points
    if turn == 90:  # what is seen top-left is the unturned photo's top-right
        assert photo_order[0] == [10, 0]


@pytest.mark.parametrize(
    "points",
    [
        [[100, 100], [900, 100], [500, 300], [900, 900]],  # crossed / concave
        [[100, 100], [100, 900], [900, 900], [900, 100]],  # anticlockwise
        [[100, 100], [130, 100], [130, 130], [100, 130]],  # too small
        [[-500, 100], [900, 100], [900, 900], [100, 900]],  # off the picture
    ],
)
def test_invalid_quads_are_refused(points):
    with pytest.raises(recrop.CropError):
        recrop.new_quad(fake_photo(angle=0.0), points)


def phone_upload(alice, settings):
    """A single upload: a phone photo of a print on a table."""
    from catalog.models import Upload
    from scanner.services.uploads import save_upload
    from tests.scanner.test_perspective import CORNERS, phone_photo

    image = phone_photo()
    ok, data = cv2.imencode(".png", image)
    from django.core.files.uploadedfile import SimpleUploadedFile

    save_upload(alice, SimpleUploadedFile("movil.png", data.tobytes()), Upload.Kind.SINGLE)
    from tests.scanner.test_uploads import settle_inbox

    settle_inbox(settings)
    pipeline.process_inbox()
    return Photo.objects.get(), image, CORNERS


@pytest.mark.image
def test_perspective_crop_flattens_the_print(db, data_dirs, settings, alice, admin_user):
    photo, original, corners = phone_upload(alice, settings)
    maria = Person.objects.create(display_name="María")
    # A named face in the middle of the print, in the uncropped photo.
    named = Face.objects.create(photo=photo, x=780, y=560, w=60, h=60, person=maria)

    recrop.request_quad(admin_user, photo, corners)
    assert recrop.apply_pending_crops() == 1

    photo.refresh_from_db()
    assert photo.crop_quad and photo.crop_manual
    assert (photo.width, photo.height) == pytest.approx((1113, 822), abs=3)
    flat = cv2.imread(str(images.photo_path(photo.file_name)))
    # The cream border now runs along the edges: the print has been flattened.
    assert flat[5:20, 100:-100].mean() > 200 and flat[-20:-5, 100:-100].mean() > 200
    named.refresh_from_db()
    # The face moved with the print: its centre maps through the same homography.
    quad, size = recrop.photo_geometry(photo)
    sx, sy = recrop.to_scan(quad, size, 0, named.x + named.w / 2, named.y + named.h / 2)
    assert (sx, sy) == pytest.approx((810, 590), abs=12)


@pytest.mark.image
def test_reprocessing_keeps_a_perspective_crop(db, data_dirs, settings, alice, admin_user):
    photo, _original, corners = phone_upload(alice, settings)
    recrop.request_quad(admin_user, photo, corners)
    recrop.apply_pending_crops()
    photo.refresh_from_db()
    quad, size = photo.crop_quad, (photo.width, photo.height)

    pipeline.reprocess(photo.scan)

    photo.refresh_from_db()
    assert photo.crop_quad == quad
    assert (photo.width, photo.height) == pytest.approx(size, abs=1)


@pytest.mark.image
def test_a_rectangle_after_a_perspective_clears_it(db, data_dirs, settings, alice, admin_user):
    photo, _original, corners = phone_upload(alice, settings)
    recrop.request_quad(admin_user, photo, corners)
    recrop.apply_pending_crops()
    photo.refresh_from_db()
    recrop._queue(admin_user, photo, {**photo.crop_rect})
    recrop.apply_pending_crops()
    photo.refresh_from_db()
    assert photo.crop_quad is None


def test_editor_suggests_the_corners_of_a_phone_photo(
    client, db, data_dirs, settings, alice, admin_user
):
    import json

    photo, _original, corners = phone_upload(alice, settings)
    client.force_login(admin_user)
    content = client.get(reverse("crop_photo", args=[photo.pk])).content.decode()
    data = json.loads(
        content.split('id="crop-data" type="application/json">')[1].split("</script>")[0]
    )
    for (x, y), (ex, ey) in zip(data["quad"], corners, strict=True):
        assert abs(x - ex) < 40 and abs(y - ey) < 40

    detected = client.get(reverse("crop_detect", args=[photo.pk])).json()["quad"]
    assert detected and abs(detected[0][0] - corners[0][0]) < 40

    response = client.post(
        reverse("crop_photo", args=[photo.pk]),
        {
            "mode": "quad",
            **{f"q{i}{a}": v for i, p in enumerate(corners) for a, v in zip("xy", p, strict=True)},
        },
    )
    assert response.status_code == 302
    photo.refresh_from_db()
    assert photo.pending_crop["quad"][0] == [310.0, 180.0]


def test_crop_detect_is_for_admins_only(client, scanned, alice):
    client.force_login(alice)
    assert client.get(reverse("crop_detect", args=[scanned.pk])).status_code == 403


def test_editor_opens_in_perspective_mode_for_a_perspective_crop(client, scanned, admin_user):
    Photo.objects.filter(pk=scanned.pk).update(
        crop_quad=[[300, 600], [930, 600], [930, 1060], [300, 1060]], crop_manual=True
    )
    client.force_login(admin_user)
    content = client.get(reverse("crop_photo", args=[scanned.pk])).content.decode()
    assert 'data-mode="quad"' in content
    assert re.search(r'value="box" data-crop-mode\s+disabled', content)


# --- Crops over other photos of the scan ----------------------------------------------

# One print the detection split in two: two halves with a white strip between them.
SPLIT_PHOTO = [((440, 870), (360, 500), 0), ((840, 870), (360, 500), 0)]


@pytest.fixture
def halves(db, data_dirs, settings):
    put_scan(settings.SCANS_INBOX_DIR, specs=SPLIT_PHOTO)
    (scan,) = pipeline.process_inbox()
    left, right = sorted(scan.photos.all(), key=lambda p: p.crop_rect["cx"])
    return left, right


def box_reaching(photo, other, share=1.0):
    """View box of `photo` widened to the right over `share` of the width of `other`."""
    rect, margin = photo.crop_rect, recrop.inset(photo)
    corners = recrop.rect_quad(other.crop_rect, recrop.inset(other))
    right = min(x for x, _ in corners[1:3]) * share + max(x for x, _ in corners[::3]) * (1 - share)
    x1, _ = recrop.scan_to_view(rect, margin, photo.rotation, right, rect["cy"])
    return 0, 0, x1, photo.height


def crop(client, photo, box):
    x0, y0, x1, y1 = box
    data = {"x0": x0, "y0": y0, "x1": x1, "y1": y1, "angle": photo.crop_rect["angle"]}
    return client.post(reverse("crop_photo", args=[photo.pk]), data)


def test_a_crop_over_another_photo_is_accepted_and_applied(client, halves, admin_user):
    left, right = halves
    client.force_login(admin_user)
    assert crop(client, left, box_reaching(left, right)).status_code == 302
    assert recrop.apply_pending_crops() == 1
    left.refresh_from_db()
    assert left.width > 700  # both halves and the strip between them
    assert left.crop_covers == right


def test_a_crop_outside_the_scan_is_still_refused(client, halves, admin_user):
    left, _ = halves
    client.force_login(admin_user)
    response = crop(client, left, (-2000, 0, left.width, left.height))
    assert response.status_code == 400
    left.refresh_from_db()
    assert left.pending_crop is None


@pytest.mark.image
def test_the_photo_view_suggests_deleting_the_covered_half(client, halves, admin_user, alice):
    left, right = halves
    client.force_login(admin_user)
    crop(client, left, box_reaching(left, right))
    recrop.apply_pending_crops()

    content = client.get(reverse("photo_detail", args=[left.pk]), {"edit": 1}).content.decode()
    assert "incluye casi entera" in content
    assert f'href="{reverse("photo_detail", args=[right.pk])}"' in content
    assert Photo.objects.filter(pk=right.pk).exists()  # nothing is deleted on its own

    client.force_login(alice)
    content = client.get(reverse("photo_detail", args=[left.pk]), {"edit": 1}).content.decode()
    assert "incluye casi entera" not in content


def test_no_notice_when_the_other_photo_is_only_partly_covered(client, halves, admin_user):
    left, right = halves
    client.force_login(admin_user)
    assert crop(client, left, box_reaching(left, right, share=0.5)).status_code == 302
    assert recrop.apply_pending_crops() == 1
    left.refresh_from_db()
    assert 500 < left.width < 700  # half of the other one
    assert left.crop_covers is None
    content = client.get(reverse("photo_detail", args=[left.pk]), {"edit": 1}).content.decode()
    assert "incluye casi entera" not in content


def test_the_notice_goes_when_the_covered_photo_is_deleted(client, halves, admin_user):
    from scanner.services import deletion

    left, right = halves
    client.force_login(admin_user)
    crop(client, left, box_reaching(left, right))
    recrop.apply_pending_crops()

    deletion.delete_photo(admin_user, right)
    left.refresh_from_db()
    assert left.crop_covers is None
    content = client.get(reverse("photo_detail", args=[left.pk]), {"edit": 1}).content.decode()
    assert "incluye casi entera" not in content


def test_the_notice_can_be_closed(client, halves, admin_user, alice):
    left, right = halves
    client.force_login(admin_user)
    crop(client, left, box_reaching(left, right))
    recrop.apply_pending_crops()
    url = reverse("dismiss_crop_covers", args=[left.pk])

    client.force_login(alice)
    assert client.post(url).status_code == 403
    client.force_login(admin_user)
    content = client.post(url, HTTP_HX_REQUEST="true").content.decode()
    assert "incluye casi entera" not in content
    left.refresh_from_db()
    assert left.crop_covers is None
    assert Photo.objects.filter(pk=right.pk).exists()


def test_editor_is_limited_by_the_scan_not_the_view(client, scanned, admin_user):
    # No JS test runner in the project: check the editor's limits in its source, and its
    # behaviour with scripts/agents/ui_check.mjs.
    from django.conf import settings

    js = (settings.BASE_DIR / "static" / "js" / "app.js").read_text()
    editor = js.split("function initCropEditor(root)", 1)[1].split("\n  }\n", 1)[0]
    valid = editor.split("function valid(b, deg) {", 1)[1].split("\n    }\n", 1)[0]
    view_limit = valid.index("b.x1 > (width - ox) / k")
    assert valid.index("if (!data.scanWidth)") < view_limit < valid.index("return [[b.x0")
    assert "Math.max(1, Math.min(MAX_ZOOM" not in editor  # it zooms out below the photo
    assert "Math.max(low, Math.min(MAX_ZOOM" in editor and "function minZoom()" in editor
    assert "function autoScrollStep()" in editor and "EDGE_ZONE = 32" in editor

    client.force_login(admin_user)
    content = client.get(reverse("crop_photo", args=[scanned.pk])).content.decode()
    assert 'data-label-scan="Ver todo el escaneo"' in content
    assert 'data-label-photo="Ajustar a la foto"' in content


def test_the_editor_goes_back_to_the_review_queue_when_opened_from_it(client, scanned, admin_user):
    """Desktop review queue (docs/spec/desktop-layout.md, 4.2): «Ajustar el recorte»."""
    client.force_login(admin_user)
    back = reverse("admin_review_queue") + f"?scan={scanned.scan_id}"
    url = (
        reverse("crop_photo", args=[scanned.pk])
        + "?next="
        + back.replace("?", "%3F").replace("=", "%3D")
    )
    assert back.replace("&", "&amp;") in client.get(url).content.decode()
    box = {
        "x0": "10",
        "y0": "10",
        "x1": scanned.width - 10,
        "y1": scanned.height - 10,
        "angle": "0",
    }
    assert client.post(url, box).url == back
    # Never outside the site: back to editing the photo instead.
    evil = client.post(url.split("?")[0] + "?next=https://evil.example/", box).url
    assert evil == reverse("photo_detail", args=[scanned.pk]) + "?edit=1"
