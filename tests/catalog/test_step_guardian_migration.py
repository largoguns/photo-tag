"""The canonical-form constraint is recreated with the stepparent and «lo crio» kinds
(catalog 0066, family-tree.md)."""

import pytest
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

pytestmark = pytest.mark.migration

BEFORE = [("catalog", "0065_merge_photo_status")]
AFTER = [("catalog", "0066_step_parent_guardian")]


def migrate(target):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(target)
    return executor.loader.project_state(target).apps


def test_existing_relationships_pass_and_the_new_kinds_go_downwards(transactional_db):
    apps = migrate(BEFORE)
    Person = apps.get_model("catalog", "Person")
    Relationship = apps.get_model("catalog", "Relationship")
    a, b, c = (Person.objects.create(display_name=name) for name in "ABC")
    Relationship.objects.create(person_from=b, person_to=a, kind="parent")
    Relationship.objects.create(person_from=a, person_to=c, kind="friend")

    apps = migrate(AFTER)
    Relationship = apps.get_model("catalog", "Relationship")
    assert Relationship.objects.count() == 2
    # Asymmetric now: stored downwards whatever the ids.
    Relationship.objects.create(person_from_id=c.pk, person_to_id=a.pk, kind="step_parent")
    Relationship.objects.create(person_from_id=c.pk, person_to_id=b.pk, kind="guardian")
    with pytest.raises(IntegrityError), transaction.atomic():
        Relationship.objects.create(person_from_id=c.pk, person_to_id=a.pk, kind="sibling")
    Relationship.objects.filter(kind__in=["step_parent", "guardian"]).delete()

    migrate(BEFORE)
    migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())
