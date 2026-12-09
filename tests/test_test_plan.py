"""scripts/agents/test_plan.py: which test levels a change needs (AGENTS.md, «Tests»)."""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("test_plan", ROOT / "scripts/agents/test_plan.py")
test_plan = importlib.util.module_from_spec(spec)
spec.loader.exec_module(test_plan)


def levels(paths):
    return [label for label, _ in test_plan.plan(paths)]


def test_a_text_change_needs_only_smoke_and_unit():
    paths = ["templates/catalog/admin/home.html", "locale/en/LC_MESSAGES/django.po"]
    assert levels(paths) == ["smoke + unit"]


def test_a_service_brings_its_own_tests():
    commands = dict(test_plan.plan(["catalog/services/person_deletion.py"]))
    assert commands["feature"] == ["pytest", "tests/catalog/test_delete_persons.py"]
    assert "image" not in commands


def test_image_video_and_migrations_only_when_their_area_changes():
    assert "image" in levels(["scanner/services/mobile_scan.py"])
    assert "video" in levels(["videos/services/montage.py"])
    assert "migration" in levels(["catalog/migrations/0052_delete_persons.py"])
    assert levels(["Dockerfile"])[-3:] == ["image", "video", "migration"]
