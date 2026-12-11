"""«En curso» photos become «Por catalogar» (catalog 0065, change-photo-status-merge.md)."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

pytestmark = pytest.mark.migration

BEFORE = [("catalog", "0064_eye_games")]
AFTER = [("catalog", "0065_merge_photo_status")]


def migrate(target):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(target)
    return executor.loader.project_state(target).apps


def test_in_progress_photos_become_pending_and_the_rest_stay(transactional_db):
    apps = migrate(BEFORE)
    Scan = apps.get_model("catalog", "Scan")
    Photo = apps.get_model("catalog", "Photo")
    scan = Scan.objects.create(sha256="a" * 64, file_name="a.jpg")
    made = {
        status: Photo.objects.create(
            scan=scan, file_name=f"{i}.jpg", index=i, width=10, height=10, status=status
        )
        for i, status in enumerate(("pending", "in_progress", "cataloged"))
    }

    apps = migrate(AFTER)
    Photo = apps.get_model("catalog", "Photo")
    assert Photo.objects.get(pk=made["in_progress"].pk).status == "pending"
    assert Photo.objects.get(pk=made["pending"].pk).status == "pending"
    assert Photo.objects.get(pk=made["cataloged"].pk).status == "cataloged"

    Photo = migrate(BEFORE).get_model("catalog", "Photo")  # going back leaves them pending
    assert Photo.objects.get(pk=made["in_progress"].pk).status == "pending"
    migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())
