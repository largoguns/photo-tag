"""Scans already out of the review queue stay accepted when every scan starts going
through it (catalog 0054)."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

pytestmark = pytest.mark.migration

BEFORE = [("catalog", "0053_feature_usage")]
AFTER = [("catalog", "0054_scan_review_for_all")]


def migrate(target):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(target)
    return executor.loader.project_state(target).apps


def test_existing_clean_scans_are_accepted_and_doubtful_ones_stay_queued(transactional_db):
    apps = migrate(BEFORE)
    Scan = apps.get_model("catalog", "Scan")
    clean = Scan.objects.create(sha256="a" * 64, file_name="a.jpg")
    doubtful = Scan.objects.create(sha256="b" * 64, file_name="b.jpg", needs_review=True)
    accepted = Scan.objects.create(
        sha256="c" * 64, file_name="c.jpg", needs_review=True, reviewed=True
    )

    apps = migrate(AFTER)
    Scan = apps.get_model("catalog", "Scan")

    assert Scan.objects.get(pk=clean.pk).reviewed
    assert not Scan.objects.get(pk=doubtful.pk).reviewed
    assert Scan.objects.get(pk=accepted.pk).reviewed

    migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())
