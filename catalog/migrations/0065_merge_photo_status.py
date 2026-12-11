"""«En curso» merged into «Por catalogar» (docs/spec/change-photo-status-merge.md)."""

from django.db import migrations, models


def merge(apps, schema_editor):
    Photo = apps.get_model("catalog", "Photo")
    Photo.objects.filter(status="in_progress").update(status="pending")


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0064_eye_games"),
    ]

    operations = [
        # No way back: which photos were «En curso» is not known any more.
        migrations.RunPython(merge, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="photo",
            name="status",
            field=models.CharField(
                choices=[("pending", "Por catalogar"), ("cataloged", "Catalogada")],
                db_index=True,
                default="pending",
                max_length=20,
            ),
        ),
    ]
