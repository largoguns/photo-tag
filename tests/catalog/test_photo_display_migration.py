"""Photos with versions keep showing the best one after the update, and the old gallery
preferences go (catalog 0080, accounts 0009; docs/spec/display.md)."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

pytestmark = pytest.mark.migration

BEFORE = [("catalog", "0078"), ("accounts", "0008")]
AFTER = [("catalog", "0080_photo_display_data"), ("accounts", "0009_prefer_original")]


def migrate(target):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    target = [
        next(
            node for node in executor.loader.graph.nodes if node[0] == app and node[1][:4] == n[:4]
        )
        for app, n in target
    ]
    executor.migrate(target)
    return executor.loader.project_state(target).apps


def test_the_columns_are_filled_and_the_marks_have_their_kind(transactional_db, data_dirs):
    apps = migrate(BEFORE)
    Scan, Photo = apps.get_model("catalog", "Scan"), apps.get_model("catalog", "Photo")
    scan = Scan.objects.create(sha256="a" * 64, file_name="a.jpg")
    photos = [
        Photo.objects.create(
            scan=scan, file_name=f"a_{index}.jpg", index=index, width=800, height=600
        )
        for index in range(3)
    ]
    Variant = apps.get_model("catalog", "PhotoVariant")
    Variant.objects.create(photo=photos[0], kind="restored", image_key="r.jpg")
    colour = Variant.objects.create(photo=photos[0], kind="colorized", image_key="c.jpg")
    restored = Variant.objects.create(photo=photos[1], kind="restored", image_key="r2.jpg")
    face = apps.get_model("catalog", "Face").objects.create(photo=photos[0], x=1, y=1, w=9, h=9)
    User = apps.get_model("accounts", "User")
    user = User.objects.create(username="ana", gallery_colorized=True)
    visit = apps.get_model("catalog", "Visit").objects.create(created_by=user)
    Mark = apps.get_model("catalog", "VisitMark")
    Mark.objects.create(visit=visit, at_seconds=1, photo=photos[0], face=face)
    Mark.objects.create(visit=visit, at_seconds=2, photo=photos[0])

    apps = migrate(AFTER)

    Photo, User = apps.get_model("catalog", "Photo"), apps.get_model("accounts", "User")
    rows = list(Photo.objects.order_by("index").values_list("display_kind", "display_variant"))
    assert rows == [("color", colour.pk), ("restored", restored.pk), ("original", None)]
    assert Photo.objects.get(index=0).display_stamp.startswith(f"c{colour.pk}-")
    marks = apps.get_model("catalog", "VisitMark").objects.order_by("at_seconds")
    assert list(marks.values_list("kind", flat=True)) == ["face", "moment"]
    names = {field.name for field in User._meta.get_fields()}
    assert "prefer_original" in names and not names & {"gallery_colorized", "gallery_restored"}
    assert not User.objects.get(username="ana").prefer_original

    migrate([(app, name) for app, name in MigrationExecutor(connection).loader.graph.leaf_nodes()])
