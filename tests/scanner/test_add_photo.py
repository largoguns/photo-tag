"""Photos added by hand to a scan when the detection missed them (docs/spec/scanner.md,
«Añadir una foto a mano»): the editor, the request, the worker and where it is offered."""

import json

import pytest
from django.urls import reverse
from django.utils import translation

from accounts.models import AuditLog
from catalog.models import Photo, PhotoAddition, Upload
from scanner.models import ScanJob
from scanner.services import images, pipeline, recrop
from tests.scanner.test_pipeline import put_scan

pytestmark = pytest.mark.image

TWO_PHOTOS = [((400, 450), (500, 350), 0), ((820, 1300), (500, 350), 0)]


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture
def missed(db, data_dirs, settings):
    """A scan of two photos where the detection «missed» the second one: (kept, rect)."""
    put_scan(settings.SCANS_INBOX_DIR, specs=TWO_PHOTOS)
    (scan,) = pipeline.process_inbox()
    kept, lost = sorted(scan.photos.all(), key=lambda p: p.crop_rect["cy"])
    rect = dict(lost.crop_rect)
    images.delete_photo_files(lost.file_name)
    lost.delete()
    return kept, rect


def editor(client, scan):
    response = client.get(reverse("add_scan_photo", args=[scan.pk]))
    data = response.content.decode().split('id="crop-data" type="application/json">', 1)[1]
    return response, json.loads(data.split("</script>", 1)[0])


def box_for(base, rect):
    """View box (relative to the editor's starting rectangle) of the scan rectangle `rect`."""
    left, top = base["cx"] - base["w"] / 2, base["cy"] - base["h"] / 2
    x0, y0 = rect["cx"] - rect["w"] / 2 - left, rect["cy"] - rect["h"] / 2 - top
    return x0, y0, x0 + rect["w"], y0 + rect["h"]


def add(client, scan, base, box, angle=0, **extra):
    x0, y0, x1, y1 = box
    data = {
        **{f"base_{key}": base[key] for key in ("cx", "cy", "w", "h")},
        "x0": x0,
        "y0": y0,
        "x1": x1,
        "y1": y1,
        "angle": angle,
        **extra,
    }
    return client.post(reverse("add_scan_photo", args=[scan.pk]), data)


def inside(point, rect, margin=0):
    x, y = point
    return (
        abs(x - rect["cx"]) < rect["w"] / 2 + margin
        and abs(y - rect["cy"]) < rect["h"] / 2 + margin
    )


def test_only_administrators(client, missed, alice):
    kept, _rect = missed
    client.force_login(alice)

    assert client.get(reverse("add_scan_photo", args=[kept.scan_id])).status_code == 403
    assert client.get(reverse("scan_additions", args=[kept.scan_id])).status_code == 403


def test_the_free_area_stays_clear_of_the_photos(missed):
    kept, rect = missed

    box = recrop.free_box(kept.scan)

    corners = recrop.rect_quad(box, 0)
    assert not any(inside(point, kept.crop_rect) for point in corners)
    assert inside((rect["cx"], rect["cy"]), box)  # the missed photo is in the free room
    assert box["w"] >= 400 and box["h"] >= 300


def test_an_empty_scan_offers_almost_all_of_it(missed):
    kept, _rect = missed
    scan = kept.scan
    kept.delete()

    box = recrop.free_box(scan)

    assert box["w"] == round(scan.width * 0.9) and box["h"] == round(scan.height * 0.9)


def test_the_editor_starts_on_the_free_area_with_the_other_photos(client, missed, admin_user):
    kept, _rect = missed
    client.force_login(admin_user)

    response, data = editor(client, kept.scan)

    assert response.status_code == 200
    assert data["adding"] and data["rotation"] == 0 and data["inset"] == 0
    assert (data["width"], data["height"]) == (data["w"], data["h"])
    assert data["others"] == [
        {
            "label": str(kept),
            "corners": [[round(x, 1), round(y, 1)] for x, y in recrop.photo_geometry(kept)[0]],
        }
    ]
    content = response.content.decode()
    assert "Añadir foto del escaneo" in content and 'name="base_cx"' in content
    assert "data-crop-detect>" not in content  # «Detectar esquinas» needs a photo


def test_a_missed_photo_is_added(client, missed, admin_user):
    kept, rect = missed
    scan = kept.scan
    client.force_login(admin_user)
    _response, base = editor(client, scan)

    response = add(client, scan, base, box_for(base, rect), next=reverse("scan"))

    assert response.status_code == 302 and response["Location"] == reverse("scan")
    addition = PhotoAddition.objects.get()
    assert addition.done_at is None and addition.requested_by == admin_user
    assert addition.crop["w"] == pytest.approx(rect["w"], abs=1)
    assert AuditLog.objects.filter(action="scan.add_photo", target_id=str(scan.pk)).exists()

    assert recrop.apply_pending_additions() == 1

    addition.refresh_from_db()
    photo = addition.photo
    assert addition.done_at and not addition.error
    assert photo.scan == scan and photo.index == kept.index + 1 and photo.crop_manual
    assert photo.crop_rect["cx"] == pytest.approx(rect["cx"], abs=2)
    assert (photo.width, photo.height) == pytest.approx((rect["w"], rect["h"]), abs=2)
    assert images.photo_path(photo.file_name).exists()
    assert photo.phash and photo.color_mode
    assert Photo.objects.active().filter(pk=photo.pk).exists()  # its scan still in review


def test_the_corners_checkbox_is_there_unticked_and_fills_on_demand(client, missed, admin_user):
    """fix-corners-on-demand-checkbox.md, 1: the same checkbox when adding, unticked."""
    kept, rect = missed
    scan = kept.scan
    client.force_login(admin_user)
    response, base = editor(client, scan)
    html = response.content.decode()
    tag = html[html.index('name="corners"') : html.index("Rellenar esquinas redondeadas")]
    assert "checked" not in tag

    add(client, scan, base, box_for(base, rect), corners="fill")

    assert PhotoAddition.objects.get().corners_fill
    assert recrop.apply_pending_additions() == 1
    photo = PhotoAddition.objects.get().photo
    assert photo.corners_mode == Photo.CornersMode.FILL and photo.pending_crop
    assert recrop.apply_pending_crops() == 1


def test_an_added_photo_is_kept_as_drawn_without_the_checkbox(client, missed, admin_user):
    kept, rect = missed
    client.force_login(admin_user)
    _response, base = editor(client, kept.scan)
    add(client, kept.scan, base, box_for(base, rect))
    assert not PhotoAddition.objects.get().corners_fill
    recrop.apply_pending_additions()
    photo = PhotoAddition.objects.get().photo
    assert photo.corners_mode == Photo.CornersMode.KEEP and photo.pending_crop is None


def test_a_box_outside_the_scan_is_refused(client, missed, admin_user):
    kept, _rect = missed
    scan = kept.scan
    client.force_login(admin_user)
    _response, base = editor(client, scan)

    response = add(client, scan, base, (-500, 0, 200, 200))

    assert response.status_code == 400 and not PhotoAddition.objects.exists()
    response = add(client, scan, base, (0, 0, 20, 20))  # too small
    assert response.status_code == 400 and not PhotoAddition.objects.exists()


def test_a_perspective_photo_is_added(client, missed, admin_user):
    kept, rect = missed
    scan = kept.scan
    client.force_login(admin_user)
    _response, base = editor(client, scan)
    corners = recrop.rect_quad(rect, 0)
    quad = {
        f"q{i}{axis}": value
        for i, point in enumerate(corners)
        for axis, value in zip("xy", point, strict=True)
    }

    add(client, scan, base, (0, 0, 100, 100), mode="quad", **quad)
    recrop.apply_pending_additions()

    photo = PhotoAddition.objects.get().photo
    assert photo.crop_quad and photo.crop_manual
    assert (photo.width, photo.height) == pytest.approx((rect["w"], rect["h"]), abs=2)


def test_reprocessing_keeps_the_added_photo(client, missed, admin_user):
    kept, rect = missed
    scan = kept.scan
    client.force_login(admin_user)
    _response, base = editor(client, scan)
    add(client, scan, base, box_for(base, rect))
    recrop.apply_pending_additions()
    added = PhotoAddition.objects.get().photo

    pipeline.reprocess(scan)

    assert scan.photos.count() == 2
    assert scan.photos.filter(pk=added.pk, crop_manual=True).exists()


def test_a_failure_is_kept_and_not_retried(client, missed, admin_user, settings):
    kept, rect = missed
    scan = kept.scan
    client.force_login(admin_user)
    _response, base = editor(client, scan)
    add(client, scan, base, box_for(base, rect))
    (settings.SCANS_PROCESSED_DIR / scan.file_name).unlink()

    assert recrop.apply_pending_additions() == 0
    assert recrop.apply_pending_additions() == 0

    addition = PhotoAddition.objects.get()
    assert addition.done_at and addition.photo is None
    assert addition.error == "No se ha podido recortar la foto del escaneo."
    content = client.get(reverse("scan_additions", args=[scan.pk])).content.decode()
    assert addition.error in content


def test_the_status_follows_the_addition(client, missed, admin_user):
    kept, rect = missed
    scan = kept.scan
    client.force_login(admin_user)
    _response, base = editor(client, scan)
    add(client, scan, base, box_for(base, rect))
    status = reverse("scan_additions", args=[scan.pk])

    pending = client.get(status).content.decode()
    assert "Añadiendo 1 foto" in pending and 'hx-trigger="every 2s"' in pending
    recrop.apply_pending_additions()
    done = client.get(status).content.decode()
    photo = PhotoAddition.objects.get().photo
    assert "every 2s" not in done
    assert f'href="{reverse("photo_detail", args=[photo.pk])}"' in done
    # The photo being added is drawn in the editor too, until it exists.
    assert len(editor(client, scan)[1]["others"]) == 2


def test_it_is_offered_where_a_missing_photo_shows(client, missed, admin_user, settings):
    settings.SCANNER_URL = "http://scanner.invalid"
    kept, _rect = missed
    scan = kept.scan
    url = reverse("add_scan_photo", args=[scan.pk])
    client.force_login(admin_user)

    photo_page = client.get(reverse("photo_detail", args=[kept.pk]), {"edit": "1"}).content.decode()
    assert url in photo_page and reverse("scan_additions", args=[scan.pk]) in photo_page

    scan.needs_review = True
    scan.save()
    queue = client.get(reverse("admin_review_queue")).content.decode()
    assert url in queue

    upload = Upload.objects.create(
        user=admin_user,
        original_name="scan.png",
        stored_name="scan-01.png",
        sha256=scan.sha256,
        size=1,
        status=Upload.Status.PROCESSED,
        scan=scan,
    )
    ScanJob.objects.create(
        requested_by=admin_user, resolution=300, status=ScanJob.Status.DONE, upload=upload
    )
    panel = client.get(reverse("scan"), HTTP_HX_REQUEST="true").content.decode()
    assert url in panel and "¿Falta alguna foto?" in panel
