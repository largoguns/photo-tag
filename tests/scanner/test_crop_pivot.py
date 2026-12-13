"""Crop editor: straightening around a pivot point and «Trazar línea» (box mode).

The geometry lives in static/js/crop_geometry.js; its unit tests are tests/js/*.test.js
(node --test). Here they are run, and the box the editor saves with a pivot is checked
against the server's own geometry (recrop.new_rect): the server does not change."""

import json
import math
import shutil
import subprocess
from pathlib import Path

import pytest
from django.urls import reverse

from scanner.services import recrop
from tests.scanner.test_recrop import fake_photo, scanned  # noqa: F401 (fixture)

ROOT = Path(__file__).resolve().parents[2]
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(not NODE, reason="node is not installed")


def run_node(script):
    result = subprocess.run(
        [NODE, "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=30, check=True
    )
    return json.loads(result.stdout)


@needs_node
def test_js_geometry_unit_tests_pass():
    files = sorted(str(p) for p in (ROOT / "tests" / "js").glob("*.test.js"))
    result = subprocess.run(
        [NODE, "--test", *files], cwd=ROOT, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-2000:]


def editor_with_pivot(photo, pivot_view, placed_at, angle, box):
    rect = photo.crop_rect
    setup = {
        "W": photo.width,
        "H": photo.height,
        "rotation": photo.rotation,
        "inset": recrop.inset(photo),
        "w": rect["w"],
        "h": rect["h"],
        "cx": rect["cx"],
        "cy": rect["cy"],
    }
    script = f"""
const g = require("./static/js/crop_geometry.js").create({json.dumps(setup)});
const box = {json.dumps(box)};
const pivot = g.anchor({pivot_view[0]}, {pivot_view[1]}, {placed_at}, null);
const corners = [[box.x0, box.y0], [box.x1, box.y0], [box.x1, box.y1], [box.x0, box.y1]];
console.log(JSON.stringify({{
  shown: corners.map(([x, y]) => g.toScan(x, y, {angle}, pivot)),
  saved: g.standardBox(box, {angle}, pivot),
}}));
"""
    return run_node(script)


@needs_node
@pytest.mark.parametrize("turn", [0, 90, 180, 270])
@pytest.mark.parametrize("inset", [0, 4])
def test_saved_box_gives_the_scan_corners_the_editor_shows(turn, inset):
    photo = fake_photo(rotation=turn, angle=4.0, inset=inset)
    box = {"x0": -20.0, "y0": 15.0, "x1": photo.width - 30.0, "y1": photo.height + 10.0}
    angle = 9.5
    result = editor_with_pivot(photo, (40, 70), 4.0, angle, box)
    saved = result["saved"]
    rect = recrop.new_rect(photo, (saved["x0"], saved["y0"], saved["x1"], saved["y1"]), angle)
    # Corners of the new photo, in view order (TL, TR, BR, BL of what the editor shows).
    margin = recrop.inset(photo)
    expected = [recrop.scan_to_view(rect, margin, turn, *point) for point in result["shown"]]
    width, height = box["x1"] - box["x0"], box["y1"] - box["y0"]
    for (x, y), (ex, ey) in zip(
        expected, [(0, 0), (width, 0), (width, height), (0, height)], strict=True
    ):
        assert math.hypot(x - ex, y - ey) <= 0.5


@needs_node
def test_without_a_pivot_the_saved_box_is_unchanged():
    box = {"x0": 3.0, "y0": 4.0, "x1": 300.0, "y1": 200.0}
    script = f"""
const g = require("./static/js/crop_geometry.js").create({{W: 1, H: 1, rotation: 90, inset: 4,
  w: 600, h: 400, cx: 1000, cy: 900}});
console.log(JSON.stringify(g.standardBox({json.dumps(box)}, 7, null)));
"""
    assert run_node(script) == box


@pytest.mark.image
def test_editor_has_the_pivot_and_line_tools(client, scanned, admin_user):  # noqa: F811
    client.force_login(admin_user)
    html = client.get(reverse("crop_photo", args=[scanned.pk])).content.decode()
    assert 'data-crop-tool="pivot"' in html and 'data-crop-tool="line"' in html
    assert "crop_geometry.js" in html
    assert "data-crop-pivot-hint" in html and "data-crop-line-max" in html
    assert "10°" in html  # the limit in the warning for a line beyond it
