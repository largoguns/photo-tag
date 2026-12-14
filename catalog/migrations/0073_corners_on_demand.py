"""Rounded corners are filled only on demand (fix-corners-on-demand-checkbox.md): the
default is «keep»; photos in fill mode that were never filled go to keep, and those the
old «Recortar» shrank are queued again with their whole box, in keep mode."""

from django.db import migrations, models


def to_keep(apps, schema_editor):
    Photo = apps.get_model("catalog", "Photo")
    for photo in Photo.objects.filter(corners_mode="fill").only("pk", "corners").iterator():
        if not (photo.corners or {}).get("filled_with"):
            Photo.objects.filter(pk=photo.pk).update(corners_mode="keep")
    for photo in (
        Photo.objects.filter(corners_mode="crop").only("pk", "corners", "pending_crop").iterator()
    ):
        rect = (photo.corners or {}).get("full_rect")
        update = {"corners_mode": "keep"}
        if rect and rect.get("w") and photo.pending_crop is None:
            update["pending_crop"] = dict(rect)  # the worker cuts the whole box again
        Photo.objects.filter(pk=photo.pk).update(**update)


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0072_event_candidate_skip"),
    ]

    operations = [
        migrations.AlterField(
            model_name="photo",
            name="corners_mode",
            field=models.CharField(
                choices=[("fill", "Rellenar"), ("crop", "Recortar"), ("keep", "Dejar como están")],
                default="keep",
                max_length=4,
                verbose_name="esquinas",
            ),
        ),
        migrations.AddField(
            model_name="photoaddition",
            name="corners_fill",
            field=models.BooleanField(default=False),
        ),
        migrations.RunPython(to_keep, migrations.RunPython.noop),
    ]
