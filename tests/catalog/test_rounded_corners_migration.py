"""Rounded corners are filled only on demand (catalog 0073, fix-corners-on-demand-checkbox.md):
filled photos keep their fill, unfilled ones in fill mode go to keep, and those the old
«Recortar» shrank are queued again with their whole box, in keep mode."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

pytestmark = pytest.mark.migration

BEFORE = [("catalog", "0072_event_candidate_skip")]
AFTER = [("catalog", "0073_corners_on_demand")]
FULL = {"cx": 500, "cy": 400, "w": 900, "h": 600, "angle": 0}


def migrate(target):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(target)
    return executor.loader.project_state(target).apps


def test_only_photos_filled_on_purpose_stay_in_fill_mode(transactional_db):
    apps = migrate(BEFORE)
    Scan = apps.get_model("catalog", "Scan")
    Photo = apps.get_model("catalog", "Photo")
    scan = Scan.objects.create(sha256="a" * 64, file_name="a.jpg")

    def photo(index, mode, corners):
        return Photo.objects.create(
            scan=scan,
            index=index,
            file_name=f"p{index}.jpg",
            width=900,
            height=600,
            corners_mode=mode,
            corners=corners,
        )

    filled = photo(0, "fill", {"rounded": 4, "filled_with": "lama"})
    square = photo(1, "fill", {"rounded": 0})
    shrunk = photo(2, "crop", {"rounded": 4, "full_rect": FULL, "shrink": {"left": 9}})
    kept = photo(3, "keep", {"rounded": 4, "filled_with": None})

    apps = migrate(AFTER)
    Photo = apps.get_model("catalog", "Photo")

    assert Photo.objects.get(pk=filled.pk).corners_mode == "fill"
    assert Photo.objects.get(pk=square.pk).corners_mode == "keep"
    after = Photo.objects.get(pk=shrunk.pk)
    assert after.corners_mode == "keep" and after.pending_crop == FULL
    assert Photo.objects.get(pk=kept.pk).corners_mode == "keep"

    migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())
