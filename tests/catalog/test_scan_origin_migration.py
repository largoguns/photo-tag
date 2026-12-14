"""The origin of the scans already there (catalog 0074, fix-photo-origin-detection.md, 2)."""

import io

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from PIL import Image

pytestmark = pytest.mark.migration

BEFORE = [("catalog", "0073_corners_on_demand")]
AFTER = [("catalog", "0074_scan_origin")]


def migrate(target):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(target)
    return executor.loader.project_state(target).apps


def test_existing_scans_get_their_origin_from_their_file(transactional_db, data_dirs, settings):
    apps = migrate(BEFORE)
    Scan = apps.get_model("catalog", "Scan")
    Upload = apps.get_model("catalog", "Upload")

    def scan(n, kind=None, source=""):
        made = Scan.objects.create(sha256=f"{n:064x}", file_name=f"s{n}.jpg", source=source)
        if kind:
            Upload.objects.create(
                original_name="x.jpg",
                stored_name=f"u{n}.jpg",
                kind=kind,
                sha256="x",
                size=1,
                scan=made,
                status="processed",
            )
        return made

    exif = Image.Exif()
    exif[0x010F], exif[0x0110] = "DJI", "FC3582"
    buffer = io.BytesIO()
    Image.new("RGB", (64, 48)).save(buffer, "JPEG", exif=exif)
    boats = scan(1, "scan")
    (settings.SCANS_PROCESSED_DIR / boats.file_name).write_bytes(buffer.getvalue())
    folder, single, phone = scan(2), scan(3, "single"), scan(4, "mobile_page", "mobile")

    apps = migrate(AFTER)
    Scan = apps.get_model("catalog", "Scan")
    origin = {s.pk: (s.origin, s.origin_reason) for s in Scan.objects.all()}
    assert origin[boats.pk] == ("single", "exif:DJI FC3582")
    assert origin[folder.pk] == ("scan", "scanner")
    assert origin[single.pk] == ("single", "kind:single")
    assert origin[phone.pk] == ("mobile", "mobile")

    migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())
