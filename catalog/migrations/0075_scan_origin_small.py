"""Rule 4b (fix-photo-origin-detection.md): a web upload as a scan, with no camera EXIF and
too small to be a scanned page, is «Subida a mano». Only from the stored size: no file is
read. Manual origins and those from a camera EXIF are not touched."""

from django.db import migrations


def small_uploads(apps, schema_editor):
    from catalog.services.photo_origin import detect

    Scan = apps.get_model("catalog", "Scan")
    Upload = apps.get_model("catalog", "Upload")
    for scan in Scan.objects.filter(origin_reason="kind:scan").iterator():
        kind = (
            Upload.objects.filter(scan_id=scan.pk)
            .order_by("created_at", "id")
            .values_list("kind", flat=True)
            .first()
        )
        origin, reason = detect(scan.source, kind, "", (scan.width, scan.height))
        if (origin, reason) != (scan.origin, scan.origin_reason):
            Scan.objects.filter(pk=scan.pk).update(origin=origin, origin_reason=reason)


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0074_scan_origin"),
    ]

    operations = [migrations.RunPython(small_uploads, migrations.RunPython.noop)]
