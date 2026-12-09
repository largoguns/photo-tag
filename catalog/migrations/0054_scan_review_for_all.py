"""Every scan now waits in the review queue before its photos can be catalogued
(docs/spec/administration.md). Scans already out of the queue stay accepted."""

from django.db import migrations


def accept_existing(apps, schema_editor):
    Scan = apps.get_model("catalog", "Scan")
    Scan.objects.filter(needs_review=False, reviewed=False).update(reviewed=True)


class Migration(migrations.Migration):
    dependencies = [("catalog", "0053_feature_usage")]

    operations = [migrations.RunPython(accept_existing, migrations.RunPython.noop)]
