"""Scene fingerprints computed with OpenCV 5 hold the 1000 ImageNet class scores instead of
the 1280-value descriptor (scanner/services/scene.py): forget them so the worker computes
them again (scene.compute_missing). The right ones (1280 float16 = 2560 bytes) are kept."""

from django.db import migrations
from django.db.models.functions import Length

SCENE_BYTES = 1280 * 2


def forget_wrong_embeddings(apps, schema_editor):
    Photo = apps.get_model("catalog", "Photo")
    (
        Photo.objects.filter(scene_embedding__isnull=False)
        .annotate(size=Length("scene_embedding"))
        .exclude(size=SCENE_BYTES)
        .update(scene_embedding=None)
    )


class Migration(migrations.Migration):
    dependencies = [("catalog", "0042_missing_thumbnail")]

    operations = [migrations.RunPython(forget_wrong_embeddings, migrations.RunPython.noop)]
