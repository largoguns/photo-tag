"""Fill the version every photo shows (docs/spec/display.md) and the kind of the marks of
the visits already recorded."""

from django.db import migrations


def fill(apps, schema_editor):
    from catalog.services import display

    display.refresh_all(apps.get_model("catalog", "Photo")._base_manager.order_by("pk"))
    marks = apps.get_model("catalog", "VisitMark").objects
    marks.filter(face__isnull=False).update(kind="face")


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0079_photo_display"),
    ]

    operations = [
        migrations.RunPython(fill, migrations.RunPython.noop),
    ]
