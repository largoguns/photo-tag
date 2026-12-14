"""Each scan's real origin (fix-photo-origin-detection.md): stored in Scan.origin from its
source, its first upload's kind and its original file's camera EXIF (rules 1–5)."""

from pathlib import Path

from django.conf import settings
from django.db import migrations, models


def backfill(apps, schema_editor):
    from catalog.services.photo_origin import MOBILE_KINDS, MOBILE_SOURCE, camera, detect

    Scan = apps.get_model("catalog", "Scan")
    Upload = apps.get_model("catalog", "Upload")
    for scan in Scan.objects.order_by("pk").iterator():
        kind = (
            Upload.objects.filter(scan_id=scan.pk)
            .order_by("created_at", "id")
            .values_list("kind", flat=True)
            .first()
        )
        name = ""
        if kind is not None and kind not in MOBILE_KINDS and scan.source != MOBILE_SOURCE:
            for directory in (settings.SCANS_PROCESSED_DIR, settings.SCANS_INBOX_DIR):
                path = Path(directory) / scan.file_name
                if path.is_file():
                    name = camera(path)
                    break
        origin, reason = detect(scan.source, kind, name)
        Scan.objects.filter(pk=scan.pk).update(origin=origin, origin_reason=reason)


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0073_corners_on_demand"),
    ]

    operations = [
        migrations.AddField(
            model_name="scan",
            name="origin",
            field=models.CharField(
                choices=[("scan", "Escaneada"), ("mobile", "Con el móvil"), ("single", "Subida a mano")],
                db_index=True,
                default="scan",
                max_length=10,
                verbose_name="origen",
            ),
        ),
        migrations.AddField(
            model_name="scan",
            name="origin_reason",
            field=models.CharField(blank=True, max_length=80),
        ),
        migrations.AddField(
            model_name="upload",
            name="notice",
            field=models.CharField(blank=True, max_length=20),
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
