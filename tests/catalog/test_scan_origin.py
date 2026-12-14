"""Each scan's real origin (fix-photo-origin-detection.md): the rules, the camera EXIF,
privacy, the backfill, the administrator's correction and the upload form."""

import io
from io import StringIO

import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils import translation
from PIL import Image

from accounts.models import AuditLog
from catalog.models import Photo, Scan, Upload
from catalog.services import admin_stats, gallery, photo_origin
from tests.catalog.test_photo_origin import make_scan, query

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


def jpeg(size=(1200, 800), make=None, model=None, date=None, gps=False):
    """A JPEG with the camera EXIF asked for (and GPS, to check it is never kept)."""
    exif = Image.Exif()
    if make:
        exif[photo_origin.MAKE] = make
    if model:
        exif[photo_origin.MODEL] = model
    if date:
        exif.get_ifd(photo_origin.EXIF_IFD)[photo_origin.DATE_TIME_ORIGINAL] = date
    if gps:
        exif.get_ifd(0x8825)[2] = (40.0, 25.0, 1.0)  # GPSLatitude
    buffer = io.BytesIO()
    Image.new("RGB", size, (90, 120, 150)).save(buffer, "JPEG", exif=exif)
    return buffer.getvalue()


# --- The camera EXIF ----------------------------------------------------------------------


def test_the_camera_is_make_and_model_or_only_the_date():
    assert photo_origin.camera(jpeg(make="DJI", model="FC3582")) == "DJI FC3582"
    assert photo_origin.camera(jpeg(make="Canon", model="Canon EOS 5D")) == "Canon EOS 5D"
    assert photo_origin.camera(jpeg(date="2026:05:01 10:00:00")) == "date"
    assert photo_origin.camera(jpeg()) == ""
    assert photo_origin.camera(b"not an image") == ""


# --- Rules 1–5 ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "kind", "camera", "expected"),
    [
        ("", "scan", "DJI FC3582", ("single", "exif:DJI FC3582")),  # rule 3
        ("", "scan", "", ("scan", "kind:scan")),  # rule 5
        ("", None, "", ("scan", "scanner")),  # rule 2
        ("", None, "Canon EOS", ("scan", "scanner")),  # the scanner folder is a scan
        ("", "mobile_single", "Apple iPhone 15", ("mobile", "mobile")),  # 1 before 3
        ("mobile", "mobile_page", "", ("mobile", "mobile")),
        ("", "single", "", ("single", "kind:single")),  # rule 4
    ],
)
def test_the_rules_in_order(source, kind, camera, expected):
    assert photo_origin.detect(source, kind, camera) == expected


@pytest.mark.parametrize(
    ("kind", "size", "expected"),
    [
        ("scan", (1200, 1600), ("single", "size:1200x1600")),  # 4b: re-encoded, no EXIF
        ("scan", (2480, 3508), ("scan", "kind:scan")),  # an A4 page at 300 ppp
        ("scan", (1240, 1754), ("scan", "kind:scan")),  # an A4 page at 150 ppp: exactly A4
        ("scan", None, ("scan", "kind:scan")),
        (None, (1200, 1600), ("scan", "scanner")),  # the scanner folder is always a scan
        ("mobile_page", (1200, 1600), ("mobile", "mobile")),
    ],
)
def test_a_small_upload_as_a_scan_is_uploaded_by_hand(kind, size, expected):
    assert photo_origin.detect("", kind, "", size) == expected


def test_a_png_is_never_decoded_to_look_for_its_exif(monkeypatch):
    """Pillow decodes a whole PNG to find an EXIF chunk after the data: not looked for."""
    from PIL import PngImagePlugin

    buffer = io.BytesIO()
    Image.new("RGB", (64, 48)).save(buffer, "PNG")
    loaded = []
    monkeypatch.setattr(PngImagePlugin.PngImageFile, "load", lambda self: loaded.append(1))
    assert photo_origin.read_camera(buffer.getvalue()) == ""
    assert not loaded


def test_the_backfill_says_how_far_it_is():
    for _ in range(5):
        make_scan((Upload.Kind.SCAN,))
    seen = []
    photo_origin.backfill(dry_run=True, progress=seen.append, every=2)
    assert seen == [2, 4]


def test_an_unreadable_original_is_not_taken_as_no_exif(settings, data_dirs):
    with pytest.raises(photo_origin.Unreadable):
        photo_origin.read_camera(b"not an image")
    scan = make_scan((Upload.Kind.SCAN,))
    stored(settings, scan, b"broken")
    Scan.objects.filter(pk=scan.pk).update(origin_reason="exif:Canon EOS")
    result = photo_origin.backfill()
    assert result["unreadable"] == 1
    assert Scan.objects.get(pk=scan.pk).origin_reason == "exif:Canon EOS"  # left as it was


# --- Backfill -----------------------------------------------------------------------------


def stored(settings, scan, data):
    (settings.SCANS_PROCESSED_DIR / scan.file_name).write_bytes(data)


def test_the_backfill_reads_the_original_and_dry_run_changes_nothing(settings, data_dirs):
    boats = make_scan((Upload.Kind.SCAN,))
    plain = make_scan((Upload.Kind.SCAN,))
    gone = make_scan((Upload.Kind.SINGLE,))  # its file is not there: rule 4
    stored(settings, boats, jpeg(make="DJI", model="FC3582", gps=True))
    stored(settings, plain, jpeg())
    assert boats.origin == "scan"

    out = StringIO()
    call_command("photo_origin_backfill", "--dry-run", stdout=out)
    assert Scan.objects.get(pk=boats.pk).origin == "scan"
    text = out.getvalue()
    assert "From scan to single: 1" in text and "DJI FC3582: 1" in text

    call_command("photo_origin_backfill", stdout=StringIO())
    boats.refresh_from_db()
    assert (boats.origin, boats.origin_reason) == ("single", "exif:DJI FC3582")
    assert Scan.objects.get(pk=plain.pk).origin == "scan"
    assert Scan.objects.get(pk=gone.pk).origin_reason == "kind:single"


def test_nothing_but_the_origin_is_kept_no_gps(settings, data_dirs):
    scan = make_scan((Upload.Kind.SCAN,))
    stored(settings, scan, jpeg(make="DJI", model="FC3582", date="2026:05:01", gps=True))
    photo_origin.backfill()
    row = Scan.objects.filter(pk=scan.pk).values().get()
    text = repr(row) + repr(list(Upload.objects.filter(scan=scan).values()))
    for word in ("GPS", "40.0", "2026:05:01", "Latitude"):
        assert word not in text
    assert row["origin_reason"] == "exif:DJI FC3582"


def test_a_manual_origin_is_never_touched(settings, data_dirs, admin_user):
    scan = make_scan((Upload.Kind.SCAN,))
    stored(settings, scan, jpeg(make="DJI", model="FC3582"))
    photo_origin.set_manual(admin_user, scan, "mobile")
    photo_origin.backfill()
    scan.refresh_from_db()
    assert (scan.origin, scan.origin_reason) == ("mobile", "manual")
    assert not photo_origin.assign(scan, "single", "exif:DJI FC3582")


# --- Gallery and stats --------------------------------------------------------------------


def test_the_counters_come_from_the_stored_origin(alice, settings, data_dirs):
    boats = make_scan((Upload.Kind.SCAN,))
    make_scan((), photos=2)
    stored(settings, boats, jpeg(make="DJI", model="FC3582"))
    photo_origin.backfill()
    counts = {o["key"]: o["count"] for o in gallery.origin_filter(query(""), alice)["origins"]}
    assert counts == {"scan": 2, "mobile": 0, "single": 1}
    cards = {
        c["key"]: c for c in admin_stats.decorate(admin_stats.compute("all"))["origin"]["cards"]
    }
    assert cards["single"]["count"] == 1
    assert cards["single"]["subtitle"] == "archivos digitales y fotos sueltas"


def test_the_annotation_is_a_plain_join(django_assert_max_num_queries):
    for i in range(30):
        make_scan((Upload.Kind.SINGLE,) if i % 2 else (), photos=2)
    with django_assert_max_num_queries(1):
        origins = [p.origin for p in photo_origin.with_origin(Photo.objects.all())]
    assert len(origins) == 60


# --- The administrator's correction -------------------------------------------------------


def test_the_panel_changes_the_origin_audited(client, admin_user):
    scan = make_scan((Upload.Kind.SCAN,))
    photo = scan.photos.first()
    client.force_login(admin_user)
    html = client.get(reverse("photo_detail", args=[photo.pk]), {"edit": "1"}).content.decode()
    assert reverse("admin_scan_origin", args=[scan.pk]) in html and "Origen:" in html
    url = reverse("admin_scan_origin", args=[scan.pk])
    response = client.post(url, {"origin": "single", "next": "/"})
    assert response.status_code == 302
    scan.refresh_from_db()
    assert (scan.origin, scan.origin_reason) == ("single", "manual")
    assert AuditLog.objects.filter(action="scan.origin", target_id=str(scan.pk)).exists()
    assert client.post(url, {"origin": "drone"}).status_code == 400


def test_only_admins_change_it(client, alice):
    scan = make_scan((Upload.Kind.SCAN,))
    client.force_login(alice)
    response = client.post(reverse("admin_scan_origin", args=[scan.pk]), {"origin": "single"})
    assert response.status_code == 403
    assert Scan.objects.get(pk=scan.pk).origin == "scan"


# --- The upload form ----------------------------------------------------------------------


def test_no_kind_is_chosen_by_default_and_without_one_nothing_is_queued(client, alice, data_dirs):
    from django.core.files.uploadedfile import SimpleUploadedFile

    client.force_login(alice)
    html = client.get(reverse("upload")).content.decode()
    assert 'name="kind" value="scan" required>' in html
    assert "checked" not in html.split("¿Qué vas a subir?")[1].split("</fieldset>")[0]
    assert "data-upload-submit disabled" in html
    response = client.post(
        reverse("upload"),
        {"files": [SimpleUploadedFile("a.jpg", jpeg(), content_type="image/jpeg")]},
        HTTP_ACCEPT="application/json",
    )
    result = response.json()["results"][0]
    assert result["ok"] is False and "Elige qué vas a subir" in result["message"]
    assert not Upload.objects.exists()
