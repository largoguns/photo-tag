"""The evaluation of event matching signals and its gate (docs/spec/event-matching.md,
1.3)."""

import numpy as np
import pytest

from catalog.models import EventType, Face, Photo
from catalog.services import event_match_eval
from scanner.services import scene_v2
from tests.catalog.test_photo_origin import make_scan
from tests.helpers import add_event

# --- the evaluation ----------------------------------------------------------------------


def unit(vector):
    vector = np.asarray(vector, dtype=np.float32)
    return vector / np.linalg.norm(vector)


@pytest.fixture
def events_set(db):
    """Three events of three photos each; each event's photos look alike in scene_v2 and
    only a little in MobileNet."""
    rng = np.random.default_rng(5)
    kinds = EventType.objects.filter(is_catch_all=False)[:3]
    for e, event_type in enumerate(kinds):
        centre_v2, centre_v1 = rng.normal(size=384), rng.normal(size=1280)
        scan = make_scan((), photos=3)
        for photo in scan.photos.all():
            Photo.objects.filter(pk=photo.pk).update(
                scene_v2=scene_v2.to_bytes(unit(centre_v2 + 0.2 * rng.normal(size=384))),
                background_v2=scene_v2.to_bytes(unit(centre_v2 + 0.4 * rng.normal(size=384))),
                scene_embedding=scene_v2.to_bytes(unit(centre_v1 + 3 * rng.normal(size=1280))),
            )
            add_event(photo, event_type, f"evento {e}")
    return kinds


def test_the_evaluation_report_has_every_section(events_set, tmp_path, monkeypatch):
    case = tmp_path / "cases.json"
    case.write_text('[{"name": "Evento 0", "description": "evento 0", "photo_ids": []}]')
    monkeypatch.setattr(event_match_eval, "CASES_PATH", case)
    result, _data = event_match_eval.evaluate(sample=50, with_geo=False)
    text = event_match_eval.report(result)
    for section in ("## Signals", "## Combinations", "## Learnt weights", "## Cases", "## Gate"):
        assert section in text
    assert result.queries == 9 and result.candidates == 8
    assert result.signals["scene2"]["precision_at_5"] > result.signals["print"]["precision_at_5"]
    assert "### Evento 0" in text and len(result.cases[0]["photos"]) == 3
    assert len(result.cases[0]["pairs"]) == 3
    assert "Recommendation" in text


def test_the_command_writes_the_report(events_set, tmp_path):
    from django.core.management import call_command

    path = tmp_path / "report.md"
    call_command(
        "event_match_eval", "--no-geo", "--report", str(path), stdout=open("/dev/null", "w")
    )
    assert path.read_text().startswith("# Event matching evaluation")


def metrics(p5, correct, precision20):
    return {
        "precision_at_5": p5,
        "correct_20": correct,
        "precision_20": precision20,
        "recall_at_20": 0,
        "average_precision": 0,
    }


def test_the_gate():
    today = metrics(0.40, 100, 0.30)
    assert event_match_eval.gate(today, {"a": metrics(0.51, 100, 0.30)})["go"]  # +11 points
    assert not event_match_eval.gate(today, {"a": metrics(0.45, 110, 0.30)})["go"]
    more = event_match_eval.gate(today, {"a": metrics(0.42, 131, 0.31)})
    assert more["go"] and more["more_name"] == "a"  # 31 % more at no less precision
    worse = event_match_eval.gate(today, {"a": metrics(0.42, 140, 0.20)})
    assert not worse["go"]  # more candidates, but less precise


def test_clothing_is_the_best_cosine_of_the_same_person(events_set):
    photos = list(Photo.objects.order_by("pk")[:2])
    from catalog.models import Person

    maria = Person.objects.create(display_name="María")
    vector = unit(np.ones(384))
    for photo in photos:
        Face.objects.create(
            photo=photo,
            x=0,
            y=0,
            w=50,
            h=50,
            person=maria,
            clothing_embedding=scene_v2.to_bytes(vector),
        )
    data = event_match_eval.load()
    i, j = data.index[photos[0].pk], data.index[photos[1].pk]
    assert event_match_eval.signals(data, i, [j])["clothing"][0] == pytest.approx(1, abs=1e-3)
